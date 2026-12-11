"""领域模型：题库 → 试卷 → 考试 → 答题卡 → 判分。

设计要点：
1. 题目答案与评分标准分离。客观题答案存在 Question.answer，
   主观题按得分点拆到 RubricPoint，这是 AI 评分可解释、可申诉的前提。
2. 答题卡模板版本化。一次考试对应一份固定的坐标快照（AnswerSheet.spec_json），
   试卷题序变了必须重新出卡，历史考试的坐标不能被覆盖。
3. 判分结果按题存储，带 method / confidence / needs_review，
   保证"AI 预评 + 人工确认"这条链路可以追溯。
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


question_knowledge_point = Table(
    "question_knowledge_point",
    Base.metadata,
    Column("question_id", ForeignKey("question.id", ondelete="CASCADE"), primary_key=True),
    Column("knowledge_point_id", ForeignKey("knowledge_point.id", ondelete="CASCADE"), primary_key=True),
)


# --------------------------------------------------------------------------
# 基础字典
# --------------------------------------------------------------------------


class Subject(Base):
    __tablename__ = "subject"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True)
    code: Mapped[str | None] = mapped_column(String(16))


class KnowledgePoint(Base):
    __tablename__ = "knowledge_point"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subject.id"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("knowledge_point.id"))
    name: Mapped[str] = mapped_column(String(64))

    children: Mapped[list[KnowledgePoint]] = relationship(
        back_populates="parent", cascade="all, delete-orphan"
    )
    parent: Mapped[KnowledgePoint | None] = relationship(
        back_populates="children", remote_side=[id]
    )


class SchoolClass(Base):
    __tablename__ = "school_class"

    id: Mapped[int] = mapped_column(primary_key=True)
    grade: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(32))


class Tag(Base):
    """学科内的自由标签，如“易错题”“压轴题”“真题”。

    标签学科内唯一：不同学科可以有同名标签，但语义互不影响。
    """

    __tablename__ = "tag"
    __table_args__ = (UniqueConstraint("subject_id", "name", name="uq_tag_subject_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subject.id"), index=True)
    name: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)


question_tag = Table(
    "question_tag",
    Base.metadata,
    Column("question_id", ForeignKey("question.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True),
)


class Student(Base):
    __tablename__ = "student"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_no: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(32))
    class_id: Mapped[int | None] = mapped_column(ForeignKey("school_class.id"))


class User(Base):
    """系统账号。admin 可管理用户；teacher 使用题库、组卷与阅卷功能。"""

    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    name: Mapped[str] = mapped_column(String(32), default="")
    role: Mapped[str] = mapped_column(String(16), default="teacher")  # admin | teacher
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)


# --------------------------------------------------------------------------
# 题库
# --------------------------------------------------------------------------


class Question(Base):
    __tablename__ = "question"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subject.id"), index=True)

    # single_choice | multi_choice | judge | fill_blank | short_answer | essay
    qtype: Mapped[str] = mapped_column(String(24), index=True)
    stem: Mapped[str] = mapped_column(Text)
    image_urls: Mapped[list | None] = mapped_column(JSON)
    options: Mapped[list | None] = mapped_column(JSON)  # [{"key":"A","text":"..."}]
    answer: Mapped[list | dict | None] = mapped_column(JSON)  # 客观题 ["B"]；主观题存参考答案
    analysis: Mapped[str | None] = mapped_column(Text)

    difficulty: Mapped[int] = mapped_column(Integer, default=3)  # 1 易 ~ 5 难
    default_score: Mapped[float] = mapped_column(Float, default=5.0)
    source: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="active")

    created_by: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    knowledge_points: Mapped[list[KnowledgePoint]] = relationship(secondary=question_knowledge_point)
    tags: Mapped[list[Tag]] = relationship(secondary=question_tag, order_by="Tag.id")
    rubric: Mapped[list[RubricPoint]] = relationship(
        back_populates="question", cascade="all, delete-orphan", order_by="RubricPoint.seq"
    )


class RubricPoint(Base):
    """主观题得分点。LLM 逐点判定命中与否，分数由系统求和，而不是让模型直接报总分。"""

    __tablename__ = "rubric_point"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("question.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    # 命中判定依据，供 prompt 使用
    keywords: Mapped[list | None] = mapped_column(JSON)

    question: Mapped[Question] = relationship(back_populates="rubric")


# --------------------------------------------------------------------------
# 试卷与考试
# --------------------------------------------------------------------------


class Paper(Base):
    __tablename__ = "paper"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    subject_id: Mapped[int] = mapped_column(ForeignKey("subject.id"))
    grade: Mapped[str | None] = mapped_column(String(16))
    exam_type: Mapped[str | None] = mapped_column(String(24))  # 周测 / 月考 / 期中
    duration_min: Mapped[int] = mapped_column(Integer, default=90)
    total_score: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)

    items: Mapped[list[PaperItem]] = relationship(
        back_populates="paper", cascade="all, delete-orphan", order_by="PaperItem.seq"
    )


class PaperItem(Base):
    """试卷中的一道题。题序与分值以这里为准，改动即视为新版试卷。"""

    __tablename__ = "paper_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("paper.id", ondelete="CASCADE"), index=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("question.id"))
    seq: Mapped[int] = mapped_column(Integer, default=0)
    no: Mapped[int] = mapped_column(Integer, default=0)  # 卷面题号
    section: Mapped[str | None] = mapped_column(String(32))
    score: Mapped[float] = mapped_column(Float, default=0.0)
    # 主观题答题框高度，按行数换算
    answer_lines: Mapped[int] = mapped_column(Integer, default=0)

    paper: Mapped[Paper] = relationship(back_populates="items")
    question: Mapped[Question] = relationship()


class Exam(Base):
    __tablename__ = "exam"

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("paper.id"))
    name: Mapped[str] = mapped_column(String(128))
    class_id: Mapped[int | None] = mapped_column(ForeignKey("school_class.id"))
    exam_date: Mapped[dt.date | None] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)


# --------------------------------------------------------------------------
# 答题卡与扫描提交
# --------------------------------------------------------------------------


class AnswerSheet(Base):
    """答题卡模板快照。spec_json 一旦签发不可修改，重新出卡生成新版本。"""

    __tablename__ = "answer_sheet"

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("paper.id"), index=True)
    exam_id: Mapped[int | None] = mapped_column(ForeignKey("exam.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    spec_version: Mapped[str] = mapped_column(String(16), default="1.0")
    page_count: Mapped[int] = mapped_column(Integer, default=1)
    spec_json: Mapped[dict] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    pdf_path: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)


class Submission(Base):
    """一份学生答卷（可能多页扫描图）。"""

    __tablename__ = "submission"

    id: Mapped[int] = mapped_column(primary_key=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exam.id"), index=True)
    student_id: Mapped[int | None] = mapped_column(ForeignKey("student.id"))
    student_no_detected: Mapped[str | None] = mapped_column(String(24))
    image_paths: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(16), default="scanner")  # scanner | phone

    # pending | recognized | reviewing | done | rejected
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # manual：主观题直接人工阅卷；ai：先 AI 预评，再由人工确认
    grading_mode: Mapped[str] = mapped_column(String(16), default="manual")
    total_score: Mapped[float | None] = mapped_column(Float)
    quality_flags: Mapped[list | None] = mapped_column(JSON)  # 模糊/过曝/缺页
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)


class GradingResult(Base):
    """单题判分结果。LLM 与规则的结果都落在这里，便于复核与申诉。"""

    __tablename__ = "grading_result"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submission.id", ondelete="CASCADE"), index=True)
    paper_item_id: Mapped[int] = mapped_column(ForeignKey("paper_item.id"))

    method: Mapped[str] = mapped_column(String(16))  # omr | ocr | llm | manual
    raw_answer: Mapped[str | None] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    max_score: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    detail: Mapped[dict | None] = mapped_column(JSON)  # 逐得分点命中情况
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(32))
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class GradingJob(Base):
    """异步判分任务。

    判分动作落库而不是只放在内存里，服务重启后未完成的任务可以继续跑；
    状态流转：queued → running → done / failed。
    """

    __tablename__ = "grading_job"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("submission.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default="ai_grade")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.now)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
