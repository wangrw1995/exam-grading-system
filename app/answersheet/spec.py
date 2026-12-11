"""答题卡版式与坐标契约。

这是整个系统最不能出错的一份数据结构：出卡与识别必须共用同一套坐标。

坐标约定
--------
* 单位：毫米（mm）
* 原点：页面左上角
* 方向：x 向右、y 向下（与图像坐标系一致，识别端不需要翻转）
* 圆点：记录圆心 (cx_mm, cy_mm) 与直径
* 矩形：记录左上角 (x_mm, y_mm) 与宽高

之所以用左上原点，是因为识别端拿到的永远是图像，用左下原点会引入一次
容易写错的翻转；渲染端在出 PDF 时做这一次转换即可。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SHEET_SPEC_VERSION = "1.0"

KIND_CHOICE = "choice"
KIND_STUDENT_NO = "student_no"
KIND_TEXT = "text"


def _r(value: float) -> float:
    return round(float(value), 3)


@dataclass(frozen=True)
class PageSize:
    width_mm: float = 210.0
    height_mm: float = 297.0


@dataclass(frozen=True)
class Fiducial:
    """定位标记。四角实心黑块，用于扫描后的透视校正与坐标归一。"""

    id: str
    x_mm: float
    y_mm: float
    w_mm: float
    h_mm: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x_mm + self.w_mm / 2.0, self.y_mm + self.h_mm / 2.0)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x_mm": _r(self.x_mm), "y_mm": _r(self.y_mm),
                "w_mm": _r(self.w_mm), "h_mm": _r(self.h_mm)}


@dataclass(frozen=True)
class Bubble:
    label: str
    cx_mm: float
    cy_mm: float
    d_mm: float

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "cx_mm": _r(self.cx_mm),
                "cy_mm": _r(self.cy_mm), "d_mm": _r(self.d_mm)}


@dataclass(frozen=True)
class Box:
    x_mm: float
    y_mm: float
    w_mm: float
    h_mm: float

    @property
    def x2_mm(self) -> float:
        return self.x_mm + self.w_mm

    @property
    def y2_mm(self) -> float:
        return self.y_mm + self.h_mm

    def to_dict(self) -> dict[str, Any]:
        return {"x_mm": _r(self.x_mm), "y_mm": _r(self.y_mm),
                "w_mm": _r(self.w_mm), "h_mm": _r(self.h_mm)}


@dataclass(frozen=True)
class Label:
    """纯打印内容（标题、栏目名、页脚），不参与判读。"""

    text: str
    x_mm: float
    y_mm: float
    size_pt: float = 9.0
    align: str = "left"          # left | center | right
    tone: str = "text"           # text | muted
    bold: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = {"text": self.text, "x_mm": _r(self.x_mm), "y_mm": _r(self.y_mm),
                "size_pt": self.size_pt, "align": self.align, "tone": self.tone}
        if self.bold:
            data["bold"] = True
        return data


@dataclass(frozen=True)
class Rule:
    """装饰性直线（下划线、分隔线、答题辅助线），不参与判读。"""

    x1_mm: float
    y1_mm: float
    x2_mm: float
    y2_mm: float
    width_pt: float = 0.6
    dashed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"x1_mm": _r(self.x1_mm), "y1_mm": _r(self.y1_mm),
                "x2_mm": _r(self.x2_mm), "y2_mm": _r(self.y2_mm),
                "width_pt": self.width_pt, "dashed": self.dashed}


@dataclass
class Region:
    """答题卡上的一个判读单元。"""

    id: str
    kind: str                    # choice | student_no | text
    page: int
    score: float = 0.0
    question_id: str | None = None
    no: int | None = None        # 卷面题号
    mode: str = "single"         # single | multi（仅 choice）
    bubbles: list[Bubble] = field(default_factory=list)
    box: Box | None = None
    digit_index: int | None = None  # 仅 student_no

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "score": _r(self.score),
            "mode": self.mode,
        }
        if self.question_id is not None:
            data["question_id"] = self.question_id
        if self.no is not None:
            data["no"] = self.no
        if self.digit_index is not None:
            data["digit_index"] = self.digit_index
        if self.bubbles:
            data["bubbles"] = [b.to_dict() for b in self.bubbles]
        if self.box is not None:
            data["box"] = self.box.to_dict()
        return data


@dataclass
class Page:
    index: int
    regions: list[Region] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)


@dataclass
class AnswerSheetSpec:
    sheet_id: str
    paper_id: str
    paper_title: str
    page: PageSize
    fiducials: list[Fiducial]
    pages: list[Page]
    subtitle: str = ""
    version: str = SHEET_SPEC_VERSION

    # ---------------------------------------------------------------- 序列化

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "sheet_id": self.sheet_id,
            "paper_id": self.paper_id,
            "paper_title": self.paper_title,
            "subtitle": self.subtitle,
            "page": {"width_mm": _r(self.page.width_mm), "height_mm": _r(self.page.height_mm)},
            "fiducials": [f.to_dict() for f in self.fiducials],
            "pages": [
                {
                    "index": p.index,
                    "labels": [lb.to_dict() for lb in p.labels],
                    "rules": [rl.to_dict() for rl in p.rules],
                    "regions": [r.to_dict() for r in p.regions],
                }
                for p in self.pages
            ],
        }

    def dump(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AnswerSheetSpec:
        page = PageSize(data["page"]["width_mm"], data["page"]["height_mm"])
        fiducials = [Fiducial(**f) for f in data["fiducials"]]
        pages: list[Page] = []
        for p in data["pages"]:
            regions = []
            for r in p["regions"]:
                regions.append(
                    Region(
                        id=r["id"],
                        kind=r["kind"],
                        page=r.get("page", p["index"]),
                        score=r.get("score", 0.0),
                        question_id=r.get("question_id"),
                        no=r.get("no"),
                        mode=r.get("mode", "single"),
                        bubbles=[Bubble(**b) for b in r.get("bubbles", [])],
                        box=Box(**r["box"]) if r.get("box") else None,
                        digit_index=r.get("digit_index"),
                    )
                )
            pages.append(
                Page(
                    index=p["index"],
                    regions=regions,
                    labels=[Label(**lb) for lb in p.get("labels", [])],
                    rules=[Rule(**rl) for rl in p.get("rules", [])],
                )
            )
        return cls(
            sheet_id=data["sheet_id"],
            paper_id=data["paper_id"],
            paper_title=data["paper_title"],
            page=page,
            fiducials=fiducials,
            pages=pages,
            subtitle=data.get("subtitle", ""),
            version=data.get("version", SHEET_SPEC_VERSION),
        )

    @classmethod
    def load(cls, path: str | Path) -> AnswerSheetSpec:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    # ------------------------------------------------------------------ 查询

    def region(self, region_id: str) -> Region | None:
        for p in self.pages:
            for r in p.regions:
                if r.id == region_id:
                    return r
        return None

    def iter_regions(self, kind: str | None = None):
        for p in self.pages:
            for r in p.regions:
                if kind is None or r.kind == kind:
                    yield r

    @property
    def total_score(self) -> float:
        return round(sum(r.score for r in self.iter_regions(KIND_CHOICE)), 2)
