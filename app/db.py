"""数据库连接与初始化。单校自用，默认 SQLite，可切 Postgres。"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base

DEFAULT_DB_PATH = Path(os.environ.get("EXAM_DB", Path(__file__).resolve().parent.parent / "data" / "exam.db"))
DATABASE_URL = os.environ.get("EXAM_DB_URL") or f"sqlite:///{DEFAULT_DB_PATH}"

if DATABASE_URL.startswith("sqlite:///"):
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# 后台判分线程与请求线程会同时读写 SQLite，给连接留出等锁时间
_connect_args = {"timeout": 15} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, future=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def init_db() -> None:
    """建表 + 补历史库缺失的列。生产环境再重时应改用 Alembic 迁移。"""
    Base.metadata.create_all(engine)
    upgrade_sqlite_schema(engine)
    if engine.dialect.name == "sqlite":
        # WAL 允许读写并行；单机多线程场景比默认 journal 更稳
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")


# 历史库需要补齐的列。create_all 只建新表，不会给已有表加列。
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "submission": {"grading_mode": "VARCHAR(16) DEFAULT 'manual'"},
}


def upgrade_sqlite_schema(bind) -> None:
    """SQLite 单机场景的轻量补列，避免老库升级后因缺列直接报错。"""
    if bind.dialect.name != "sqlite":
        return

    with bind.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            existing = {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{table}")')}
            if not existing:
                continue  # 表不存在，create_all 已负责新建
            for name, ddl in columns.items():
                if name not in existing:
                    conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN {name} {ddl}')
