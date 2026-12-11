"""组卷 → 学生卷 + 教师卷 + 答题卡，验证三件套来自同一份试卷。

运行：
    python3 scripts/demo_paper.py
产物：
    out/paper_student.docx   学生版
    out/paper_teacher.docx   教师版（含答案、解析、评分要点）
    out/paper_sheet.pdf      答题卡
    out/paper_sheet.json     答题卡坐标
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import seed
from app.answersheet import build_spec, render_pdf
from app.models import Base
from app.paper import (
    SectionRule,
    compose,
    export_paper_docx,
    paper_payload,
)

OUT = ROOT / "out"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)

    db_path = ROOT / "data" / "demo.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        subject = seed.seed(session)

        rules = [
            SectionRule(qtype="single_choice", count=6, score=5, difficulty=(1, 3)),
            SectionRule(qtype="multi_choice", count=2, score=6, difficulty=(1, 4)),
            SectionRule(qtype="short_answer", count=2, score=12, difficulty=(1, 5)),
        ]
        result = compose(session, title="高一数学 12 月月考", subject_id=subject.id,
                         rules=rules, grade="高一", exam_type="月考", duration_min=120)
        paper = result.paper
        session.commit()

        if result.shortages:
            for s in result.shortages:
                print(f"  ! {s}")

        items = paper_payload(paper)
        print(f"[组卷] {paper.title}  共 {len(items)} 题  总分 {paper.total_score:g} 分")
        for it in items:
            print(f"   {it['no']:>2}. {it['type']:<13} {it['score']:>4g} 分  "
                  f"{it['stem'].splitlines()[0][:24]}")

        subtitle = f"满分 {paper.total_score:g} 分 · 考试时间 {paper.duration_min} 分钟"

        student = export_paper_docx(title=paper.title, subtitle=subtitle, items=items,
                                    out_path=OUT / "paper_student.docx", with_answers=False)
        teacher = export_paper_docx(title=paper.title, subtitle=subtitle, items=items,
                                    out_path=OUT / "paper_teacher.docx", with_answers=True)
        print(f"[导出] {student.name} / {teacher.name}")

        spec = build_spec(paper_id=str(paper.id), title=f"{paper.title} · 答题卡",
                          subtitle=subtitle, items=items)
        pdf = render_pdf(spec, OUT / "paper_sheet.pdf")
        spec.dump(OUT / "paper_sheet.json")
        print(f"[出卡] {pdf.name}  {len(spec.pages)} 页  "
              f"{sum(1 for r in spec.iter_regions('choice'))} 个选择题区  "
              f"{sum(1 for r in spec.iter_regions('text'))} 个主观题框")

    print("\n三件套均由同一份 Paper 派生，题号、分值、题序完全对应。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
