"""组卷：按题型 / 分值 / 难度 / 知识点从题库取题，落库为一份试卷。

一条原则：试卷是"题序 + 分值"的唯一真相。答题卡和 Word 卷子都从 PaperItem
派生，任何一处改动都会改变试卷指纹，从而要求重新出卡。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Paper, PaperItem, Question

DEFAULT_LINES = {
    "fill_blank": 3,
    "short_answer": 8,
    "essay": 20,
}


@dataclass
class SectionRule:
    qtype: str
    count: int
    score: float
    difficulty: tuple[int, int] = (1, 5)
    knowledge_point_ids: list[int] = field(default_factory=list)


@dataclass
class ComposeResult:
    paper: Paper
    shortages: list[str]  # 某类题源不足时记下来，而不是静默少题


def select_questions(
    session: Session,
    *,
    subject_id: int,
    rules: list[SectionRule],
    exclude_ids: set[int] | None = None,
) -> tuple[list[tuple[Question, SectionRule]], list[str]]:
    used: set[int] = set(exclude_ids or ())
    chosen: list[tuple[Question, SectionRule]] = []
    shortages: list[str] = []

    for rule in rules:
        stmt = (
            select(Question)
            .where(
                Question.subject_id == subject_id,
                Question.qtype == rule.qtype,
                Question.status == "active",
                Question.difficulty >= rule.difficulty[0],
                Question.difficulty <= rule.difficulty[1],
            )
            .order_by(Question.difficulty, Question.id)
        )
        pool = list(session.scalars(stmt).all())

        if rule.knowledge_point_ids:
            wanted = set(rule.knowledge_point_ids)
            pool = [q for q in pool if {kp.id for kp in q.knowledge_points} & wanted]

        available = [q for q in pool if q.id not in used]
        picked = available[: rule.count]
        if len(picked) < rule.count:
            shortages.append(f"{rule.qtype} 需要 {rule.count} 题，题库仅剩 {len(picked)} 题可用")

        for q in picked:
            used.add(q.id)
        chosen.extend((q, rule) for q in picked)

    return chosen, shortages


def create_paper(
    session: Session,
    *,
    title: str,
    subject_id: int,
    chosen: list[tuple[Question, SectionRule]],
    grade: str | None = None,
    exam_type: str | None = None,
    duration_min: int = 90,
) -> Paper:
    paper = Paper(title=title, subject_id=subject_id, grade=grade,
                  exam_type=exam_type, duration_min=duration_min, total_score=0.0)

    total = 0.0
    for seq, (q, rule) in enumerate(chosen):
        total += float(rule.score)
        paper.items.append(
            PaperItem(
                question_id=q.id,
                seq=seq,
                no=seq + 1,
                score=float(rule.score),
                answer_lines=DEFAULT_LINES.get(q.qtype, 0),
            )
        )
    paper.total_score = round(total, 2)

    session.add(paper)
    session.flush()
    return paper


def compose(
    session: Session,
    *,
    title: str,
    subject_id: int,
    rules: list[SectionRule],
    grade: str | None = None,
    exam_type: str | None = None,
    duration_min: int = 90,
) -> ComposeResult:
    chosen, shortages = select_questions(session, subject_id=subject_id, rules=rules)
    paper = create_paper(session, title=title, subject_id=subject_id, chosen=chosen,
                         grade=grade, exam_type=exam_type, duration_min=duration_min)
    return ComposeResult(paper=paper, shortages=shortages)


def paper_payload(paper: Paper) -> list[dict[str, Any]]:
    """把试卷摊平成一份中性数据，Word 导出与答题卡排版共用，保证三件套一致。"""
    payload: list[dict[str, Any]] = []
    for item in sorted(paper.items, key=lambda x: x.no):
        q: Question = item.question
        payload.append(
            {
                "question_id": str(q.id),
                "no": item.no,
                "type": q.qtype,
                "score": item.score,
                "stem": q.stem,
                "options": q.options or [],
                "answer": q.answer,
                "analysis": q.analysis,
                "rubric": [{"text": r.text, "score": r.score} for r in q.rubric],
                "lines": item.answer_lines or DEFAULT_LINES.get(q.qtype, 0),
            }
        )
    return payload
