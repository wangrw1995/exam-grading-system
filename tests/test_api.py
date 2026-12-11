"""接口层测试：录题 → 组卷 → 出卷 → 扫描判分 → AI 预评 / 人工复核。"""

from __future__ import annotations

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from sqlalchemy import create_engine

from app.db import upgrade_sqlite_schema

RULES = [
    {"qtype": "single_choice", "count": 6, "score": 5, "difficulty": [1, 3]},
    {"qtype": "multi_choice", "count": 2, "score": 6},
    {"qtype": "short_answer", "count": 2, "score": 12},
]


@pytest.fixture()
def composed(client):
    r = client.post(
        "/api/papers/compose",
        json={
            "title": "高一数学 12 月月考",
            "subject_id": 1,
            "grade": "高一",
            "exam_type": "月考",
            "duration_min": 120,
            "rules": RULES,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# --------------------------------------------------------------------------
# 题库
# --------------------------------------------------------------------------


def test_health_and_catalog(client):
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["ai_grading"] is True

    assert len(client.get("/api/subjects").json()) == 1
    assert len(client.get("/api/questions").json()) == 17
    assert len(client.get("/api/questions", params={"qtype": "single_choice"}).json()) == 11
    assert len(client.get("/api/subjects/1/knowledge-points").json()) == 5


def test_question_crud_and_bulk(client):
    payload = {
        "subject_id": 1,
        "qtype": "short_answer",
        "stem": "求函数 f(x)=x²+1 的最小值",
        "answer": {"reference": "1"},
        "difficulty": 2,
        "default_score": 8,
        "knowledge_point_ids": [2],
        "rubric": [
            {"text": "配方得 x²+1", "score": 4},
            {"text": "得出最小值 1", "score": 4},
        ],
    }
    r = client.post("/api/questions", json=payload)
    assert r.status_code == 201, r.text
    created = r.json()
    assert len(created["rubric"]) == 2
    assert created["knowledge_points"][0]["id"] == 2

    payload["status"] = "archived"
    r = client.put(f"/api/questions/{created['id']}", json=payload)
    assert r.status_code == 200
    assert r.json()["status"] == "archived"

    bulk = {
        "questions": [
            {**payload, "stem": f"批量题 {i}", "status": "active"} for i in range(2)
        ]
    }
    r = client.post("/api/questions/bulk", json=bulk)
    assert r.status_code == 201
    assert r.json()["count"] == 2

    assert client.delete(f"/api/questions/{created['id']}").status_code == 204
    assert client.get(f"/api/questions/{created['id']}").json()["status"] == "archived"

    bad = {**payload, "knowledge_point_ids": [999]}
    assert client.post("/api/questions", json=bad).status_code == 400


def test_question_tags_and_filters(client):
    tags_url = "/api/subjects/1/tags"
    assert client.get(tags_url).json() == []

    tag = client.post(tags_url, json={"name": "易错题"})
    assert tag.status_code == 201, tag.text
    tag_id = tag.json()["id"]
    other = client.post(tags_url, json={"name": "压轴题"}).json()
    assert client.post(tags_url, json={"name": "易错题"}).status_code == 409

    payload = {
        "subject_id": 1,
        "qtype": "single_choice",
        "stem": "带标签的题目",
        "options": [{"key": "A", "text": "1"}, {"key": "B", "text": "2"}],
        "answer": ["A"],
        "difficulty": 4,
        "default_score": 5,
        "knowledge_point_ids": [2],
        "tag_ids": [tag_id, other["id"]],
    }
    created = client.post("/api/questions", json=payload)
    assert created.status_code == 201, created.text
    question = created.json()
    assert {item["name"] for item in question["tags"]} == {"易错题", "压轴题"}

    by_tag = client.get("/api/questions", params={"tag_id": tag_id}).json()
    assert [item["id"] for item in by_tag] == [question["id"]]

    by_kp = client.get(
        "/api/questions", params={"subject_id": 1, "knowledge_point_id": 2}
    ).json()
    assert question["id"] in [item["id"] for item in by_kp]

    # 不存在的标签不能挂到题目上
    bad = {**payload, "stem": "错误标签", "tag_ids": [999]}
    assert client.post("/api/questions", json=bad).status_code == 400

    # 标签带题目计数，并支持改名
    tags = client.get(tags_url).json()
    assert next(item for item in tags if item["id"] == tag_id)["question_count"] == 1
    renamed = client.put(f"/api/tags/{tag_id}", json={"name": "高频易错"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "高频易错"

    # 删除标签只解除关联，不删除题目
    assert client.delete(f"/api/tags/{tag_id}").status_code == 204
    detail = client.get(f"/api/questions/{question['id']}").json()
    assert [item["id"] for item in detail["tags"]] == [other["id"]]
    assert client.get("/api/questions", params={"tag_id": tag_id}).json() == []


# --------------------------------------------------------------------------
# 试卷与导出
# --------------------------------------------------------------------------


def test_compose_and_export(client, composed, tmp_path):
    assert len(composed["items"]) == 10
    assert composed["total_score"] == 6 * 5 + 2 * 6 + 2 * 12
    assert composed["shortages"] == []

    r = client.post(f"/api/papers/{composed['id']}/export", json={})
    assert r.status_code == 201, r.text
    export = r.json()

    root = tmp_path / "media"
    for url in export["files"].values():
        assert url.startswith("/media/")
        assert (root / url.removeprefix("/media/")).exists()

    pdf = client.get(export["files"]["answer_sheet_pdf"])
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"

    sheet = client.get(f"/api/papers/{composed['id']}/sheet").json()
    assert sheet["spec"]["sheet_id"]
    assert len(sheet["spec"]["pages"]) == export["page_count"]

    again = client.post(f"/api/papers/{composed['id']}/export", json={})
    assert again.json()["version"] == 2
    versions = client.get(f"/api/papers/{composed['id']}/answer-sheets").json()
    assert [v["version"] for v in versions] == [2, 1]


def test_manual_paper(client):
    questions = client.get(
        "/api/questions", params={"qtype": "single_choice", "limit": 3}
    ).json()
    items = [{"question_id": q["id"], "score": 4} for q in questions]

    r = client.post(
        "/api/papers",
        json={"title": "手选卷", "subject_id": 1, "items": items},
    )
    assert r.status_code == 201, r.text
    paper = r.json()
    assert [i["no"] for i in paper["items"]] == [1, 2, 3]
    assert paper["total_score"] == 12
    assert all(i["score"] == 4 for i in paper["items"])


# --------------------------------------------------------------------------
# 扫描工具
# --------------------------------------------------------------------------


def _rasterize(pdf_path, dpi: int, index: int) -> np.ndarray:
    pdf = pdfium.PdfDocument(str(pdf_path))
    arr = np.array(pdf[index].render(scale=dpi / 72.0).to_pil().convert("RGB"))
    pdf.close()
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _fill(img: np.ndarray, region: dict, labels: list[str], ppm: float) -> None:
    for label in labels:
        bubble = next((b for b in region.get("bubbles", []) if b["label"] == label), None)
        if bubble is None:
            continue
        radius = int(bubble["d_mm"] / 2 * ppm * 0.9)
        cv2.ellipse(
            img,
            (int(bubble["cx_mm"] * ppm), int(bubble["cy_mm"] * ppm)),
            (radius, radius),
            0,
            0,
            360,
            (50, 50, 50),
            -1,
        )


def _prepare_exam(client, composed, tmp_path):
    export = client.post(f"/api/papers/{composed['id']}/export", json={}).json()
    pdf_path = tmp_path / "media" / export["files"]["answer_sheet_pdf"].removeprefix("/media/")
    exam = client.post(
        "/api/exams",
        json={"paper_id": composed["id"], "name": "12 月月考", "exam_date": "2026-12-11"},
    ).json()
    spec = client.get(f"/api/papers/{composed['id']}/sheet").json()["spec"]
    return export, pdf_path, exam, spec


def _scan_images(composed, spec, pdf_path, student_no: str = "20230415") -> list[np.ndarray]:
    dpi = 200
    ppm = dpi / 25.4
    images = []
    for idx in range(len(spec["pages"])):
        img = _rasterize(pdf_path, dpi, idx)
        for region in spec["pages"][idx]["regions"]:
            if region["kind"] == "student_no":
                _fill(img, region, [student_no[region["digit_index"]]], ppm)
            elif region["kind"] == "choice":
                item = next(i for i in composed["items"] if i["no"] == region["no"])
                answer = [str(x) for x in item["answer"]]
                if region["no"] == 1:
                    labels = answer + [next(k for k in "ABCD" if k not in answer)]
                elif region["no"] == 2:
                    labels = [next(k for k in "ABCD" if k not in answer)]
                else:
                    labels = answer
                _fill(img, region, labels, ppm)

        h, w = img.shape[:2]
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), 1.2, 1.0)
        matrix[0, 2] += 15
        images.append(cv2.warpAffine(img, matrix, (w, h), borderValue=(255, 255, 255)))
    return images


def _upload(client, exam_id: int, images, **form):
    files = [
        ("images", (f"p{i + 1}.png", cv2.imencode(".png", im)[1].tobytes(), "image/png"))
        for i, im in enumerate(images)
    ]
    return client.post(
        f"/api/exams/{exam_id}/submissions",
        files=files,
        data={"source": "scanner", **form},
    )


# --------------------------------------------------------------------------
# 扫描 → 判分 → 复核
# --------------------------------------------------------------------------


def test_manual_grading_then_review(client, composed, tmp_path):
    _, pdf_path, exam, spec = _prepare_exam(client, composed, tmp_path)
    images = _scan_images(composed, spec, pdf_path)

    r = _upload(client, exam["id"], images)
    assert r.status_code == 201, r.text
    submission = r.json()

    assert submission["grading_mode"] == "manual"
    assert submission["student_no_detected"] == "20230415"
    assert submission["status"] == "reviewing"

    expected = sum(
        i["score"]
        for i in composed["items"]
        if i["type"] in ("single_choice", "multi_choice") and i["no"] not in (1, 2)
    )
    assert submission["total_score"] == pytest.approx(expected)

    q1 = next(x for x in submission["results"] if x["no"] == 1)
    assert q1["needs_review"] is True and q1["score"] == 0

    q2 = next(x for x in submission["results"] if x["no"] == 2)
    assert q2["needs_review"] is False and q2["score"] == 0

    text_row = next(x for x in submission["results"] if x["qtype"] == "short_answer")
    assert text_row["method"] == "ocr"
    assert text_row["crop_url"].startswith("/media/")
    assert client.get(text_row["crop_url"]).status_code == 200

    patch = client.patch(
        f"/api/grading/{text_row['id']}",
        json={"score": text_row["max_score"], "reviewed_by": "张老师", "comment": "步骤完整"},
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["method"] == "manual"

    detail = client.get(f"/api/submissions/{submission['id']}").json()
    assert detail["total_score"] == pytest.approx(expected + text_row["max_score"])

    pending = next((x for x in detail["results"] if x["needs_review"]), None)
    if pending:
        bad = client.patch(
            f"/api/grading/{pending['id']}",
            json={"score": pending["max_score"] + 1},
        )
        assert bad.status_code == 400


def test_ai_prefills_subjective(client, composed, tmp_path):
    _, pdf_path, exam, spec = _prepare_exam(client, composed, tmp_path)
    images = _scan_images(composed, spec, pdf_path)

    r = _upload(client, exam["id"], images, grading_mode="ai")
    assert r.status_code == 201, r.text
    submission = r.json()
    assert submission["grading_mode"] == "ai"
    # 上传只入队，不等待 AI 返回
    assert submission["status"] == "queued"
    assert submission["ai_job"]["status"] == "queued"

    texts = [x for x in submission["results"] if x["qtype"] == "short_answer"]
    assert len(texts) == 2
    assert all(row["method"] == "ocr" for row in texts)

    assert client.app.state.queue.process_pending() == 1

    submission = client.get(f"/api/submissions/{submission['id']}").json()
    assert submission["status"] == "reviewing"
    assert submission["ai_job"]["status"] == "done"

    texts = [x for x in submission["results"] if x["qtype"] == "short_answer"]
    assert len(texts) == 2
    for row in texts:
        assert row["method"] == "llm"
        assert row["needs_review"] is True
        expected = sum(p["score"] for p in row["detail"]["points"] if p["hit"])
        assert row["score"] == pytest.approx(expected)
        assert row["crop_url"].startswith("/media/")

    assert texts[0]["score"] > 0
    image = client.get(texts[0]["crop_url"])
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"


def test_ai_rerun_keeps_manual_results(client, composed, tmp_path):
    _, pdf_path, exam, spec = _prepare_exam(client, composed, tmp_path)
    images = _scan_images(composed, spec, pdf_path)

    submission = _upload(client, exam["id"], images).json()
    texts = [x for x in submission["results"] if x["qtype"] == "short_answer"]

    confirmed = texts[0]
    client.patch(
        f"/api/grading/{confirmed['id']}",
        json={"score": 6, "reviewed_by": "李老师"},
    )

    r = client.post(f"/api/submissions/{submission['id']}/ai-grade")
    assert r.status_code == 200, r.text
    queued = r.json()
    assert queued["grading_mode"] == "ai"
    assert queued["status"] == "queued"

    # 重复提交复用同一任务，不会在队列里堆多份
    client.post(f"/api/submissions/{submission['id']}/ai-grade")
    jobs = client.get("/api/grading-jobs").json()
    assert len(jobs) == 1

    assert client.app.state.queue.process_pending() == 1
    data = client.get(f"/api/submissions/{submission['id']}").json()
    assert data["ai_job"]["status"] == "done"

    kept = next(x for x in data["results"] if x["id"] == confirmed["id"])
    assert kept["method"] == "manual"
    assert kept["score"] == 6

    others = [
        x for x in data["results"] if x["qtype"] == "short_answer" and x["id"] != confirmed["id"]
    ]
    assert others and all(x["method"] == "llm" for x in others)


def test_ai_mode_requires_config(make_client, tmp_path):
    client = make_client(None)
    assert client.get("/api/health").json()["ai_grading"] is False

    paper = client.post(
        "/api/papers/compose",
        json={"title": "无 AI 配置", "subject_id": 1, "rules": RULES},
    ).json()
    _, pdf_path, exam, spec = _prepare_exam(client, paper, tmp_path)
    images = _scan_images(paper, spec, pdf_path)

    r = _upload(client, exam["id"], images, grading_mode="ai")
    assert r.status_code == 400
    assert "未配置" in r.json()["detail"]


class BrokenGrader:
    def grade(self, request):
        raise RuntimeError("模型超时")


def test_queue_failure_keeps_manual_fallback_and_retry(make_client, tmp_path):
    client = make_client(BrokenGrader())
    paper = client.post(
        "/api/papers/compose",
        json={"title": "队列失败回退", "subject_id": 1, "rules": RULES},
    ).json()
    _, pdf_path, exam, spec = _prepare_exam(client, paper, tmp_path)
    images = _scan_images(paper, spec, pdf_path)

    submission = _upload(client, exam["id"], images, grading_mode="ai").json()
    assert submission["status"] == "queued"

    client.app.state.queue.process_pending()

    detail = client.get(f"/api/submissions/{submission['id']}").json()
    job = detail["ai_job"]
    assert job["status"] == "failed"
    assert "模型超时" in job["error"]
    assert detail["status"] == "reviewing"

    failed_jobs = client.get("/api/grading-jobs", params={"status": "failed"}).json()
    assert [item["id"] for item in failed_jobs] == [job["id"]]

    # 失败不影响人工阅卷
    text = next(x for x in detail["results"] if x["qtype"] == "short_answer")
    assert client.patch(
        f"/api/grading/{text['id']}", json={"score": text["max_score"]}
    ).status_code == 200

    retry = client.post(f"/api/grading-jobs/{job['id']}/retry")
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "queued"

    client.app.state.queue.process_pending()
    again = client.get(f"/api/submissions/{submission['id']}").json()
    assert again["ai_job"]["status"] == "failed"
    assert again["ai_job"]["attempts"] == 1


def test_upload_page_count_mismatch(client, composed, tmp_path):
    export, _, exam, _ = _prepare_exam(client, composed, tmp_path)
    files = [
        ("images", (f"p{i}.png", b"not-an-image", "image/png"))
        for i in range(export["page_count"] + 1)
    ]
    r = client.post(f"/api/exams/{exam['id']}/submissions", files=files)
    assert r.status_code == 400
    assert "页数不匹配" in r.json()["detail"]


# --------------------------------------------------------------------------
# 老库升级
# --------------------------------------------------------------------------


def test_sqlite_schema_upgrade_adds_grading_mode(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE submission (id INTEGER PRIMARY KEY, exam_id INTEGER)")
        conn.exec_driver_sql("INSERT INTO submission (exam_id) VALUES (1)")

    upgrade_sqlite_schema(engine)

    with engine.connect() as conn:
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info('submission')")}
        assert "grading_mode" in columns
        value = conn.exec_driver_sql("SELECT grading_mode FROM submission").scalar()
        assert value == "manual"

    # 幂等：重复执行不应报错或重复加列
    upgrade_sqlite_schema(engine)
