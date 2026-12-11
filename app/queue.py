"""异步判分队列。

单校自用不引入 Celery / Redis：判分任务写入 grading_job 表，进程内一个
后台线程按 FIFO 领取执行。这样上传答卷的请求不必等待多次 AI 调用，
服务重启后 queued / running 的任务也会被重新捞起。

约束：
* 同一份答卷同时只允许一个 queued / running 任务，重复提交直接复用；
* AI 网络调用期间不持有数据库会话，避免长时间锁库；
* 任务失败不会丢答卷：主观题保持待复核，人工仍可直接改分。
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
from collections.abc import Callable

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.service import (
    SubjectiveJob,
    apply_ai_outputs,
    build_ai_jobs,
    recalc_submission,
)
from app.db import SessionLocal
from app.grading import SubjectiveGrader, run_grades
from app.models import GradingJob, Submission

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("queued", "running")


def enqueue_ai_grade(session: Session, submission: Submission) -> GradingJob:
    """把答卷加入 AI 判分队列；已有进行中的任务时直接复用。"""
    existing = session.scalars(
        select(GradingJob)
        .where(
            GradingJob.submission_id == submission.id,
            GradingJob.status.in_(ACTIVE_STATUSES),
        )
        .order_by(GradingJob.id.desc())
    ).first()
    if existing is not None:
        submission.grading_mode = "ai"
        submission.status = "grading" if existing.status == "running" else "queued"
        return existing

    job = GradingJob(submission_id=submission.id, kind="ai_grade", status="queued")
    session.add(job)
    submission.grading_mode = "ai"
    submission.status = "queued"
    session.flush()
    return job


def latest_job(session: Session, submission_id: int) -> GradingJob | None:
    return session.scalars(
        select(GradingJob)
        .where(GradingJob.submission_id == submission_id)
        .order_by(GradingJob.id.desc())
    ).first()


class GradingQueue:
    def __init__(
        self,
        session_factory: Callable[[], Session] = SessionLocal,
        grader_provider: Callable[[], SubjectiveGrader | None] | None = None,
        poll_interval: float = 1.0,
    ) -> None:
        self._session_factory = session_factory
        self._grader_provider = grader_provider or (lambda: None)
        self._poll_interval = poll_interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._claim_lock = threading.Lock()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="grading-queue", daemon=True)
        self._thread.start()
        logger.info("判分队列已启动")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def notify(self) -> None:
        """有新任务时立即唤醒，避免等下一个轮询周期。"""
        self._wake.set()

    def recover(self) -> int:
        """进程异常退出后，把卡在 running 的任务重新排队。"""
        with self._session_factory() as session:
            result = session.execute(
                update(GradingJob)
                .where(GradingJob.status == "running")
                .values(status="queued", started_at=None)
            )
            session.commit()
            return result.rowcount or 0

    # ------------------------------------------------------------------
    # 消费
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            processed = self.process_pending()
            if processed:
                continue
            self._wake.wait(self._poll_interval)
            self._wake.clear()

    def process_pending(self) -> int:
        """同步处理当前所有排队任务，返回处理数量（测试与手动补跑复用）。"""
        processed = 0
        while not self._stop.is_set():
            job_id = self._claim()
            if job_id is None:
                return processed
            self._run(job_id)
            processed += 1
        return processed

    def _claim(self) -> int | None:
        with self._claim_lock, self._session_factory() as session:
            job = session.scalars(
                select(GradingJob)
                .where(GradingJob.status == "queued")
                .order_by(GradingJob.id)
                .limit(1)
            ).first()
            if job is None:
                return None

            # 条件更新保证多进程部署时也只有一个消费者能领到同一任务
            claimed = session.execute(
                update(GradingJob)
                .where(GradingJob.id == job.id, GradingJob.status == "queued")
                .values(
                    status="running",
                    attempts=func.coalesce(GradingJob.attempts, 0) + 1,
                    started_at=dt.datetime.now(),
                    error=None,
                )
            )
            if not claimed.rowcount:
                session.rollback()
                return None

            submission = session.get(Submission, job.submission_id)
            if submission is not None:
                submission.status = "grading"
            session.commit()
            return job.id

    def _run(self, job_id: int) -> None:
        jobs: list[SubjectiveJob] = []
        requests = []
        try:
            with self._session_factory() as session:
                job = session.get(GradingJob, job_id)
                if job is None:
                    return
                submission = session.get(Submission, job.submission_id)
                if submission is None:
                    raise RuntimeError("答卷不存在")
                grader = self._grader_provider()
                if grader is None:
                    raise RuntimeError("AI 阅卷未配置：请设置 EXAM_AI_API_KEY 与 EXAM_AI_MODEL")

                jobs = build_ai_jobs(session, submission)
                requests = [item.request for item in jobs]
        except Exception as exc:
            logger.exception("判分任务 #%s 准备失败", job_id)
            self._fail(job_id, str(exc))
            return

        if not jobs:
            self._finish(job_id, [])
            return

        # 网络调用不占数据库会话，避免整份答卷判分期间锁库
        try:
            outputs = run_grades(grader, requests)
        except Exception as exc:
            logger.exception("判分任务 #%s 执行失败", job_id)
            self._fail(job_id, f"AI 判分失败：{type(exc).__name__}: {exc}")
            return

        self._finish(job_id, jobs, outputs)

    def _finish(
        self,
        job_id: int,
        jobs: list[SubjectiveJob],
        outputs: list | None = None,
    ) -> None:
        with self._session_factory() as session:
            job = session.get(GradingJob, job_id)
            if job is None:
                return
            submission = session.get(Submission, job.submission_id)

            if submission is not None:
                if outputs:
                    apply_ai_outputs(session, jobs, outputs)
                submission.grading_mode = "ai"
                recalc_submission(session, submission)

            job.status = "done"
            job.error = None
            job.finished_at = dt.datetime.now()
            session.commit()

    def _fail(self, job_id: int, error: str) -> None:
        with self._session_factory() as session:
            job = session.get(GradingJob, job_id)
            if job is None:
                return
            job.status = "failed"
            job.error = error[:1000]
            job.finished_at = dt.datetime.now()

            submission = session.get(Submission, job.submission_id)
            if submission is not None:
                # 退回人工阅卷：主观题仍是待复核状态，老师可以直接改分
                recalc_submission(session, submission)
            session.commit()
