"""判分队列：查看任务、失败重试。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_ai_grader, get_session
from app.api.schemas import GradingJobOut
from app.models import GradingJob, Submission

router = APIRouter(prefix="/api/grading-jobs", tags=["判分队列"])

JOB_STATUSES = {"queued", "running", "done", "failed"}


@router.get("", response_model=list[GradingJobOut])
def list_jobs(
    status: str | None = Query(None, description="queued / running / done / failed"),
    limit: int = Query(50, ge=1, le=200),
    session: Session = Depends(get_session),
):
    if status is not None and status not in JOB_STATUSES:
        raise HTTPException(status_code=400, detail=f"status 只能是 {sorted(JOB_STATUSES)}")

    stmt = select(GradingJob)
    if status:
        stmt = stmt.where(GradingJob.status == status)
    stmt = stmt.order_by(GradingJob.id.desc()).limit(limit)
    return session.scalars(stmt).all()


@router.post("/{job_id}/retry", response_model=GradingJobOut)
def retry_job(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """失败任务重新排队。已成功或仍在队列中的任务不允许重复提交。"""
    job = session.get(GradingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"判分任务 {job_id} 不存在")
    if job.status != "failed":
        raise HTTPException(status_code=400, detail="只有失败的任务可以重试")
    if get_ai_grader(request) is None:
        raise HTTPException(
            status_code=400,
            detail="AI 阅卷未配置：请设置 EXAM_AI_API_KEY 与 EXAM_AI_MODEL 后重启服务",
        )

    submission = session.get(Submission, job.submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="答卷不存在")

    job.status = "queued"
    job.error = None
    job.attempts = 0
    job.started_at = None
    job.finished_at = None
    submission.grading_mode = "ai"
    submission.status = "queued"
    session.commit()

    request.app.state.queue.notify()
    return job
