"""接口层共享逻辑：试卷序列化、三件套导出、OMR 判分与成绩汇总。

路由只负责 HTTP 语义（参数校验、状态码），业务动作集中在这里，
保证"导出试卷"、"上传扫描件"这些动作从不同入口触发时规则不会漂移。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.answersheet import (
    AnswerSheetSpec,
    build_spec,
    render_pdf,
    spec_checksum,
)
from app.answersheet.spec import KIND_CHOICE, KIND_TEXT
from app.grading import GradeOutput, GradeRequest
from app.models import (
    AnswerSheet,
    Exam,
    GradingJob,
    GradingResult,
    Paper,
    PaperItem,
    Submission,
)
from app.paper import export_paper_docx, paper_payload

# --------------------------------------------------------------------------
# 媒体文件
# --------------------------------------------------------------------------


def media_url(media_root: Path, path: str | Path) -> str:
    """把磁盘路径转成可下载的 /media/... 地址。"""
    try:
        rel = Path(path).resolve().relative_to(media_root.resolve())
    except ValueError:
        return str(path)
    return "/media/" + rel.as_posix()


def latest_sheet(session: Session, paper_id: int, exam_id: int | None = None) -> AnswerSheet | None:
    stmt = select(AnswerSheet).where(AnswerSheet.paper_id == paper_id)
    if exam_id is None:
        # 不指定考试时取模板版本，避免拿到别的考试的快照副本
        stmt = stmt.where(AnswerSheet.exam_id.is_(None))
    else:
        stmt = stmt.where(AnswerSheet.exam_id == exam_id)
    stmt = stmt.order_by(AnswerSheet.version.desc(), AnswerSheet.id.desc())
    return session.scalars(stmt).first()


def sheet_spec(sheet: AnswerSheet) -> AnswerSheetSpec:
    return AnswerSheetSpec.from_dict(sheet.spec_json)


# --------------------------------------------------------------------------
# 试卷
# --------------------------------------------------------------------------


def paper_out(paper: Paper) -> dict[str, Any]:
    return {
        "id": paper.id,
        "title": paper.title,
        "subject_id": paper.subject_id,
        "grade": paper.grade,
        "exam_type": paper.exam_type,
        "duration_min": paper.duration_min,
        "total_score": paper.total_score,
        "status": paper.status,
        "created_at": paper.created_at,
        "items": paper_payload(paper),
        "shortages": [],
    }


def export_paper_bundle(
    session: Session,
    paper: Paper,
    media_root: Path,
    subtitle: str = "",
) -> dict[str, Any]:
    """一次生成学生卷、教师卷、答题卡 PDF 与坐标 JSON，并落库快照。

    每次导出都递增版本、写入新的 AnswerSheet，历史考试的坐标不会被覆盖。
    """
    items = paper_payload(paper)
    sub = subtitle or f"满分 {paper.total_score:g} 分 · 考试时间 {paper.duration_min} 分钟"

    last = session.scalars(
        select(AnswerSheet)
        .where(AnswerSheet.paper_id == paper.id)
        .order_by(AnswerSheet.version.desc(), AnswerSheet.id.desc())
    ).first()
    version = (last.version + 1) if last else 1

    outdir = media_root / f"paper-{paper.id}" / f"v{version}"
    outdir.mkdir(parents=True, exist_ok=True)

    student = export_paper_docx(
        title=paper.title, subtitle=sub, items=items,
        out_path=outdir / "student.docx", with_answers=False,
    )
    teacher = export_paper_docx(
        title=paper.title, subtitle=sub, items=items,
        out_path=outdir / "teacher.docx", with_answers=True,
    )

    spec = build_spec(
        paper_id=str(paper.id), title=f"{paper.title} · 答题卡",
        subtitle=sub, items=items,
    )
    pdf = render_pdf(spec, outdir / "answer_sheet.pdf")
    json_path = spec.dump(outdir / "answer_sheet.json")

    sheet = AnswerSheet(
        paper_id=paper.id,
        version=version,
        page_count=len(spec.pages),
        spec_json=spec.to_dict(),
        checksum=spec_checksum(spec),
        pdf_path=str(pdf),
    )
    session.add(sheet)
    session.commit()

    return {
        "paper_id": paper.id,
        "answer_sheet_id": sheet.id,
        "version": version,
        "sheet_id": spec.sheet_id,
        "checksum": sheet.checksum,
        "page_count": len(spec.pages),
        "files": {
            "student_docx": media_url(media_root, student),
            "teacher_docx": media_url(media_root, teacher),
            "answer_sheet_pdf": media_url(media_root, pdf),
            "answer_sheet_json": media_url(media_root, json_path),
        },
    }


def answer_sheet_out(sheet: AnswerSheet, media_root: Path, *, with_spec: bool = False) -> dict[str, Any]:
    return {
        "id": sheet.id,
        "paper_id": sheet.paper_id,
        "exam_id": sheet.exam_id,
        "version": sheet.version,
        "page_count": sheet.page_count,
        "checksum": sheet.checksum,
        "pdf_url": media_url(media_root, sheet.pdf_path) if sheet.pdf_path else None,
        "created_at": sheet.created_at,
        "spec": sheet.spec_json if with_spec else None,
    }


# --------------------------------------------------------------------------
# 考试
# --------------------------------------------------------------------------


def exam_out(session: Session, exam: Exam) -> dict[str, Any]:
    paper = session.get(Paper, exam.paper_id)
    submissions = session.scalars(
        select(Submission).where(Submission.exam_id == exam.id)
    ).all()
    return {
        "id": exam.id,
        "paper_id": exam.paper_id,
        "paper_title": paper.title if paper else None,
        "name": exam.name,
        "class_id": exam.class_id,
        "exam_date": exam.exam_date,
        "created_at": exam.created_at,
        "full_score": paper.total_score if paper else 0.0,
        "submission_count": len(submissions),
    }


# --------------------------------------------------------------------------
# 判分
# --------------------------------------------------------------------------


@dataclass
class SubjectiveJob:
    """一条待 AI 预评的主观题。request 是纯数据，可安全带进线程池。"""

    result_id: int
    request: GradeRequest


def grade_objective(
    session: Session,
    *,
    exam: Exam,
    submission: Submission,
    spec: AnswerSheetSpec,
    decoded: dict,
) -> None:
    """客观题判分：与题库标准答案比对，OMR 标了 review 的题不自动给分。"""
    paper = session.get(Paper, exam.paper_id)
    by_no = {item.no: item for item in paper.items} if paper else {}

    for region in spec.iter_regions(KIND_CHOICE):
        item = by_no.get(region.no)
        if item is None:
            continue

        got = (decoded.get("answers") or {}).get(region.id) or {}
        selected = [str(x) for x in (got.get("selected") or [])]
        expected = _answer_list(item.question.answer)
        correct = bool(selected) and sorted(selected) == sorted(expected)
        review = bool(got.get("review"))

        session.add(
            GradingResult(
                submission_id=submission.id,
                paper_item_id=item.id,
                method="omr",
                raw_answer=",".join(selected) if selected else None,
                score=float(item.score) if (correct and not review) else 0.0,
                max_score=float(item.score),
                confidence=float(got.get("confidence") or 0.0),
                detail={
                    "selected": selected,
                    "expected": expected,
                    "correct": correct,
                    "samples": got.get("samples"),
                    "reason": got.get("reason"),
                },
                needs_review=review,
            )
        )


def prepare_subjective(
    session: Session,
    *,
    exam: Exam,
    submission: Submission,
    spec: AnswerSheetSpec,
    decoded: dict,
    media_root: Path,
) -> list[SubjectiveJob]:
    """为主观题保存作答截图并落占位结果。

    截图是人工复核与 AI 预评的共同输入，必须落盘：老师改分时要看到学生原笔迹，
    不能只给一个框坐标。
    """
    paper = session.get(Paper, exam.paper_id)
    by_no = {item.no: item for item in paper.items} if paper else {}

    crop_dir = media_root / "submissions" / f"exam-{exam.id}" / "crops"
    crop_dir.mkdir(parents=True, exist_ok=True)

    results: list[GradingResult] = []
    requests: list[GradeRequest] = []

    for region in spec.iter_regions(KIND_TEXT):
        item = by_no.get(region.no)
        if item is None:
            continue

        question = item.question
        box = (decoded.get("text_boxes") or {}).get(region.id) or {}
        crop = box.get("crop")

        crop_path: Path | None = None
        image_bytes = b""
        if crop is not None:
            crop_path = crop_dir / f"sub-{submission.id}-q{region.no}.png"
            cv2.imwrite(str(crop_path), crop)
            image_bytes = cv2.imencode(".png", crop)[1].tobytes()

        rubric = _rubric_points(question, float(item.score))

        result = GradingResult(
            submission_id=submission.id,
            paper_item_id=item.id,
            method="ocr",
            raw_answer=None,
            score=0.0,
            max_score=float(item.score),
            confidence=0.0,
            detail={
                "region_id": region.id,
                "ink_ratio": box.get("ink_ratio"),
                "bbox_px": box.get("bbox_px"),
                "pending": "subjective_ai"
                if submission.grading_mode == "ai"
                else "subjective_manual",
                "crop_path": str(crop_path) if crop_path else None,
                "crop_url": media_url(media_root, crop_path) if crop_path else None,
            },
            needs_review=True,
        )
        session.add(result)
        results.append(result)
        requests.append(
            GradeRequest(
                stem=question.stem,
                reference=_reference_text(question.answer),
                rubric=rubric,
                image_bytes=image_bytes,
                max_score=float(item.score),
            )
        )

    session.flush()
    return [SubjectiveJob(result.id, request) for result, request in zip(results, requests)]


def apply_ai_outputs(
    session: Session,
    jobs: list[SubjectiveJob],
    outputs: list[GradeOutput],
) -> None:
    """把 AI 建议写回判分记录，但保持 needs_review=True —— AI 只是初稿。"""
    for job, output in zip(jobs, outputs):
        result = session.get(GradingResult, job.result_id)
        if result is None:
            continue

        detail = dict(result.detail or {})
        if output.error:
            detail["ai_error"] = output.error
            detail["pending"] = "subjective_manual"
            result.method = "ocr"
            result.score = 0.0
            result.confidence = 0.0
        else:
            detail.pop("ai_error", None)
            detail["points"] = output.points
            detail["ai_summary"] = output.summary
            detail["ai_confidence"] = output.confidence
            detail["pending"] = "await_review"
            if output.conflict_seqs:
                detail["conflict_seqs"] = output.conflict_seqs
            result.method = "llm"
            result.score = round(
                sum(float(p.get("score") or 0) for p in output.points if p.get("hit")), 2
            )
            result.confidence = output.confidence
        result.detail = detail
        result.needs_review = True

    session.flush()


def _reference_text(answer: Any) -> str:
    if isinstance(answer, dict):
        return str(answer.get("reference") or answer.get("text") or "")
    if isinstance(answer, (list, tuple)):
        return "、".join(str(x) for x in answer)
    return str(answer or "")


CHOICE_QTYPES = {"single_choice", "multi_choice", "judge"}


def _rubric_points(question, max_score: float) -> list[dict]:
    rubric = [
        {"seq": point.seq, "text": point.text, "score": float(point.score)}
        for point in question.rubric
    ]
    if not rubric:
        # 没录评分要点时退化成"整体作答"一个点，仍由人工确认
        rubric = [{"seq": 0, "text": "整体作答符合参考答案", "score": float(max_score)}]
    return rubric


def build_ai_jobs(session: Session, submission: Submission) -> list[SubjectiveJob]:
    """为已有答卷重建 AI 预评任务；已人工确认的题不覆盖。"""
    results = session.scalars(
        select(GradingResult)
        .where(GradingResult.submission_id == submission.id)
        .order_by(GradingResult.id)
    ).all()

    jobs: list[SubjectiveJob] = []
    for result in results:
        if result.method == "manual":
            continue

        item = session.get(PaperItem, result.paper_item_id)
        if item is None or item.question.qtype in CHOICE_QTYPES:
            continue

        image_bytes = b""
        crop_path = (result.detail or {}).get("crop_path")
        if crop_path and Path(crop_path).exists():
            image_bytes = Path(crop_path).read_bytes()

        jobs.append(
            SubjectiveJob(
                result.id,
                GradeRequest(
                    stem=item.question.stem,
                    reference=_reference_text(item.question.answer),
                    rubric=_rubric_points(item.question, float(item.score)),
                    image_bytes=image_bytes,
                    max_score=float(item.score),
                ),
            )
        )
    return jobs


def _answer_list(answer: Any) -> list[str]:
    if isinstance(answer, (list, tuple, set)):
        return [str(x) for x in answer]
    if answer is None or answer == "":
        return []
    return [str(answer)]


def recalc_submission(session: Session, submission: Submission) -> Submission:
    results = session.scalars(
        select(GradingResult).where(GradingResult.submission_id == submission.id)
    ).all()
    submission.total_score = round(sum(float(r.score) for r in results), 2)
    submission.status = "reviewing" if any(r.needs_review for r in results) else "done"
    return submission


def grading_payload(session: Session, result: GradingResult) -> dict[str, Any]:
    item = session.get(PaperItem, result.paper_item_id)
    question = item.question if item else None
    return {
        "id": result.id,
        "paper_item_id": result.paper_item_id,
        "no": item.no if item else None,
        "qtype": question.qtype if question else None,
        "stem": question.stem if question else None,
        "method": result.method,
        "raw_answer": result.raw_answer,
        "score": result.score,
        "max_score": result.max_score,
        "confidence": result.confidence,
        "detail": result.detail,
        "crop_url": (result.detail or {}).get("crop_url"),
        "needs_review": result.needs_review,
        "reviewed_by": result.reviewed_by,
        "reviewed_at": result.reviewed_at,
    }


def submission_payload(session: Session, submission: Submission) -> dict[str, Any]:
    results = session.scalars(
        select(GradingResult)
        .where(GradingResult.submission_id == submission.id)
        .order_by(GradingResult.id)
    ).all()
    rows = [grading_payload(session, r) for r in results]
    rows.sort(key=lambda r: (r["no"] is None, r["no"] or 0))

    job = session.scalars(
        select(GradingJob)
        .where(GradingJob.submission_id == submission.id)
        .order_by(GradingJob.id.desc())
    ).first()

    return {
        "id": submission.id,
        "exam_id": submission.exam_id,
        "student_id": submission.student_id,
        "student_no_detected": submission.student_no_detected,
        "image_paths": submission.image_paths or [],
        "source": submission.source,
        "status": submission.status,
        "grading_mode": submission.grading_mode,
        "total_score": submission.total_score,
        "quality_flags": submission.quality_flags or [],
        "created_at": submission.created_at,
        "results": rows,
        "ai_job": None
        if job is None
        else {
            "id": job.id,
            "status": job.status,
            "attempts": job.attempts,
            "error": job.error,
            "created_at": job.created_at,
            "finished_at": job.finished_at,
        },
    }


def stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
