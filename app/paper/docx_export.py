"""试卷导出为 Word。

老师最终一定要拿到能自己改的 .docx，而不是"只能在我们系统里看"的页面。
所以这里用 python-docx 直接排版，输出标准 Word：字体、A4、页边距、答题横线
都是原生对象，老师用 WPS/Office 打开就能继续编辑。

学生版与教师版共用同一套排版代码，只差 with_answers 一个开关，避免两边内容对不上。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH as ALIGN
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

BODY_FONT = "宋体"
TITLE_FONT = "黑体"

CHOICE_TYPES = {"single_choice", "multi_choice", "judge"}

TYPE_LABEL = {
    "single_choice": "单选题",
    "multi_choice": "多选题",
    "judge": "判断题",
    "fill_blank": "填空题",
    "short_answer": "解答题",
    "essay": "作文题",
}

ANSWER_LABEL = {
    "single_choice": "【答案】",
    "multi_choice": "【答案】",
    "judge": "【答案】",
    "fill_blank": "【答案】",
}


# --------------------------------------------------------------------------
# 底层排版工具
# --------------------------------------------------------------------------


def _set_run_font(run, size: float = 10.5, bold: bool = False,
                  name: str = BODY_FONT, gray: bool = False) -> None:
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    run._element.get_or_add_rPr()
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if gray:
        # 用 themeColor 之外的固定灰，避免不同 Word 版本解析差异
        run.font.color.rgb = _rgb(0x55, 0x55, 0x55)


def _rgb(r: int, g: int, b: int):
    from docx.shared import RGBColor

    return RGBColor(r, g, b)


def _para(doc, *, align=None, space_before: float = 0, space_after: float = 6,
          line_spacing: float = 1.5, first_indent: float = 0):
    p = doc.add_paragraph()
    fmt = p.paragraph_format
    if align is not None:
        p.alignment = align
    fmt.space_before = Pt(space_before)
    fmt.space_after = Pt(space_after)
    fmt.line_spacing = line_spacing
    if first_indent:
        fmt.first_line_indent = Pt(first_indent)
    return p


def _bottom_border(paragraph) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "999999")
    borders.append(bottom)
    p_pr.append(borders)


def _page_setup(doc) -> None:
    style = doc.styles["Normal"]
    style.font.name = BODY_FONT
    style.font.size = Pt(10.5)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)

    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)


# --------------------------------------------------------------------------
# 内容块
# --------------------------------------------------------------------------


def _add_header(doc, title: str, subtitle: str, with_answers: bool) -> None:
    p = _para(doc, align=ALIGN.CENTER, space_after=4, line_spacing=1.2)
    _set_run_font(p.add_run(title), size=17, bold=True, name=TITLE_FONT)

    if subtitle:
        p = _para(doc, align=ALIGN.CENTER, space_after=4, line_spacing=1.2)
        _set_run_font(p.add_run(subtitle), size=10, gray=True)

    if with_answers:
        p = _para(doc, align=ALIGN.CENTER, space_after=8, line_spacing=1.2)
        _set_run_font(p.add_run("教师版 · 含答案与评分要点"), size=9, bold=True, gray=True)
    else:
        p = _para(doc, space_after=10, line_spacing=1.2)
        _set_run_font(p.add_run("姓名：____________　　班级：____________　　学号：____________"),
                      size=10.5)
        _bottom_border(p)


def _section_heading(doc, index: int, title: str, count: int, per_score: float | None,
                     total: float) -> None:
    if per_score is not None and per_score == total / max(count, 1):
        desc = f"（本大题共 {count} 小题，每小题 {_fmt(per_score)} 分，共 {_fmt(total)} 分）"
    else:
        desc = f"（本大题共 {count} 小题，共 {_fmt(total)} 分）"
    p = _para(doc, space_before=10, space_after=4)
    _set_run_font(p.add_run(f"{_cn_num(index)}、{title}{desc}"), size=11, bold=True,
                  name=TITLE_FONT)


def _stem(doc, item: dict) -> None:
    p = _para(doc, space_after=2, line_spacing=1.45)
    _set_run_font(p.add_run(f"{item['no']}．"), size=10.5, bold=True)
    _set_run_font(p.add_run(f"（{_fmt(item.get('score', 0))}分）"), size=9, gray=True)
    _set_run_font(p.add_run(item.get("stem", "")), size=10.5)


def _options(doc, options: list[dict]) -> None:
    texts = [f"{o.get('key', '')}．{o.get('text', '')}" for o in options]

    # 先试 4 个一行，再退到 2 个一行，最后一行一个：尽量紧凑但绝不折行错乱
    per_line = 1
    for candidate in (4, 2):
        if candidate > len(texts):
            continue
        rows = [texts[i:i + candidate] for i in range(0, len(texts), candidate)]
        if all(len("　　".join(row)) <= 34 for row in rows):
            per_line = candidate
            break

    rows = [texts[i:i + per_line] for i in range(0, len(texts), per_line)]
    for row in rows:
        p = _para(doc, space_after=2 if per_line > 1 else 2, line_spacing=1.45)
        p.paragraph_format.left_indent = Pt(18)
        for i, t in enumerate(row):
            if i:
                _set_run_font(p.add_run("　　"), size=10.5)
            _set_run_font(p.add_run(t), size=10.5)


def _answer_space(doc, lines: int) -> None:
    """手写答题区。

    用单列表格而不是"段落底边框"或连续下划线：
    1) OOXML 会把边框完全相同的相邻段落合并成一个块，只画最外侧一条线，
       结果写了 6 行也只显示一条横线；
    2) 靠重复全角下划线撑满宽度，字号一换就会折行，露出半截短线。
    表格的单元格边框不会被合并，行高也可控。
    """
    count = max(lines, 1)
    table = doc.add_table(rows=count, cols=1)
    table.autofit = False
    table.columns[0].width = Cm(16.2)

    for row in table.rows:
        row.height = Cm(0.95)
        row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        cell = row.cells[0]
        cell.width = Cm(16.2)

        tc_pr = cell._tc.get_or_add_tcPr()
        borders = OxmlElement("w:tcBorders")
        for edge in ("top", "left", "right"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "nil")
            borders.append(el)
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "4")
        bottom.set(qn("w:color"), "999999")
        borders.append(bottom)
        tc_pr.append(borders)

        para = cell.paragraphs[0]
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(0)
        para.paragraph_format.line_spacing = 1.0


def _answer_block(doc, item: dict) -> None:
    answer = item.get("answer")
    label = ANSWER_LABEL.get(item["type"], "【参考答案】")

    if item["type"] in CHOICE_TYPES:
        text = _format_answer(item["type"], answer)
    elif item["type"] == "fill_blank" and isinstance(answer, list):
        text = "；".join(str(a) for a in answer)
    elif isinstance(answer, dict):
        text = str(answer.get("reference") or answer.get("text") or "")
    else:
        text = str(answer or "")

    if text:
        p = _para(doc, space_after=2, line_spacing=1.4)
        _set_run_font(p.add_run(label), size=9.5, bold=True, name=TITLE_FONT)
        _set_run_font(p.add_run(text), size=9.5)

    analysis = item.get("analysis")
    if analysis:
        p = _para(doc, space_after=2, line_spacing=1.4)
        _set_run_font(p.add_run("【解析】"), size=9, bold=True, name=TITLE_FONT, gray=True)
        _set_run_font(p.add_run(analysis), size=9, gray=True)

    rubric = item.get("rubric") or []
    if rubric:
        p = _para(doc, space_after=2, line_spacing=1.4)
        _set_run_font(p.add_run("【评分要点】"), size=9, bold=True, name=TITLE_FONT, gray=True)
        for i, rp in enumerate(rubric, 1):
            if i > 1:
                _set_run_font(p.add_run("　"), size=9, gray=True)
            _set_run_font(p.add_run(f"{i}) {rp['text']}（{_fmt(rp.get('score', 0))}分）"),
                          size=9, gray=True)


def _format_answer(qtype: str, answer: Any) -> str:
    if isinstance(answer, list):
        if qtype == "judge":
            return "、".join("正确" if a in ("T", "对", True, "true") else "错误" for a in answer)
        return "、".join(str(a) for a in answer)
    return str(answer or "")


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------


def export_paper_docx(
    *,
    title: str,
    items: list[dict[str, Any]],
    out_path: str | Path,
    subtitle: str = "",
    with_answers: bool = False,
) -> Path:
    """把题目清单排成一份 Word 试卷。

    items 需要：no, type, score, stem；选择题带 options；
    主观题带 lines（答题行数）；教师版需要 answer / analysis / rubric。
    """
    doc = Document()
    _page_setup(doc)
    _add_header(doc, title, subtitle, with_answers)

    section_index = 0
    current_group: str | None = None
    group: list[dict] = []

    def flush():
        nonlocal section_index
        if not group:
            return
        section_index += 1
        total = sum(float(g.get("score", 0)) for g in group)
        per = float(group[0].get("score", 0)) if len({float(g.get("score", 0)) for g in group}) == 1 else None
        name = "选择题" if current_group == "choice" else "非选择题"
        _section_heading(doc, section_index, name, len(group), per, total)
        for it in group:
            _stem(doc, it)
            if current_group == "choice":
                _options(doc, it.get("options") or [])
                if with_answers:
                    _answer_block(doc, it)
            else:
                if with_answers:
                    _answer_block(doc, it)
                    _answer_space(doc, 2)
                else:
                    _answer_space(doc, int(it.get("lines") or 6))
        group.clear()

    for item in items:
        g = "choice" if item["type"] in CHOICE_TYPES else "text"
        if g != current_group:
            flush()
            current_group = g
        group.append(item)
    flush()

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def _fmt(value: Any) -> str:
    try:
        f = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    return str(int(f)) if f.is_integer() else f"{f:g}"


def _cn_num(n: int) -> str:
    digits = "零一二三四五六七八九"
    if n <= 10:
        return digits[n] if n < 10 else "十"
    if n < 20:
        return "十" + digits[n % 10]
    return digits[n // 10] + "十" + (digits[n % 10] if n % 10 else "")
