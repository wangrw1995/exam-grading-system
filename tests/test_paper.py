"""组卷与 Word 导出测试：题量、分值、三件套一致性。"""

from __future__ import annotations

import pytest
from docx import Document
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import seed
from app.answersheet import build_spec
from app.models import Base
from app.paper import SectionRule, compose, export_paper_docx, paper_payload

RULES = [
    SectionRule(qtype="single_choice", count=6, score=5, difficulty=(1, 3)),
    SectionRule(qtype="multi_choice", count=2, score=6),
    SectionRule(qtype="short_answer", count=2, score=12),
]


@pytest.fixture()
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        seed.seed(s)
        yield s


@pytest.fixture()
def composed(session):
    return compose(session, title="测试卷", subject_id=1, rules=RULES)


def test_compose_matches_blueprint(composed):
    paper = composed.paper
    assert len(paper.items) == 10
    assert [i.no for i in paper.items] == list(range(1, 11))
    assert paper.total_score == 6 * 5 + 2 * 6 + 2 * 12
    assert not composed.shortages


def test_compose_respects_difficulty(session):
    result = compose(session, title="易题卷", subject_id=1,
                     rules=[SectionRule(qtype="single_choice", count=99, score=5,
                                        difficulty=(1, 1))])
    assert all(i.question.difficulty == 1 for i in result.paper.items)
    assert result.shortages, "题源不足时必须报出来，而不是静默少题"


def test_payload_matches_paper(composed):
    payload = paper_payload(composed.paper)
    assert len(payload) == 10
    assert payload[0]["question_id"] is not None
    assert payload[0]["options"], "选择题必须带选项，答题卡要靠它算选项个数"
    short = next(p for p in payload if p["type"] == "short_answer")
    assert short["lines"] > 0
    assert short["rubric"], "主观题必须带评分要点"


def test_docx_student_has_no_answers(composed, tmp_path):
    items = paper_payload(composed.paper)
    out = export_paper_docx(title="测试卷", items=items, out_path=tmp_path / "s.docx")

    text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    assert "【答案】" not in text
    assert "【解析】" not in text
    assert "1．" in text


def test_docx_teacher_has_answers_and_rubric(composed, tmp_path):
    items = paper_payload(composed.paper)
    out = export_paper_docx(title="测试卷", items=items, out_path=tmp_path / "t.docx",
                            with_answers=True)

    doc = Document(str(out))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "【答案】" in text
    assert "【解析】" in text
    assert "【评分要点】" in text
    # 主观题答题区是表格，不是段落
    assert len(doc.tables) >= 1


def test_answersheet_agrees_with_paper(composed):
    items = paper_payload(composed.paper)
    spec = build_spec(paper_id="1", title="测试卷", items=items)

    choices = [i for i in items if i["type"] in ("single_choice", "multi_choice")]
    texts = [i for i in items if i["type"] not in ("single_choice", "multi_choice")]

    assert len(list(spec.iter_regions("choice"))) == len(choices)
    assert len(list(spec.iter_regions("text"))) == len(texts)

    for region in spec.iter_regions("choice"):
        item = next(i for i in choices if i["no"] == region.no)
        assert len(region.bubbles) == len(item["options"])
        assert region.score == item["score"]

    for region in spec.iter_regions("text"):
        item = next(i for i in texts if i["no"] == region.no)
        assert region.score == item["score"]
