"""考试基础数据与考试场次：班级、学生、考试。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.api.schemas import (
    ClassIn,
    ClassOut,
    ExamIn,
    ExamOut,
    StudentIn,
    StudentOut,
)
from app.api.service import exam_out, latest_sheet
from app.models import AnswerSheet, Exam, Paper, SchoolClass, Student

router = APIRouter(prefix="/api", tags=["考试"])


# --------------------------------------------------------------------------
# 班级与学生
# --------------------------------------------------------------------------


@router.get("/classes", response_model=list[ClassOut])
def list_classes(session: Session = Depends(get_session)):
    return session.scalars(select(SchoolClass).order_by(SchoolClass.id)).all()


@router.post("/classes", response_model=ClassOut, status_code=201)
def create_class(payload: ClassIn, session: Session = Depends(get_session)):
    klass = SchoolClass(grade=payload.grade, name=payload.name)
    session.add(klass)
    session.commit()
    return klass


@router.get("/students", response_model=list[StudentOut])
def list_students(
    class_id: int | None = None,
    keyword: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
):
    stmt = select(Student)
    if class_id is not None:
        stmt = stmt.where(Student.class_id == class_id)
    if keyword:
        stmt = stmt.where(Student.name.contains(keyword) | Student.student_no.contains(keyword))
    stmt = stmt.order_by(Student.id).limit(limit).offset(offset)
    return session.scalars(stmt).all()


@router.post("/students", response_model=StudentOut, status_code=201)
def create_student(payload: StudentIn, session: Session = Depends(get_session)):
    if payload.class_id is not None and session.get(SchoolClass, payload.class_id) is None:
        raise HTTPException(status_code=400, detail=f"班级 {payload.class_id} 不存在")

    student = Student(student_no=payload.student_no, name=payload.name, class_id=payload.class_id)
    session.add(student)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=f"学号 {payload.student_no} 已存在") from None
    return student


# --------------------------------------------------------------------------
# 考试
# --------------------------------------------------------------------------


@router.post("/exams", response_model=ExamOut, status_code=201)
def create_exam(payload: ExamIn, session: Session = Depends(get_session)):
    paper = session.get(Paper, payload.paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail=f"试卷 {payload.paper_id} 不存在")
    if payload.class_id is not None and session.get(SchoolClass, payload.class_id) is None:
        raise HTTPException(status_code=400, detail=f"班级 {payload.class_id} 不存在")

    exam = Exam(
        paper_id=paper.id,
        name=payload.name,
        class_id=payload.class_id,
        exam_date=payload.exam_date,
    )
    session.add(exam)
    session.flush()

    # 若试卷已经出过答题卡，为本次考试复制一份快照：历史考试坐标互不影响
    source = latest_sheet(session, paper.id)
    if source is not None:
        session.add(
            AnswerSheet(
                paper_id=paper.id,
                exam_id=exam.id,
                version=source.version,
                spec_version=source.spec_version,
                page_count=source.page_count,
                spec_json=source.spec_json,
                checksum=source.checksum,
                pdf_path=source.pdf_path,
            )
        )

    session.commit()
    return exam_out(session, exam)


@router.get("/exams", response_model=list[ExamOut])
def list_exams(
    paper_id: int | None = None,
    class_id: int | None = None,
    session: Session = Depends(get_session),
):
    stmt = select(Exam)
    if paper_id is not None:
        stmt = stmt.where(Exam.paper_id == paper_id)
    if class_id is not None:
        stmt = stmt.where(Exam.class_id == class_id)
    stmt = stmt.order_by(Exam.id.desc())
    return [exam_out(session, e) for e in session.scalars(stmt).all()]


@router.get("/exams/{exam_id}", response_model=ExamOut)
def get_exam(exam_id: int, session: Session = Depends(get_session)):
    return exam_out(session, _require_exam(session, exam_id))


def _require_exam(session: Session, exam_id: int) -> Exam:
    exam = session.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(status_code=404, detail=f"考试 {exam_id} 不存在")
    return exam
