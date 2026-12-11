"""题库接口：学科、知识点、题目（含批量导入）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.api.schemas import (
    BulkQuestionsIn,
    BulkResult,
    KnowledgePointIn,
    KnowledgePointOut,
    QuestionIn,
    QuestionOut,
    SubjectIn,
    SubjectOut,
    TagIn,
    TagOut,
)
from app.models import KnowledgePoint, Question, RubricPoint, Subject, Tag, question_tag

router = APIRouter(prefix="/api", tags=["题库"])


# --------------------------------------------------------------------------
# 学科
# --------------------------------------------------------------------------


@router.get("/subjects", response_model=list[SubjectOut])
def list_subjects(session: Session = Depends(get_session)):
    return session.scalars(select(Subject).order_by(Subject.id)).all()


@router.post("/subjects", response_model=SubjectOut, status_code=201)
def create_subject(payload: SubjectIn, session: Session = Depends(get_session)):
    subject = Subject(name=payload.name, code=payload.code)
    session.add(subject)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=f"学科「{payload.name}」已存在") from None
    return subject


# --------------------------------------------------------------------------
# 知识点
# --------------------------------------------------------------------------


@router.get("/subjects/{subject_id}/knowledge-points", response_model=list[KnowledgePointOut])
def list_knowledge_points(subject_id: int, session: Session = Depends(get_session)):
    _require_subject(session, subject_id)
    stmt = (
        select(KnowledgePoint)
        .where(KnowledgePoint.subject_id == subject_id)
        .order_by(KnowledgePoint.id)
    )
    return session.scalars(stmt).all()


@router.post(
    "/subjects/{subject_id}/knowledge-points",
    response_model=KnowledgePointOut,
    status_code=201,
)
def create_knowledge_point(
    subject_id: int,
    payload: KnowledgePointIn,
    session: Session = Depends(get_session),
):
    _require_subject(session, subject_id)
    if payload.parent_id is not None:
        parent = session.get(KnowledgePoint, payload.parent_id)
        if parent is None or parent.subject_id != subject_id:
            raise HTTPException(status_code=400, detail="上级知识点不属于该学科")

    kp = KnowledgePoint(subject_id=subject_id, name=payload.name, parent_id=payload.parent_id)
    session.add(kp)
    session.commit()
    return kp


# --------------------------------------------------------------------------
# 标签
# --------------------------------------------------------------------------


@router.get("/subjects/{subject_id}/tags", response_model=list[TagOut])
def list_tags(subject_id: int, session: Session = Depends(get_session)):
    _require_subject(session, subject_id)
    tags = session.scalars(
        select(Tag).where(Tag.subject_id == subject_id).order_by(Tag.id)
    ).all()
    counts = dict(
        session.execute(
            select(question_tag.c.tag_id, func.count(question_tag.c.question_id)).group_by(
                question_tag.c.tag_id
            )
        ).all()
    )
    return [
        TagOut(
            id=tag.id,
            subject_id=tag.subject_id,
            name=tag.name,
            question_count=counts.get(tag.id, 0),
        )
        for tag in tags
    ]


@router.post("/subjects/{subject_id}/tags", response_model=TagOut, status_code=201)
def create_tag(
    subject_id: int,
    payload: TagIn,
    session: Session = Depends(get_session),
):
    _require_subject(session, subject_id)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="标签名不能为空")

    tag = Tag(subject_id=subject_id, name=name)
    session.add(tag)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=f"标签「{name}」已存在") from None
    return tag


@router.put("/tags/{tag_id}", response_model=TagOut)
def rename_tag(
    tag_id: int,
    payload: TagIn,
    session: Session = Depends(get_session),
):
    tag = _require_tag(session, tag_id)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="标签名不能为空")

    tag.name = name
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=f"标签「{name}」已存在") from None
    return tag


@router.delete("/tags/{tag_id}", status_code=204)
def delete_tag(tag_id: int, session: Session = Depends(get_session)):
    """删除标签，同时清理它与题目的关联；题目本身不受影响。"""
    tag = _require_tag(session, tag_id)
    session.execute(delete(question_tag).where(question_tag.c.tag_id == tag_id))
    session.delete(tag)
    session.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------
# 题目
# --------------------------------------------------------------------------


@router.get("/questions", response_model=list[QuestionOut])
def list_questions(
    subject_id: int | None = None,
    qtype: str | None = None,
    difficulty: int | None = Query(None, ge=1, le=5),
    knowledge_point_id: int | None = None,
    tag_id: int | None = None,
    status: str | None = None,
    keyword: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
):
    stmt = select(Question)
    if subject_id is not None:
        stmt = stmt.where(Question.subject_id == subject_id)
    if qtype:
        stmt = stmt.where(Question.qtype == qtype)
    if difficulty is not None:
        stmt = stmt.where(Question.difficulty == difficulty)
    if knowledge_point_id is not None:
        stmt = stmt.where(Question.knowledge_points.any(KnowledgePoint.id == knowledge_point_id))
    if tag_id is not None:
        stmt = stmt.where(Question.tags.any(Tag.id == tag_id))
    if status:
        stmt = stmt.where(Question.status == status)
    if keyword:
        stmt = stmt.where(Question.stem.contains(keyword))
    stmt = stmt.order_by(Question.id).limit(limit).offset(offset)
    return session.scalars(stmt).all()


@router.get("/questions/{question_id}", response_model=QuestionOut)
def get_question(question_id: int, session: Session = Depends(get_session)):
    return _require_question(session, question_id)


@router.post("/questions", response_model=QuestionOut, status_code=201)
def create_question(payload: QuestionIn, session: Session = Depends(get_session)):
    question = Question()
    _apply_question(session, question, payload)
    session.add(question)
    session.commit()
    return question


@router.post("/questions/bulk", response_model=BulkResult, status_code=201)
def bulk_create_questions(payload: BulkQuestionsIn, session: Session = Depends(get_session)):
    """批量导入。整批要么全部成功，要么全部不落库，避免半截数据。"""
    created: list[Question] = []
    for item in payload.questions:
        question = Question()
        _apply_question(session, question, item)
        session.add(question)
        created.append(question)
    session.commit()
    return {"count": len(created), "ids": [q.id for q in created]}


@router.put("/questions/{question_id}", response_model=QuestionOut)
def update_question(
    question_id: int,
    payload: QuestionIn,
    session: Session = Depends(get_session),
):
    question = _require_question(session, question_id)
    _apply_question(session, question, payload)
    session.commit()
    return question


@router.delete("/questions/{question_id}", status_code=204)
def archive_question(question_id: int, session: Session = Depends(get_session)):
    """软删除。题目可能已被历史试卷引用，物理删除会让旧卷子失去题干。"""
    question = _require_question(session, question_id)
    question.status = "archived"
    session.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------


def _require_subject(session: Session, subject_id: int) -> Subject:
    subject = session.get(Subject, subject_id)
    if subject is None:
        raise HTTPException(status_code=404, detail=f"学科 {subject_id} 不存在")
    return subject


def _require_question(session: Session, question_id: int) -> Question:
    question = session.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail=f"题目 {question_id} 不存在")
    return question


def _require_tag(session: Session, tag_id: int) -> Tag:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail=f"标签 {tag_id} 不存在")
    return tag


def _resolve_tags(session: Session, subject_id: int, ids: list[int]) -> list[Tag]:
    if not ids:
        return []
    unique = list(dict.fromkeys(ids))
    tags = list(session.scalars(select(Tag).where(Tag.id.in_(unique))))
    if len(tags) != len(unique):
        raise HTTPException(status_code=400, detail="存在无效的标签 ID")
    bad = [tag.id for tag in tags if tag.subject_id != subject_id]
    if bad:
        raise HTTPException(status_code=400, detail=f"标签 {bad} 不属于该学科")
    return tags


def _resolve_knowledge_points(session: Session, subject_id: int, ids: list[int]) -> list[KnowledgePoint]:
    if not ids:
        return []
    unique = list(dict.fromkeys(ids))
    points = list(session.scalars(select(KnowledgePoint).where(KnowledgePoint.id.in_(unique))))
    if len(points) != len(unique):
        raise HTTPException(status_code=400, detail="存在无效的知识点 ID")
    bad = [kp.id for kp in points if kp.subject_id != subject_id]
    if bad:
        raise HTTPException(status_code=400, detail=f"知识点 {bad} 不属于该学科")
    return points


def _apply_question(session: Session, question: Question, payload: QuestionIn) -> None:
    _require_subject(session, payload.subject_id)

    question.subject_id = payload.subject_id
    question.qtype = payload.qtype
    question.stem = payload.stem
    question.image_urls = payload.image_urls
    question.options = [o.model_dump() for o in payload.options] if payload.options else None
    question.answer = payload.answer
    question.analysis = payload.analysis
    question.difficulty = payload.difficulty
    question.default_score = payload.default_score
    question.source = payload.source
    question.status = payload.status

    question.knowledge_points = _resolve_knowledge_points(
        session, payload.subject_id, payload.knowledge_point_ids
    )
    question.tags = _resolve_tags(session, payload.subject_id, payload.tag_ids)
    question.rubric = [
        RubricPoint(
            seq=rp.seq if rp.seq is not None else index,
            text=rp.text,
            score=rp.score,
            keywords=rp.keywords,
        )
        for index, rp in enumerate(payload.rubric)
    ]
