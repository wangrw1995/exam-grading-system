"""题库种子数据（高一数学），用于演示与测试。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import KnowledgePoint, Question, RubricPoint, Subject

SINGLE = [
    ("设集合 A={1,2,3}，B={2,3,4}，则 A∩B=", ["{2,3}", "{1,2}", "{3,4}", "{1,4}"], "A",
     "交集取公共元素，2 和 3 同时属于两集合。", 1, "集合"),
    ("函数 f(x)=x²-2x+3 的最小值是", ["1", "2", "3", "4"], "B",
     "配方得 f(x)=(x-1)²+2，故最小值为 2。", 2, "函数"),
    ("sin30° 的值是", ["1/2", "√2/2", "√3/2", "1"], "A",
     "特殊角三角函数值。", 1, "三角函数"),
    ("等差数列 {aₙ} 中 a₁=2，公差 d=3，则 a₁₀=", ["26", "29", "32", "35"], "B",
     "a₁₀=a₁+9d=2+27=29。", 2, "数列"),
    ("若 a>b>0，则下列不等式一定成立的是", ["a²<b²", "1/a<1/b", "a-b<0", "ac>bc"], "B",
     "正数取倒数后不等号方向改变。", 3, "不等式"),
    ("函数 y=2ˣ 的值域是", ["(0,+∞)", "[0,+∞)", "R", "(1,+∞)"], "A",
     "指数函数恒正且可取任意正数。", 2, "函数"),
    ("已知 tanα=3，则 sin2α=", ["3/5", "6/5", "3/10", "4/5"], "A",
     "sin2α=2t/(1+t²)=6/10=3/5。", 4, "三角函数"),
    ("数列 1，1/2，1/4，… 的公比是", ["1/2", "2", "-1/2", "1/4"], "A",
     "后项比前项恒为 1/2。", 1, "数列"),
    ("下列函数中是奇函数的是", ["y=x²", "y=x³", "y=cos x", "y=2ˣ"], "B",
     "f(-x)=-f(x) 即奇函数，x³ 满足。", 2, "函数"),
    ("不等式 x²-5x+6<0 的解集是", ["(2,3)", "[2,3]", "(-∞,2)∪(3,+∞)", "R"], "A",
     "因式分解 (x-2)(x-3)<0，得 2<x<3。", 3, "不等式"),
    ("已知函数 f(x)=x²+1，则 f(f(1))=", ["2", "3", "5", "10"], "C",
     "f(1)=2，f(2)=5。", 3, "函数"),
]

MULTI = [
    ("下列关于函数 f(x)=x² 的说法正确的是",
     ["在 (0,+∞) 上单调递增", "是偶函数", "值域为 [0,+∞)", "是奇函数"],
     ["A", "B", "C"], "x² 为偶函数，值域 [0,+∞)，在正半轴单调递增。", 3, "函数"),
    ("关于等差数列 {aₙ}，下列结论正确的是",
     ["aₙ 是关于 n 的一次函数", "前 n 项和 Sₙ 是关于 n 的二次函数", "若 m+n=p+q 则 aₘ+aₙ=aₚ+a_q", "公差可以为 0"],
     ["A", "C", "D"], "d=0 时为常数列，仍属等差；B 项需 d≠0 才是一定二次。", 4, "数列"),
    ("下列各式中值为正的是",
     ["sin150°", "cos120°", "log₂3", "2⁻¹"],
     ["A", "C", "D"], "sin150°=1/2，cos120°=-1/2 为负。", 3, "三角函数"),
]

SHORT = [
    ("已知函数 f(x)=x²-2x+3。\n（1）求 f(x) 的对称轴；\n（2）求 f(x) 在区间 [0,3] 上的最大值与最小值。",
     {"reference": "（1）对称轴 x=1；（2）最小值 2，最大值 6。"},
     [("配方得 f(x)=(x-1)²+2，写出对称轴 x=1", 4),
      ("说明顶点处取最小值 f(1)=2", 4),
      ("比较端点 f(0)=3、f(3)=6，得出最大值 6", 4)],
     4, "函数"),
    ("已知等差数列 {aₙ} 满足 a₁=1，a₃=5。\n（1）求公差 d 与通项公式；\n（2）求前 10 项和 S₁₀。",
     {"reference": "（1）d=2，aₙ=2n-1；（2）S₁₀=100。"},
     [("由 a₃=a₁+2d 解得 d=2", 4),
      ("写出通项 aₙ=2n-1", 3),
      ("用求和公式得 S₁₀=100", 5)],
     5, "数列"),
    ("已知 sinα=3/5，α∈(π/2,π)，求 cosα 与 tanα。",
     {"reference": "cosα=-4/5，tanα=-3/4。"},
     [("由平方关系得 cos²α=16/25", 4),
      ("根据象限判断 cosα<0，得 cosα=-4/5", 4),
      ("由 tanα=sinα/cosα 得 -3/4", 4)],
     3, "三角函数"),
]


def seed(session: Session) -> Subject:
    subject = Subject(name="数学", code="MATH")
    session.add(subject)
    session.flush()

    kps: dict[str, KnowledgePoint] = {}
    for name in ("集合", "函数", "三角函数", "数列", "不等式"):
        kp = KnowledgePoint(subject_id=subject.id, name=name)
        session.add(kp)
        kps[name] = kp
    session.flush()

    for stem, opts, ans, analysis, difficulty, kp in SINGLE:
        session.add(_question(subject, stem, "single_choice", opts, [ans], analysis, difficulty, kps[kp]))

    for stem, opts, ans, analysis, difficulty, kp in MULTI:
        session.add(_question(subject, stem, "multi_choice", opts, ans, analysis, difficulty, kps[kp]))

    for stem, ref, rubric, difficulty, kp in SHORT:
        q = _question(subject, stem, "short_answer", None, ref, None, difficulty, kps[kp])
        q.rubric = [RubricPoint(seq=i, text=t, score=s) for i, (t, s) in enumerate(rubric)]
        session.add(q)

    session.flush()
    return subject


def _question(subject, stem, qtype, options, answer, analysis, difficulty, kp) -> Question:
    if options:
        options = [{"key": chr(ord("A") + i), "text": t} for i, t in enumerate(options)]
    return Question(
        subject_id=subject.id,
        qtype=qtype,
        stem=stem,
        options=options,
        answer=answer,
        analysis=analysis,
        difficulty=difficulty,
        default_score=5.0,
        knowledge_points=[kp],
    )
