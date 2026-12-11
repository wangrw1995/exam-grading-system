"""答题卡 PDF 渲染。

渲染器只吃 AnswerSheetSpec，不碰业务逻辑。因为坐标与绘制来自同一份数据，
所以"印出来的样子"和"识别时以为的样子"必然一致——这是整个方案成立的前提。

注意：调用方必须确保打印时未缩放（PDF 页面尺寸 = A4 实物尺寸）。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas as rl_canvas

from app.answersheet.spec import (
    KIND_CHOICE,
    KIND_STUDENT_NO,
    KIND_TEXT,
    AnswerSheetSpec,
)

FONT_NAME = "STSong-Light"
MM = 72.0 / 25.4  # 1mm = 2.8346pt


def _ensure_font() -> str:
    try:
        pdfmetrics.getFont(FONT_NAME)
    except Exception:  # noqa: BLE001 - reportlab 用异常表示未注册
        pdfmetrics.registerFont(UnicodeCIDFont(FONT_NAME))
    return FONT_NAME


def _tx(x_mm: float) -> float:
    return x_mm * MM


def _ty(y_mm: float, page_h_mm: float) -> float:
    return (page_h_mm - y_mm) * MM


def spec_checksum(spec: AnswerSheetSpec) -> str:
    payload = json.dumps(spec.to_dict(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def render_pdf(spec: AnswerSheetSpec, out_path: str | Path) -> Path:
    font = _ensure_font()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    page_w = spec.page.width_mm
    page_h = spec.page.height_mm

    c = rl_canvas.Canvas(str(out_path), pagesize=(page_w * MM, page_h * MM))
    c.setTitle(spec.paper_title or "答题卡")

    for page in spec.pages:
        # ---- 定位标记（最先画，保证不被其他元素覆盖）
        c.setFillColorRGB(0, 0, 0)
        c.setStrokeColorRGB(0, 0, 0)
        for f in spec.fiducials:
            c.rect(_tx(f.x_mm), _ty(f.y_mm + f.h_mm, page_h),
                   f.w_mm * MM, f.h_mm * MM, stroke=0, fill=1)

        # ---- 判读区域
        for region in page.regions:
            if region.kind in (KIND_CHOICE, KIND_STUDENT_NO):
                _draw_bubbles(c, region, page_h)
            elif region.kind == KIND_TEXT:
                _draw_text_box(c, region, page_h)

        # ---- 装饰线与文字
        c.setStrokeColorRGB(0, 0, 0)
        for rule in page.rules:
            c.setLineWidth(rule.width_pt)
            if rule.dashed:
                c.setDash(2, 2)
            else:
                c.setDash()
            c.setStrokeGray(0.75 if rule.dashed else 0.0)
            c.line(_tx(rule.x1_mm), _ty(rule.y1_mm, page_h),
                   _tx(rule.x2_mm), _ty(rule.y2_mm, page_h))
        c.setDash()

        for lb in page.labels:
            c.setFillGray(0.0 if lb.tone == "text" else 0.45)
            c.setFont(font, lb.size_pt)
            y = _ty(lb.y_mm, page_h)
            if lb.align == "center":
                c.drawCentredString(_tx(lb.x_mm), y, lb.text)
            elif lb.align == "right":
                c.drawRightString(_tx(lb.x_mm), y, lb.text)
            else:
                c.drawString(_tx(lb.x_mm), y, lb.text)

        c.showPage()

    c.save()
    return out_path


def _draw_bubbles(c: rl_canvas.Canvas, region, page_h: float) -> None:
    c.setStrokeGray(0.0)
    c.setFillGray(0.0)
    c.setLineWidth(0.7)
    is_choice = region.kind == KIND_CHOICE
    for b in region.bubbles:
        r = b.d_mm / 2 * MM
        c.circle(_tx(b.cx_mm), _ty(b.cy_mm, page_h), r, stroke=1, fill=0)
        # 选项字母/考号数字印在圈内：真实答题卡就是这种版式，且能被识别端的墨量阈值排除
        c.setFont(FONT_NAME, 6.2 if is_choice else 5.0)
        c.setFillGray(0.25)
        c.drawCentredString(_tx(b.cx_mm), _ty(b.cy_mm, page_h) - (2.2 if is_choice else 1.8), b.label)
        c.setFillGray(0.0)


def _draw_text_box(c: rl_canvas.Canvas, region, page_h: float) -> None:
    if region.box is None:
        return
    box = region.box
    c.setStrokeGray(0.55)
    c.setLineWidth(0.7)
    c.rect(_tx(box.x_mm), _ty(box.y2_mm, page_h), box.w_mm * MM, box.h_mm * MM,
           stroke=1, fill=0)
    c.setStrokeGray(0.0)
