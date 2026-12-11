"""答题卡排版引擎。

输入试卷题目清单，输出完整版式：既有给渲染器用的打印指令（Label / Rule），
也有给识别器用的坐标（Bubble / Box）。两者在同一次计算中产生，天然对齐。

分页策略：纵向游标 + 溢出换页。选择题按 4 题一行铺排，主观题按答题行数换算框高。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from app.answersheet.spec import (
    KIND_CHOICE,
    KIND_STUDENT_NO,
    KIND_TEXT,
    AnswerSheetSpec,
    Box,
    Bubble,
    Fiducial,
    Label,
    Page,
    PageSize,
    Region,
    Rule,
)

CHOICE_TYPES = {"single_choice", "multi_choice", "judge"}

GROUP_TITLE = {
    "choice": "一、选择题（请用 2B 铅笔将对应选项涂满、涂黑）",
    "text": "二、非选择题（请在各题答题框内作答，超出边框无效）",
}


@dataclass
class LayoutOptions:
    page: PageSize = field(default_factory=PageSize)

    margin_left: float = 15.0
    margin_right: float = 15.0
    margin_top: float = 18.0
    margin_bottom: float = 18.0

    fiducial_size: float = 7.0
    fiducial_inset: float = 6.0  # 定位块占 6~13mm，正文自 15mm 起，互不干扰

    # 选择题
    choice_d: float = 6.0
    choice_blocks_per_row: int = 4
    choice_block_w: float = 42.0
    choice_gutter: float = 45.0
    choice_row_h: float = 9.0
    choice_bubble_pitch: float = 8.0

    # 考号填涂
    student_no_digits: int = 8
    student_no_d: float = 4.0
    student_no_pitch: float = 4.6
    student_no_col_w: float = 8.0

    # 主观题
    text_line_h: float = 8.0
    text_box_pad: float = 6.0
    text_gap: float = 7.0

    @property
    def content_w(self) -> float:
        return self.page.width_mm - self.margin_left - self.margin_right

    @property
    def content_top(self) -> float:
        return self.margin_top

    @property
    def content_bottom(self) -> float:
        return self.page.height_mm - self.margin_bottom


class _Builder:
    def __init__(self, opts: LayoutOptions):
        self.o = opts
        self.pages: list[Page] = [Page(index=0)]
        self.cur = self.pages[0]
        self.y = opts.content_top
        self._row_used = 0

    # ------------------------------------------------------------- 游标控制

    def new_page(self) -> Page:
        page = Page(index=len(self.pages))
        self.pages.append(page)
        self.cur = page
        self.y = self.o.content_top
        return page

    def remaining(self) -> float:
        return self.o.content_bottom - self.y

    def ensure(self, height: float) -> None:
        if self.remaining() < height:
            self.new_page()

    # ------------------------------------------------------------- 元素写入

    def label(self, text: str, x: float, y: float, size: float = 9.0,
              align: str = "left", tone: str = "text", bold: bool = False) -> None:
        self.cur.labels.append(Label(text=text, x_mm=x, y_mm=y, size_pt=size,
                                     align=align, tone=tone, bold=bold))

    def rule(self, x1: float, y1: float, x2: float, y2: float,
             width: float = 0.6, dashed: bool = False) -> None:
        self.cur.rules.append(Rule(x1_mm=x1, y1_mm=y1, x2_mm=x2, y2_mm=y2,
                                   width_pt=width, dashed=dashed))

    def region(self, region: Region) -> Region:
        region.page = self.cur.index
        self.cur.regions.append(region)
        return region


def _fiducials(o: LayoutOptions) -> list[Fiducial]:
    s = o.fiducial_size
    i = o.fiducial_inset
    w, h = o.page.width_mm, o.page.height_mm
    return [
        Fiducial("TL", i, i, s, s),
        Fiducial("TR", w - i - s, i, s, s),
        Fiducial("BL", i, h - i - s, s, s),
        Fiducial("BR", w - i - s, h - i - s, s, s),
    ]


# --------------------------------------------------------------------------
# 页头：标题 + 考生信息 + 考号填涂
# --------------------------------------------------------------------------


def _emit_header(b: _Builder, o: LayoutOptions, title: str, subtitle: str) -> None:
    cx = o.page.width_mm / 2

    b.label(title or "答题卡", cx, 28, size=15, align="center", bold=True)
    if subtitle:
        b.label(subtitle, cx, 37, size=8.5, align="center", tone="muted")
    b.label("打印请勿缩放 · 四角黑色定位块须完整", cx, 42.5, size=6.5,
            align="center", tone="muted")

    top = 46.0

    # 左侧：考号填涂区
    b.label("考号", o.margin_left, top - 3, size=8.5)
    grid_top = top + 1
    pitch = o.student_no_pitch
    for i in range(o.student_no_digits):
        col_x = o.margin_left + i * o.student_no_col_w
        digit_index = i  # 从左到右 0..n-1，与考号字符串下标一致
        bubbles = []
        for digit in range(10):
            cy = grid_top + digit * pitch + pitch / 2
            bubbles.append(Bubble(label=str(digit), cx_mm=col_x + o.student_no_col_w / 2,
                                  cy_mm=cy, d_mm=o.student_no_d))
        b.region(Region(id=f"SN{digit_index}", kind=KIND_STUDENT_NO, page=0,
                        bubbles=bubbles, digit_index=digit_index))

    grid_bottom = grid_top + 10 * pitch
    b.label("（请用 2B 铅笔将考号对应数字涂黑）", o.margin_left, grid_bottom + 5,
            size=7, tone="muted")

    # 右侧：姓名 / 班级 / 座位号
    right_x = o.margin_left + o.student_no_digits * o.student_no_col_w + 14
    for idx, name in enumerate(["姓名", "班级", "考场/座位"]):
        y = top + 6 + idx * 12
        b.label(name, right_x, y, size=8.5)
        b.rule(right_x + 18, y + 1.5, o.page.width_mm - o.margin_right, y + 1.5, width=0.7)

    b.y = grid_bottom + 12


# --------------------------------------------------------------------------
# 选择题
# --------------------------------------------------------------------------


def _opt_count(item: dict) -> int:
    """选项数：既接受整数，也接受 [{"key":..},{"key":..}] 这类选项列表。"""
    raw = item.get("options")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, (list, tuple)) and raw:
        return len(raw)
    return 4 if item["type"] != "judge" else 2


def _emit_choice(b: _Builder, o: LayoutOptions, item: dict) -> None:
    no = int(item["no"])
    opt_count = _opt_count(item)
    mode = "multi" if item["type"] == "multi_choice" else "single"

    # 每行可放几题：选项多的题型（如 6 选 2）自动减半
    per_row = o.choice_blocks_per_row if opt_count <= 4 else 2

    # 行内位置由"当前行已放题数"决定
    used = b._row_used
    if used == 0:
        b.ensure(o.choice_row_h)
    row_top = b.y

    block_w = o.content_w / per_row
    bx = o.margin_left + used * block_w
    cy = row_top + o.choice_row_h / 2

    b.label(f"{no}.", bx + 2, cy + 2.2, size=8)
    bubbles = []
    pitch = min(o.choice_bubble_pitch, (block_w - 14) / max(opt_count - 1, 1))
    for j in range(opt_count):
        bcx = bx + 8 + j * pitch
        bubbles.append(Bubble(label=chr(ord("A") + j), cx_mm=bcx, cy_mm=cy, d_mm=o.choice_d))

    b.region(Region(id=f"Q{no}", kind=KIND_CHOICE, page=0, no=no, mode=mode,
                    score=float(item.get("score") or 0), question_id=item.get("question_id"),
                    bubbles=bubbles))

    used += 1
    if used >= per_row:
        b._row_used = 0
        b.y = row_top + o.choice_row_h
    else:
        b._row_used = used
        b.y = row_top


def _flush_choice_row(b: _Builder, o: LayoutOptions) -> None:
    if b._row_used:
        b.y += o.choice_row_h
        b._row_used = 0


# --------------------------------------------------------------------------
# 主观题
# --------------------------------------------------------------------------


def _emit_text(b: _Builder, o: LayoutOptions, item: dict) -> None:
    lines = int(item.get("lines") or 6)
    h = lines * o.text_line_h + o.text_box_pad * 2

    usable = o.content_bottom - o.content_top
    h = min(h, usable)

    b.ensure(h + o.text_gap)
    top = b.y
    b.label(f"{int(item['no'])}. （{_fmt_score(item.get('score'))}分）",
            o.margin_left, top + 4, size=8.5)
    box_top = top + 6
    box = Box(x_mm=o.margin_left, y_mm=box_top, w_mm=o.content_w, h_mm=h)

    b.region(Region(id=f"Q{int(item['no'])}", kind=KIND_TEXT, page=0,
                    no=int(item["no"]), score=float(item.get("score") or 0),
                    question_id=item.get("question_id"), box=box))

    # 答题辅助横线
    for i in range(1, lines):
        y = box_top + o.text_box_pad + i * o.text_line_h
        b.rule(box.x_mm + 4, y, box.x2_mm - 4, y, width=0.4, dashed=True)

    b.y = box_top + h + o.text_gap


def _fmt_score(v) -> str:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return "0"
    return str(int(f)) if f.is_integer() else f"{f:g}"


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def _group_of(item: dict) -> str:
    return "choice" if item["type"] in CHOICE_TYPES else "text"


def build_spec(
    *,
    paper_id: str,
    title: str,
    items: list[dict],
    sheet_id: str | None = None,
    subtitle: str = "",
    options: LayoutOptions | None = None,
) -> AnswerSheetSpec:
    """按题目清单生成答题卡版式。items 需含 no / type / score，
    选择题可带 options（选项数），主观题可带 lines（答题行数）。"""
    o = options or LayoutOptions()
    b = _Builder(o)
    b._row_used = 0

    _emit_header(b, o, title, subtitle)

    current_group: str | None = None
    for item in items:
        group = _group_of(item)

        if group != current_group:
            _flush_choice_row(b, o)
            b.ensure(14)
            b.y += 4
            b.label(GROUP_TITLE[group], o.margin_left, b.y + 6, size=9.5, bold=True)
            b.y += 12
            current_group = group

        if group == "choice":
            _emit_choice(b, o, item)
        else:
            _flush_choice_row(b, o)
            _emit_text(b, o, item)

    _flush_choice_row(b, o)

    # 页脚。注意必须避开四角定位块（左下定位块占 x 9~16mm、y 281~288mm），
    # 否则文字与黑块连成一片，识别端会认不出定位块。
    total = len(b.pages)
    footer_y = o.content_bottom + 7
    for page in b.pages:
        page.labels.append(Label(text=f"第 {page.index + 1} 页 / 共 {total} 页",
                                  x_mm=o.page.width_mm / 2, y_mm=footer_y,
                                  size_pt=7.5, align="center", tone="muted"))

    sid = sheet_id or _make_sheet_id(paper_id, items)
    return AnswerSheetSpec(
        sheet_id=sid,
        paper_id=paper_id,
        paper_title=title,
        subtitle=subtitle,
        page=o.page,
        fiducials=_fiducials(o),
        pages=b.pages,
    )


def _make_sheet_id(paper_id: str, items: list[dict]) -> str:
    """版式指纹：题序、题号、分值、行数任一变化都会改变 sheet_id。"""
    payload = json.dumps(
        [[i.get("no"), i.get("type"), i.get("score"), i.get("options"), i.get("lines")] for i in items],
        sort_keys=True, ensure_ascii=False,
    )
    digest = hashlib.sha256(f"{paper_id}|{payload}".encode()).hexdigest()[:12]
    return f"S-{paper_id}-{digest}"
