"""登录、登出与当前用户。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_session
from app.api.schemas import LoginIn, UserOut
from app.auth import COOKIE_NAME, SESSION_TTL, create_token, verify_password
from app.models import User

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login", response_model=UserOut)
def login(payload: LoginIn, response: Response, session: Session = Depends(get_session)):
    user = session.scalars(select(User).where(User.username == payload.username)).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已停用，请联系管理员")

    response.set_cookie(
        COOKIE_NAME,
        create_token(user),
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return user


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user
