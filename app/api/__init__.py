"""HTTP 接口层入口。

启动：
    uvicorn app.api:app --reload
交互文档：
    http://127.0.0.1:8000/docs

除登录与健康检查外，/api 下的接口都要求登录；/media 也改为带鉴权的文件响应，
避免学生答卷与试卷原件被直接猜地址下载。前端为无构建的静态单页应用。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.deps import get_current_user, require_admin
from app.api.routes_auth import router as auth_router
from app.api.routes_catalog import router as catalog_router
from app.api.routes_exams import router as exam_router
from app.api.routes_grading import router as grading_router
from app.api.routes_jobs import router as jobs_router
from app.api.routes_papers import router as paper_router
from app.api.routes_users import router as users_router
from app.auth import bootstrap_admin
from app.db import SessionLocal, init_db
from app.grading import make_grader_from_env
from app.queue import GradingQueue

ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
DEFAULT_MEDIA_ROOT = Path(os.environ.get("EXAM_MEDIA_DIR", ROOT / "data" / "media"))
_UNSET = object()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # 单校自用，直接建表即可；正式演进再引入 Alembic 迁移。
    init_db()
    bootstrap_admin()
    queue = getattr(app.state, "queue", None)
    if queue is not None:
        queue.start()
    try:
        yield
    finally:
        if queue is not None:
            queue.stop()


def create_app(
    media_root: str | Path | None = None,
    ai_grader=_UNSET,
    session_factory=None,
) -> FastAPI:
    root = Path(media_root or DEFAULT_MEDIA_ROOT)
    root.mkdir(parents=True, exist_ok=True)

    app = FastAPI(
        title="校园题库与阅卷系统",
        version="0.1.0",
        description="录题 → 组卷 → 出卷与答题卡 → 扫描判分 → 人工复核",
        lifespan=_lifespan,
    )
    app.state.media_root = root
    # 显式传入（含 None）优先，便于测试注入假评分器；否则按环境变量决定是否启用 AI
    app.state.ai_grader = make_grader_from_env() if ai_grader is _UNSET else ai_grader
    # 后台判分队列：任务落库，进程内单线程消费；测试可注入内存库与假评分器
    app.state.queue = GradingQueue(
        session_factory=session_factory or SessionLocal,
        grader_provider=lambda: getattr(app.state, "ai_grader", None),
    )

    # 登录与健康检查保持公开，其余接口统一挂登录依赖
    app.include_router(auth_router)
    protected = [Depends(get_current_user)]
    app.include_router(catalog_router, dependencies=protected)
    app.include_router(paper_router, dependencies=protected)
    app.include_router(exam_router, dependencies=protected)
    app.include_router(grading_router, dependencies=protected)
    app.include_router(jobs_router, dependencies=protected)
    app.include_router(users_router, dependencies=[Depends(require_admin)])

    @app.get("/api/health", tags=["系统"])
    def health():
        return {
            "status": "ok",
            "media_root": str(root),
            "ai_grading": app.state.ai_grader is not None,
        }

    @app.get("/media/{file_path:path}", include_in_schema=False)
    def media(file_path: str, _user=Depends(get_current_user)):
        """鉴权后的媒体文件。既防未登录访问，也防 ../ 跳出媒体目录。"""
        base = root.resolve()
        try:
            target = (base / file_path).resolve()
            target.relative_to(base)
        except (ValueError, OSError):
            raise HTTPException(status_code=404, detail="文件不存在") from None
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        return FileResponse(target)

    if (WEB_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")

    @app.get("/", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    def index():
        return FileResponse(WEB_DIR / "index.html")

    return app


app = create_app()
