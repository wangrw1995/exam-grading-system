"""试卷接口：自动组卷 / 手动选题、三件套导出、答题卡版本查询。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_media_root, get_session
from app.api.schemas import (
    AnswerSheetOut,
    ComposeIn,
    ExportIn,
    ExportOut,
    PaperCreateIn,
    PaperOut,
)
from app.api.service import answer_sheet_out, export_paper_bundle, paper_out
from app.models import AnswerSheet, Paper, Question, Subject
from app.paper import SectionRule, compose
from app.paper.compose import create_paper

router = APIRouter(prefix="/api", tags=["试卷"])


# --------------------------------------------------------------------------
# 组卷
# --------------------------------------------------------------------------


@router.post("/papers/compose", response_model=PaperOut, status_code=201)
def compose_paper(payload: ComposeIn, session: Session = Depends(get_session)):
    """按蓝图自动组卷。题源不足时返回 shortages，让老师知道缺哪类题。"""
    if session.get(Subject, payload.subject_id) is None:
        raise HTTPException(status_code=400, detail=f"学科 {payload.subject_id} 不存在")

    rules = [
        SectionRule(
            qtype=rule.qtype,
            count=rule.count,
            score=rule.score,
            difficulty=tuple(rule.difficulty),
            knowledge_point_ids=rule.knowledge_point_ids,
        )
        for rule in payload.rules
    ]
    result = compose(
        session,
        title=payload.title,
        subject_id=payload.subject_id,
        rules=rules,
        grade=payload.grade,
        exam_type=payload.exam_type,
        duration_min=payload.duration_min,
    )
    session.commit()

    data = paper_out(result.paper)
    data["shortages"] = result.shortages
    return data


@router.post("/papers", response_model=PaperOut, status_code=201)
def create_manual_paper(payload: PaperCreateIn, session: Session = Depends(get_session)):
    """手动选题组卷。顺序即卷面题序，分值不填则取题目默认分。"""
    if session.get(Subject, payload.subject_id) is None:
        raise HTTPException(status_code=400, detail=f"学科 {payload.subject_id} 不存在")

    chosen = []
    for spec in payload.items:
        question = session.get(Question, spec.question_id)
        if question is None:
            raise HTTPException(status_code=400, detail=f"题目 {spec.question_id} 不存在")
        if question.subject_id != payload.subject_id:
            raise HTTPException(status_code=400, detail=f"题目 {question.id} 不属于该学科")
        score = spec.score if spec.score is not None else question.default_score
        chosen.append((question, SectionRule(qtype=question.qtype, count=1, score=score)))

    paper = create_paper(
        session,
        title=payload.title,
        subject_id=payload.subject_id,
        chosen=chosen,
        grade=payload.grade,
        exam_type=payload.exam_type,
        duration_min=payload.duration_min,
    )

    for item, spec in zip(paper.items, payload.items):
        if spec.section is not None:
            item.section = spec.section
        if spec.answer_lines is not None:
            item.answer_lines = spec.answer_lines

    session.commit()
    return paper_out(paper)


# --------------------------------------------------------------------------
# 查询
# --------------------------------------------------------------------------


@router.get("/papers", response_model=list[PaperOut])
def list_papers(
    subject_id: int | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
):
    stmt = select(Paper)
    if subject_id is not None:
        stmt = stmt.where(Paper.subject_id == subject_id)
    stmt = stmt.order_by(Paper.id.desc()).limit(limit).offset(offset)
    return [paper_out(p) for p in session.scalars(stmt).all()]


@router.get("/papers/{paper_id}", response_model=PaperOut)
def get_paper(paper_id: int, session: Session = Depends(get_session)):
    return paper_out(_require_paper(session, paper_id))


# --------------------------------------------------------------------------
# 导出三件套
# --------------------------------------------------------------------------


@router.post("/papers/{paper_id}/export", response_model=ExportOut, status_code=201)
def export_paper(
    paper_id: int,
    request: Request,
    payload: ExportIn | None = None,
    session: Session = Depends(get_session),
):
    """生成学生版、教师版 Word 与答题卡 PDF/JSON，并写入新的答题卡版本。"""
    paper = _require_paper(session, paper_id)
    return export_paper_bundle(
        session,
        paper,
        get_media_root(request),
        subtitle=payload.subtitle if payload else "",
    )


@router.get("/papers/{paper_id}/answer-sheets", response_model=list[AnswerSheetOut])
def list_answer_sheets(
    paper_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """列出该试卷的答题卡模板版本（不含各考试的快照副本）。"""
    _require_paper(session, paper_id)
    stmt = (
        select(AnswerSheet)
        .where(AnswerSheet.paper_id == paper_id, AnswerSheet.exam_id.is_(None))
        .order_by(AnswerSheet.version.desc(), AnswerSheet.id.desc())
    )
    sheets = session.scalars(stmt).all()
    root = get_media_root(request)
    return [answer_sheet_out(s, root) for s in sheets]


@router.get("/papers/{paper_id}/sheet", response_model=AnswerSheetOut)
def get_answer_sheet(
    paper_id: int,
    request: Request,
    sheet_id: str | None = None,
    version: int | None = None,
    session: Session = Depends(get_session),
):
    """取某份答题卡的坐标表。不传版本则取最新版。"""
    _require_paper(session, paper_id)
    stmt = select(AnswerSheet).where(
        AnswerSheet.paper_id == paper_id, AnswerSheet.exam_id.is_(None)
    )
    if version is not None:
        stmt = stmt.where(AnswerSheet.version == version)
    stmt = stmt.order_by(AnswerSheet.version.desc(), AnswerSheet.id.desc())
    sheets = session.scalars(stmt).all()

    if sheet_id:
        sheets = [s for s in sheets if s.spec_json.get("sheet_id") == sheet_id]

    sheet = sheets[0] if sheets else None
    if sheet is None:
        raise HTTPException(status_code=404, detail="该试卷尚未导出答题卡")
    return answer_sheet_out(sheet, get_media_root(request), with_spec=True)


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------


def _require_paper(session: Session, paper_id: int) -> Paper:
    paper = session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail=f"试卷 {paper_id} 不存在")
    return paper
