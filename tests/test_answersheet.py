"""答题卡引擎测试：版式自洽性、坐标往返、端到端识别、数据模型落库。"""

from __future__ import annotations

import itertools

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.answersheet import (
    AnswerSheetSpec,
    build_spec,
    decode_document,
    render_pdf,
    spec_checksum,
)
from app.models import (
    AnswerSheet,
    Base,
    Paper,
    PaperItem,
    Question,
    RubricPoint,
    Subject,
)


def sample_items():
    items = [{"question_id": f"q{n}", "no": n, "type": "single_choice", "score": 5, "options": 4}
             for n in range(1, 11)]
    items.append({"question_id": "q11", "no": 11, "type": "multi_choice", "score": 6, "options": 4})
    items.append({"question_id": "q12", "no": 12, "type": "short_answer", "score": 12, "lines": 6})
    return items


@pytest.fixture(scope="module")
def spec() -> AnswerSheetSpec:
    return build_spec(paper_id="P-T-1", title="测试卷", subtitle="满分 68 分", items=sample_items())


# --------------------------------------------------------------------------
# 版式自洽性
# --------------------------------------------------------------------------


def test_all_regions_inside_safe_area(spec):
    for region in spec.iter_regions():
        for b in region.bubbles:
            assert b.cx_mm - b.d_mm / 2 >= 10
            assert b.cx_mm + b.d_mm / 2 <= spec.page.width_mm - 10
            assert b.cy_mm - b.d_mm / 2 >= 10
            assert b.cy_mm + b.d_mm / 2 <= spec.page.height_mm - 10
        if region.box:
            assert region.box.x_mm >= 10
            assert region.box.x2_mm <= spec.page.width_mm - 10
            assert region.box.y2_mm <= spec.page.height_mm - 10


def test_no_bubble_overlap(spec):
    bubbles = [(r.page, b) for r in spec.iter_regions() for b in r.bubbles]
    for (p1, b1), (p2, b2) in itertools.combinations(bubbles, 2):
        if p1 != p2:
            continue
        dist = ((b1.cx_mm - b2.cx_mm) ** 2 + (b1.cy_mm - b2.cy_mm) ** 2) ** 0.5
        assert dist >= (b1.d_mm + b2.d_mm) / 2 - 1e-6, (b1.label, b2.label, dist)


def test_fiducials_clear_of_content(spec):
    """定位块必须与所有正文元素保持间隙，否则扫描时会被连成一片。"""
    for f in spec.fiducials:
        for region in spec.iter_regions():
            for b in region.bubbles:
                cx = min(max(b.cx_mm, f.x_mm), f.x_mm + f.w_mm)
                cy = min(max(b.cy_mm, f.y_mm), f.y_mm + f.h_mm)
                dist = ((b.cx_mm - cx) ** 2 + (b.cy_mm - cy) ** 2) ** 0.5
                assert dist >= b.d_mm / 2 + 1.0


def test_sheet_id_tracks_layout_changes():
    a = build_spec(paper_id="P", title="t", items=sample_items())
    items = sample_items()
    items[0]["score"] = 6
    b = build_spec(paper_id="P", title="t", items=items)
    assert a.sheet_id != b.sheet_id


def test_spec_json_roundtrip(spec, tmp_path):
    path = spec.dump(tmp_path / "s.json")
    loaded = AnswerSheetSpec.load(path)
    assert loaded.to_dict() == spec.to_dict()


# --------------------------------------------------------------------------
# 端到端识别
# --------------------------------------------------------------------------


def _rasterize(pdf_path, dpi, index):
    pdf = pdfium.PdfDocument(str(pdf_path))
    arr = np.array(pdf[index].render(scale=dpi / 72.0).to_pil().convert("RGB"))
    pdf.close()
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _fill(img, region, labels, ppm):
    for label in labels:
        b = next((x for x in region.bubbles if x.label == label), None)
        if b is None:
            continue
        cv2.ellipse(img, (int(b.cx_mm * ppm), int(b.cy_mm * ppm)),
                    (int(b.d_mm / 2 * ppm * 0.9),) * 2, 0, 0, 360, (50, 50, 50), -1)


def test_end_to_end_recognition(spec, tmp_path):
    pdf_path = render_pdf(spec, tmp_path / "sheet.pdf")
    dpi = 200
    ppm = dpi / 25.4

    truth = {"Q1": ["A"], "Q2": ["D"], "Q3": [], "Q4": ["B"], "Q5": ["C"],
             "Q6": ["A"], "Q7": ["D"], "Q8": ["B"], "Q9": ["C"], "Q10": ["A"],
             "Q11": ["A", "D"]}
    student_no = "20230415"

    images = []
    for idx in range(len(spec.pages)):
        img = _rasterize(pdf_path, dpi, idx)
        for region in spec.pages[idx].regions:
            if region.kind == "student_no":
                _fill(img, region, [student_no[region.digit_index]], ppm)
            elif region.id in truth:
                _fill(img, region, truth[region.id], ppm)
        # 模拟扫描歪斜
        h, w = img.shape[:2]
        m = cv2.getRotationMatrix2D((w / 2, h / 2), 1.2, 1.0)
        m[0, 2] += 15
        img = cv2.warpAffine(img, m, (w, h), borderValue=(255, 255, 255))
        images.append(img)

    result = decode_document(images, spec)

    assert result["student_no"] == student_no
    for qid, want in truth.items():
        got = result["answers"][qid]
        assert got["selected"] == want, (qid, got)
        assert not got["review"], (qid, got["reason"])


def test_double_fill_is_flagged(spec, tmp_path):
    pdf_path = render_pdf(spec, tmp_path / "sheet2.pdf")
    ppm = 200 / 25.4
    img = _rasterize(pdf_path, 200, 0)
    region = spec.region("Q1")
    _fill(img, region, ["A", "C"], ppm)

    result = decode_document([img] + [img] * (len(spec.pages) - 1), spec)
    assert result["answers"]["Q1"]["review"] is True
    assert result["answers"]["Q1"]["selected"] == ["A", "C"]


def test_missing_fiducials_raises(spec):
    from app.answersheet import OMRDetectError

    blank = np.full((2339, 1654, 3), 255, dtype=np.uint8)
    with pytest.raises(OMRDetectError):
        decode_document([blank] * len(spec.pages), spec)


# --------------------------------------------------------------------------
# 数据模型
# --------------------------------------------------------------------------


def test_db_models_roundtrip():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as s:
        subj = Subject(name="数学")
        s.add(subj)
        s.flush()

        q = Question(subject_id=subj.id, qtype="short_answer", stem="求 f(x)=x² 的最小值",
                     answer={"reference": "0"}, default_score=10)
        q.rubric = [RubricPoint(seq=1, text="配方正确", score=4),
                    RubricPoint(seq=2, text="得出最小值 0", score=4),
                    RubricPoint(seq=3, text="说明取等条件", score=2)]
        s.add(q)
        s.flush()

        paper = Paper(title="测试", subject_id=subj.id, total_score=10)
        paper.items = [PaperItem(question_id=q.id, seq=0, no=1, score=10, answer_lines=8)]
        s.add(paper)
        s.flush()

        spec = build_spec(paper_id=str(paper.id), title=paper.title,
                          items=[{"question_id": str(q.id), "no": 1, "type": "short_answer",
                                  "score": 10, "lines": 8}])
        sheet = AnswerSheet(paper_id=paper.id, version=1, spec_json=spec.to_dict(),
                            page_count=len(spec.pages), checksum=spec_checksum(spec))
        s.add(sheet)
        s.commit()

        loaded = s.get(AnswerSheet, sheet.id)
        assert loaded.page_count == 1
        text_region = next(r for r in loaded.spec_json["pages"][0]["regions"]
                           if r["kind"] == "text")
        assert text_region["box"]["h_mm"] == 8 * 8 + 12
        assert len(s.get(Question, q.id).rubric) == 3
