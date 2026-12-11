"""登录与权限。

单校自用，不引入第三方认证框架：
* 密码用 PBKDF2-HMAC-SHA256 加盐存储，比对走常量时间；
* 会话用 HMAC 签名的 HttpOnly Cookie，服务端不存 token，重启不丢登录态；
* 首次启动若库中还没有账号，自动建一个管理员，并在日志里提示改密。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import User

COOKIE_NAME = "exam_session"
SESSION_TTL = 7 * 24 * 3600  # 7 天

_ITERATIONS = 200_000
ROOT = Path(__file__).resolve().parent.parent
_SECRET_PATH = Path(os.environ.get("EXAM_SECRET_FILE", ROOT / "data" / ".secret_key"))

DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASSWORD = "admin123"


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return (
        f"pbkdf2_sha256${_ITERATIONS}"
        f"${base64.b64encode(salt).decode()}"
        f"${base64.b64encode(digest).decode()}"
    )


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, iterations, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# --------------------------------------------------------------------------
# 签名 Cookie
# --------------------------------------------------------------------------


def _secret() -> bytes:
    env = os.environ.get("EXAM_SECRET_KEY", "").strip()
    if env:
        return env.encode()
    if _SECRET_PATH.exists():
        return _SECRET_PATH.read_bytes().strip()
    _SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    raw = secrets.token_hex(32)
    _SECRET_PATH.write_text(raw)
    try:
        os.chmod(_SECRET_PATH, 0o600)
    except OSError:
        pass
    return raw.encode()


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_token(user: User, ttl: int = SESSION_TTL) -> str:
    payload = {
        "uid": user.id,
        "un": user.username,
        "role": user.role,
        "exp": int(time.time()) + ttl,
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    signature = hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64encode(signature)}"


def read_token(token: str | None) -> dict | None:
    """校验签名与有效期；任何异常都按未登录处理。"""
    if not token or "." not in token:
        return None
    body, _, signature = token.partition(".")
    try:
        expected = hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(signature), expected):
            return None
        payload = json.loads(_b64decode(body))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or int(payload.get("exp") or 0) < int(time.time()):
        return None
    return payload


# --------------------------------------------------------------------------
# 初始化账号
# --------------------------------------------------------------------------


def bootstrap_admin() -> User | None:
    """库中没有任何账号时创建默认管理员；已有账号则什么都不做。"""
    with SessionLocal() as session:
        if session.scalars(select(User).limit(1)).first() is not None:
            return None

        username = os.environ.get("EXAM_ADMIN_USER", DEFAULT_ADMIN_USER).strip() or DEFAULT_ADMIN_USER
        password = os.environ.get("EXAM_ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD)
        user = User(
            username=username,
            password_hash=hash_password(password),
            name="管理员",
            role="admin",
            is_active=True,
        )
        session.add(user)
        session.commit()
        print(
            f"[init] 已创建默认管理员 {username} / {password}，请登录后立即修改密码",
            flush=True,
        )
        return user
