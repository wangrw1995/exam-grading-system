"""用户管理：仅管理员可访问。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.api.schemas import UserCreateIn, UserOut, UserUpdateIn
from app.auth import hash_password
from app.models import User

router = APIRouter(prefix="/api/users", tags=["用户"])

ROLES = {"admin", "teacher"}


@router.get("", response_model=list[UserOut])
def list_users(session: Session = Depends(get_session)):
    return session.scalars(select(User).order_by(User.id)).all()


@router.post("", response_model=UserOut, status_code=201)
def create_user(payload: UserCreateIn, session: Session = Depends(get_session)):
    if payload.role not in ROLES:
        raise HTTPException(status_code=400, detail=f"角色只能是 {sorted(ROLES)}")

    user = User(
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        name=payload.name.strip() or payload.username.strip(),
        role=payload.role,
        is_active=True,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=f"用户名「{payload.username}」已存在") from None
    return user


@router.put("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdateIn,
    session: Session = Depends(get_session),
):
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail=f"用户 {user_id} 不存在")

    if payload.role is not None:
        if payload.role not in ROLES:
            raise HTTPException(status_code=400, detail=f"角色只能是 {sorted(ROLES)}")
        user.role = payload.role
    if payload.name is not None:
        user.name = payload.name.strip() or user.username
    if payload.password:
        user.password_hash = hash_password(payload.password)
    if payload.is_active is not None:
        user.is_active = payload.is_active

    # 至少保留一个启用状态的管理员，避免把自己锁在系统外
    active_admins = session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == "admin", User.is_active.is_(True), User.id != user.id)
    )
    if active_admins == 0 and (user.role != "admin" or not user.is_active):
        raise HTTPException(status_code=400, detail="系统至少需要保留一个启用的管理员")

    session.commit()
    return user
