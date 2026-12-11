import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 测试不要往仓库 data/ 里写会话密钥
os.environ.setdefault("EXAM_SECRET_KEY", "test-secret-key")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import seed
from app.api import create_app
from app.api.deps import get_session
from app.auth import hash_password
from app.grading import GradeOutput
from app.models import Base, User

ADMIN_HASH = hash_password("admin123")


class FakeGrader:
    """不联网的评分器：命中偶数序号得分点，便于验证整条链路。"""

    def grade(self, request):
        points = [
            {
                "seq": point["seq"],
                "text": point["text"],
                "score": point["score"],
                "hit": point["seq"] % 2 == 0,
                "reason": "fake grader",
            }
            for point in request.rubric
        ]
        return GradeOutput(
            points=points,
            confidence=0.88,
            summary="fake 预评结果",
        )


@pytest.fixture()
def make_client(tmp_path):
    """内存库 + 假评分器 + 已登录的管理员账号。"""

    def _make(ai_grader=None):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        TestingSession = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
        with TestingSession() as session:
            seed.seed(session)
            session.add(
                User(
                    username="admin",
                    password_hash=ADMIN_HASH,
                    name="管理员",
                    role="admin",
                )
            )
            session.commit()

        app = create_app(
            media_root=tmp_path / "media",
            ai_grader=ai_grader,
            session_factory=TestingSession,
        )

        def override():
            with TestingSession() as session:
                yield session

        app.dependency_overrides[get_session] = override
        client = TestClient(app)
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert login.status_code == 200, login.text
        return client

    return _make


@pytest.fixture()
def client(make_client):
    return make_client(FakeGrader())
