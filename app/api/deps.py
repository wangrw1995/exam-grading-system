"""FastAPI 依赖：数据库会话与媒体目录。

会话用同步 SQLAlchemy：单校自用、并发只有几个老师，同步实现足够，
而且能直接复用已有的组卷/识别代码，不必为了 async 把整条链路重写一遍。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth import COOKIE_NAME, read_token
from app.db import SessionLocal
from app.grading import SubjectiveGrader
from app.models import User


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


def get_media_root(request: Request) -> Path:
    return request.app.state.media_root


def get_ai_grader(request: Request) -> SubjectiveGrader | None:
    """未配置 AI 时返回 None，由路由给出明确提示，而不是静默降级。"""
    return getattr(request.app.state, "ai_grader", None)


def get_current_user(
    request: Request,
    session: Session = Depends(get_session),
) -> User:
    payload = read_token(request.cookies.get(COOKIE_NAME))
    if payload is None:
        raise HTTPException(
            status_code=401,
            detail="未登录或登录已过期",
            headers={"WWW-Authenticate": "Cookie"},
        )

    user = session.get(User, payload.get("uid"))
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="账号不存在或已停用")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可执行该操作")
    return user
