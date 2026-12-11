"""接口层的请求 / 响应模型。

请求模型只做"形状与范围"校验，业务约束（学科是否存在、题源够不够）
留在路由层校验并返回带说明的 4xx，避免老师看到一坨 Pydantic 原始报错。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------
# 学科与知识点
# --------------------------------------------------------------------------


class SubjectIn(BaseModel):
    name: str
    code: str | None = None


class SubjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str | None = None


class KnowledgePointIn(BaseModel):
    name: str
    parent_id: int | None = None


class KnowledgePointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    subject_id: int
    parent_id: int | None = None
    name: str


class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)


class TagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    subject_id: int
    name: str
    question_count: int = 0


# --------------------------------------------------------------------------
# 题目
# --------------------------------------------------------------------------


class OptionIn(BaseModel):
    key: str
    text: str


class RubricPointIn(BaseModel):
    text: str
    score: float = 0.0
    seq: int | None = None
    keywords: list[str] | None = None


class RubricPointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seq: int
    text: str
    score: float
    keywords: list[str] | None = None


class QuestionIn(BaseModel):
    subject_id: int
    qtype: str
    stem: str
    image_urls: list[str] | None = None
    options: list[OptionIn] | None = None
    # 客观题 ["B"]；主观题 {"reference": "..."}；判断题 ["T"] / ["F"]
    answer: Any = None
    analysis: str | None = None
    difficulty: int = Field(3, ge=1, le=5)
    default_score: float = Field(5.0, ge=0)
    source: str | None = None
    status: str = "active"
    knowledge_point_ids: list[int] = Field(default_factory=list)
    tag_ids: list[int] = Field(default_factory=list)
    rubric: list[RubricPointIn] = Field(default_factory=list)


class QuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    subject_id: int
    qtype: str
    stem: str
    image_urls: list | None = None
    options: list | None = None
    answer: Any = None
    analysis: str | None = None
    difficulty: int
    default_score: float
    source: str | None = None
    status: str
    knowledge_points: list[KnowledgePointOut] = Field(default_factory=list)
    tags: list[TagOut] = Field(default_factory=list)
    rubric: list[RubricPointOut] = Field(default_factory=list)


class BulkQuestionsIn(BaseModel):
    questions: list[QuestionIn] = Field(min_length=1)


class BulkResult(BaseModel):
    count: int
    ids: list[int]


# --------------------------------------------------------------------------
# 试卷
# --------------------------------------------------------------------------


class RuleIn(BaseModel):
    qtype: str
    count: int = Field(gt=0)
    score: float = Field(ge=0)
    difficulty: tuple[int, int] = (1, 5)
    knowledge_point_ids: list[int] = Field(default_factory=list)


class ComposeIn(BaseModel):
    title: str
    subject_id: int
    grade: str | None = None
    exam_type: str | None = None
    duration_min: int = 90
    rules: list[RuleIn] = Field(min_length=1)


class PaperItemIn(BaseModel):
    question_id: int
    score: float | None = None
    section: str | None = None
    answer_lines: int | None = None


class PaperCreateIn(BaseModel):
    title: str
    subject_id: int
    grade: str | None = None
    exam_type: str | None = None
    duration_min: int = 90
    items: list[PaperItemIn] = Field(min_length=1)


class PaperOut(BaseModel):
    id: int
    title: str
    subject_id: int
    grade: str | None = None
    exam_type: str | None = None
    duration_min: int
    total_score: float
    status: str
    created_at: dt.datetime
    items: list[dict] = Field(default_factory=list)
    shortages: list[str] = Field(default_factory=list)


class ExportIn(BaseModel):
    subtitle: str = ""


class ExportOut(BaseModel):
    paper_id: int
    answer_sheet_id: int
    version: int
    sheet_id: str
    checksum: str
    page_count: int
    files: dict[str, str]


class AnswerSheetOut(BaseModel):
    id: int
    paper_id: int
    exam_id: int | None = None
    version: int
    page_count: int
    checksum: str
    pdf_url: str | None = None
    created_at: dt.datetime
    spec: dict | None = None


# --------------------------------------------------------------------------
# 班级、学生、考试
# --------------------------------------------------------------------------


class ClassIn(BaseModel):
    grade: str
    name: str


class ClassOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grade: str
    name: str


class StudentIn(BaseModel):
    student_no: str
    name: str
    class_id: int | None = None


class StudentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    student_no: str
    name: str
    class_id: int | None = None


class ExamIn(BaseModel):
    paper_id: int
    name: str
    class_id: int | None = None
    exam_date: dt.date | None = None


class ExamOut(BaseModel):
    id: int
    paper_id: int
    paper_title: str | None = None
    name: str
    class_id: int | None = None
    exam_date: dt.date | None = None
    created_at: dt.datetime
    full_score: float = 0.0
    submission_count: int = 0


# --------------------------------------------------------------------------
# 答卷与判分
# --------------------------------------------------------------------------


class GradingResultOut(BaseModel):
    id: int
    paper_item_id: int
    no: int | None = None
    qtype: str | None = None
    stem: str | None = None
    method: str
    raw_answer: str | None = None
    score: float
    max_score: float
    confidence: float
    detail: dict | None = None
    crop_url: str | None = None
    needs_review: bool
    reviewed_by: str | None = None
    reviewed_at: dt.datetime | None = None


class SubmissionOut(BaseModel):
    id: int
    exam_id: int
    student_id: int | None = None
    student_no_detected: str | None = None
    image_paths: list[str] = Field(default_factory=list)
    source: str
    status: str
    grading_mode: str = "manual"
    total_score: float | None = None
    quality_flags: list[str] = Field(default_factory=list)
    created_at: dt.datetime
    results: list[GradingResultOut] = Field(default_factory=list)
    ai_job: dict | None = None


class ReviewIn(BaseModel):
    score: float = Field(ge=0)
    raw_answer: str | None = None
    comment: str | None = None
    reviewed_by: str | None = None


class ScoreRow(BaseModel):
    submission_id: int
    student_no: str | None = None
    student_name: str | None = None
    total_score: float | None = None
    status: str
    needs_review: int = 0


class ScoreboardOut(BaseModel):
    exam_id: int
    paper_id: int | None = None
    full_score: float | None = None
    submissions: list[ScoreRow] = Field(default_factory=list)


class GradingJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    submission_id: int
    kind: str
    status: str
    attempts: int
    error: str | None = None
    created_at: dt.datetime
    started_at: dt.datetime | None = None
    finished_at: dt.datetime | None = None


# --------------------------------------------------------------------------
# 账号与登录
# --------------------------------------------------------------------------


class LoginIn(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    name: str
    role: str
    is_active: bool
    created_at: dt.datetime


class UserCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    name: str = ""
    role: str = "teacher"


class UserUpdateIn(BaseModel):
    name: str | None = None
    password: str | None = Field(None, min_length=6, max_length=128)
    role: str | None = None
    is_active: bool | None = None
