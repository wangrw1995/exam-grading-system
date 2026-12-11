"""答卷接口：扫描上传 → OMR 判分 → 成绩表 → 人工复核改分。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.answersheet import OMRDetectError, decode_document
from app.api.deps import get_ai_grader, get_media_root, get_session
from app.api.schemas import (
    ReviewIn,
    ScoreboardOut,
    ScoreRow,
    SubmissionOut,
)
from app.api.service import (
    build_ai_jobs,
    grade_objective,
    grading_payload,
    latest_sheet,
    media_url,
    prepare_subjective,
    recalc_submission,
    sheet_spec,
    stamp,
    submission_payload,
)
from app.models import Exam, GradingResult, Paper, Student, Submission
from app.queue import enqueue_ai_grade

router = APIRouter(prefix="/api", tags=["阅卷"])

SOURCES = {"scanner", "phone"}
GRADING_MODES = {"manual", "ai"}


# --------------------------------------------------------------------------
# 扫描上传
# --------------------------------------------------------------------------


@router.post("/exams/{exam_id}/submissions", response_model=SubmissionOut, status_code=201)
async def upload_submission(
    exam_id: int,
    request: Request,
    images: list[UploadFile] = File(..., description="按页序上传的扫描/拍照图片"),
    source: str = Form("scanner"),
    grading_mode: str = Form("manual", description="manual：主观题直接人工；ai：先 AI 预评再人工确认"),
    student_no: str | None = Form(None),
    session: Session = Depends(get_session),
):
    """多页图片按页序识别，客观题即时判分，主观题按所选模式处理。"""
    if source not in SOURCES:
        raise HTTPException(status_code=400, detail=f"source 只能是 {sorted(SOURCES)}")
    if grading_mode not in GRADING_MODES:
        raise HTTPException(status_code=400, detail=f"grading_mode 只能是 {sorted(GRADING_MODES)}")

    grader = get_ai_grader(request)
    if grading_mode == "ai" and grader is None:
        raise HTTPException(
            status_code=400,
            detail="AI 阅卷未配置：请设置 EXAM_AI_API_KEY 与 EXAM_AI_MODEL 后重启服务",
        )

    exam = session.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(status_code=404, detail=f"考试 {exam_id} 不存在")

    sheet = latest_sheet(session, exam.paper_id, exam.id) or latest_sheet(session, exam.paper_id)
    if sheet is None:
        raise HTTPException(status_code=400, detail="该试卷尚未导出答题卡，无法识别")

    spec = sheet_spec(sheet)
    if len(images) != len(spec.pages):
        raise HTTPException(
            status_code=400,
            detail=f"页数不匹配：上传 {len(images)} 张，答题卡共 {len(spec.pages)} 页",
        )

    media_root = get_media_root(request)
    outdir = media_root / "submissions" / f"exam-{exam.id}"
    outdir.mkdir(parents=True, exist_ok=True)

    paths: list[Path] = []
    batch = stamp()
    for index, upload in enumerate(images):
        data = await upload.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"第 {index + 1} 页是空文件")
        suffix = Path(upload.filename or "").suffix.lower() or ".png"
        path = outdir / f"{batch}_p{index + 1}{suffix}"
        path.write_bytes(data)
        paths.append(path)

    try:
        decoded = decode_document([str(p) for p in paths], spec)
    except (OMRDetectError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    detected = decoded.get("student_no") or (student_no or None)
    student = None
    if detected:
        student = session.scalars(
            select(Student).where(Student.student_no == detected)
        ).first()

    submission = Submission(
        exam_id=exam.id,
        student_id=student.id if student else None,
        student_no_detected=detected,
        image_paths=[str(p) for p in paths],
        source=source,
        grading_mode=grading_mode,
        status="recognized",
        quality_flags=decoded.get("warnings") or [],
    )
    session.add(submission)
    session.flush()

    grade_objective(session, exam=exam, submission=submission, spec=spec, decoded=decoded)
    jobs = prepare_subjective(
        session,
        exam=exam,
        submission=submission,
        spec=spec,
        decoded=decoded,
        media_root=media_root,
    )

    if grading_mode == "ai" and jobs:
        queued = enqueue_ai_grade(session, submission)
    else:
        queued = None

    recalc_submission(session, submission)
    if queued is not None:
        # 客观题分已出、主观题待 AI；前端据此显示"排队中"并轮询
        submission.status = "queued"
    session.commit()

    if queued is not None:
        request.app.state.queue.notify()

    return _submission_out(session, submission, media_root)


# --------------------------------------------------------------------------
# 查询
# --------------------------------------------------------------------------


@router.get("/exams/{exam_id}/submissions", response_model=list[SubmissionOut])
def list_submissions(
    exam_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    _require_exam(session, exam_id)
    stmt = select(Submission).where(Submission.exam_id == exam_id).order_by(Submission.id)
    root = get_media_root(request)
    return [_submission_out(session, s, root) for s in session.scalars(stmt).all()]


@router.get("/submissions/{submission_id}", response_model=SubmissionOut)
def get_submission(
    submission_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    submission = session.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail=f"答卷 {submission_id} 不存在")
    return _submission_out(session, submission, get_media_root(request))


@router.post("/submissions/{submission_id}/ai-grade", response_model=SubmissionOut)
async def ai_grade_submission(
    submission_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """对已上传的答卷补跑 / 重跑 AI 预评。

    已人工确认（method=manual）的题不会被覆盖；AI 结果仍然全部待人工确认。
    """
    submission = session.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail=f"答卷 {submission_id} 不存在")

    grader = get_ai_grader(request)
    if grader is None:
        raise HTTPException(
            status_code=400,
            detail="AI 阅卷未配置：请设置 EXAM_AI_API_KEY 与 EXAM_AI_MODEL 后重启服务",
        )

    jobs = build_ai_jobs(session, submission)
    if not jobs:
        raise HTTPException(status_code=400, detail="没有待 AI 预评的主观题")

    # 只入队，不在请求里等待模型返回；前端通过 ai_job 状态轮询进度
    enqueue_ai_grade(session, submission)
    session.commit()
    request.app.state.queue.notify()

    return _submission_out(session, submission, get_media_root(request))


@router.get("/exams/{exam_id}/scores", response_model=ScoreboardOut)
def exam_scores(
    exam_id: int,
    only_review: bool = Query(False, description="只看仍需人工复核的答卷"),
    session: Session = Depends(get_session),
):
    exam = _require_exam(session, exam_id)
    paper = session.get(Paper, exam.paper_id)

    submissions = session.scalars(
        select(Submission).where(Submission.exam_id == exam_id).order_by(Submission.id)
    ).all()

    rows: list[ScoreRow] = []
    for submission in submissions:
        results = session.scalars(
            select(GradingResult).where(GradingResult.submission_id == submission.id)
        ).all()
        pending = sum(1 for r in results if r.needs_review)
        if only_review and pending == 0:
            continue

        student = session.get(Student, submission.student_id) if submission.student_id else None
        rows.append(
            ScoreRow(
                submission_id=submission.id,
                student_no=submission.student_no_detected or (student.student_no if student else None),
                student_name=student.name if student else None,
                total_score=submission.total_score,
                status=submission.status,
                needs_review=pending,
            )
        )

    return {
        "exam_id": exam.id,
        "paper_id": paper.id if paper else None,
        "full_score": paper.total_score if paper else None,
        "submissions": rows,
    }


# --------------------------------------------------------------------------
# 人工复核
# --------------------------------------------------------------------------


@router.patch("/grading/{result_id}", response_model=dict)
def review_grading(
    result_id: int,
    payload: ReviewIn,
    session: Session = Depends(get_session),
):
    """人工改分。分数会被限制在 0 ~ 该题满分之间，并重新汇总答卷总分。"""
    result = session.get(GradingResult, result_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"判分记录 {result_id} 不存在")
    if payload.score > result.max_score:
        raise HTTPException(
            status_code=400,
            detail=f"分数 {payload.score:g} 超过该题满分 {result.max_score:g}",
        )

    detail = dict(result.detail or {})
    detail["auto_method"] = result.method
    detail["auto_score"] = result.score
    if payload.comment:
        detail["review_comment"] = payload.comment

    result.method = "manual"
    result.score = float(payload.score)
    result.detail = detail
    result.needs_review = False
    result.reviewed_by = payload.reviewed_by
    result.reviewed_at = dt.datetime.now()
    if payload.raw_answer is not None:
        result.raw_answer = payload.raw_answer

    submission = session.get(Submission, result.submission_id)
    if submission is not None:
        recalc_submission(session, submission)
    session.commit()

    return grading_payload(session, result)


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------


def _submission_out(session: Session, submission: Submission, media_root: Path) -> dict:
    data = submission_payload(session, submission)
    data["image_paths"] = [media_url(media_root, p) for p in data["image_paths"]]
    return data


def _require_exam(session: Session, exam_id: int) -> Exam:
    exam = session.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(status_code=404, detail=f"考试 {exam_id} 不存在")
    return exam
