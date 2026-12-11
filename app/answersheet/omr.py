"""OMR 识别：定位校正 + 填涂判读。

流程
----
1. 找出四角定位块，估计真实扫描分辨率（不依赖 EXIF/DPI 元数据）。
2. 用单应矩阵把图像拉回标准 A4 画布，消除倾斜、透视和 1~2mm 的平移。
3. 按坐标表逐点采样，输出每题选项与"是否需要人工复核"。

判读用的是"平均墨量"而不是二值面积占比：一个未填涂的圈里可能印着字母或数字，
二值面积会被印刷内容干扰，而墨量（1 - 灰度/255 的均值）对"整圆被涂满"这件事更敏感。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from app.answersheet.spec import (
    KIND_CHOICE,
    KIND_STUDENT_NO,
    KIND_TEXT,
    AnswerSheetSpec,
)


class OMRDetectError(RuntimeError):
    """定位块缺失或几何明显异常，属于"这张图不能收"。"""


@dataclass
class ReadOptions:
    filled: float = 0.50       # 墨量 >= 此值判定为已涂
    review: float = 0.25       # 墨量落在 [review, filled) 视为可疑
    inner_ratio: float = 0.62  # 采样半径 = 圆半径 * 此系数，避开印刷圆环
    single_margin: float = 0.12  # 单选时前两名墨量差小于此值 → 复核
    min_px_per_mm: float = 4.0


def decode(image: np.ndarray | str | Path, spec: AnswerSheetSpec,
           options: ReadOptions | None = None, page_index: int = 0) -> dict:
    """识别答题卡的某一页。

    一页一张图是扫描仪的常识，也是手机拍照的现实——不要把多页硬塞进一次调用，
    否则坐标会错位到别的页面上（这个错很难在测试里发现，但线上一定出事）。
    """
    opts = options or ReadOptions()
    if page_index >= len(spec.pages):
        raise ValueError(f"答题卡只有 {len(spec.pages)} 页，传入 page_index={page_index}")

    img = _load(image)
    warped, ppm, warn = _rectify(img, spec)
    warnings = list(warn)

    if ppm < opts.min_px_per_mm:
        warnings.append(f"分辨率过低（{ppm:.1f} px/mm），建议不低于 200dpi")

    answers: dict[str, dict] = {}
    text_boxes: dict[str, dict] = {}

    page = spec.pages[page_index]
    for region in page.regions:
        if region.kind in (KIND_CHOICE, KIND_STUDENT_NO):
            answers[region.id] = _read_bubbles(warped, region, ppm, opts)
        elif region.kind == KIND_TEXT and region.box is not None:
            text_boxes[region.id] = _crop_box(warped, region.box, ppm)

    student_no, sn_flags = _compose_student_no(answers, page.regions)

    return {
        "ok": True,
        "page": page_index,
        "px_per_mm": round(ppm, 3),
        "effective_dpi": round(ppm * 25.4, 1),
        "warnings": warnings,
        "student_no": student_no,
        "student_no_flags": sn_flags,
        "answers": answers,
        "text_boxes": text_boxes,
        "image_size": [int(warped.shape[1]), int(warped.shape[0])],
    }


def decode_document(images: list, spec: AnswerSheetSpec,
                    options: ReadOptions | None = None) -> dict:
    """按页序识别整份答卷并合并结果。images[i] 对应第 i 页。"""
    if len(images) != len(spec.pages):
        raise ValueError(f"页数不匹配：图片 {len(images)} 页，答题卡 {len(spec.pages)} 页")

    merged: dict = {
        "ok": True,
        "page_count": len(images),
        "warnings": [],
        "student_no": None,
        "student_no_flags": [],
        "answers": {},
        "text_boxes": {},
        "pages": [],
    }
    for i, img in enumerate(images):
        one = decode(img, spec, options, page_index=i)
        merged["pages"].append({k: v for k, v in one.items() if k != "text_boxes"})
        merged["warnings"].extend(f"第{i + 1}页：{w}" for w in one["warnings"])
        merged["answers"].update(one["answers"])
        merged["text_boxes"].update(one["text_boxes"])
        if one["student_no"] is not None:
            merged["student_no"] = one["student_no"]
        merged["student_no_flags"].extend(one["student_no_flags"])
    return merged


# --------------------------------------------------------------------------
# 图像校正
# --------------------------------------------------------------------------


def _load(image: np.ndarray | str | Path) -> np.ndarray:
    if isinstance(image, (str, Path)):
        img = cv2.imdecode(np.fromfile(str(image), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise OMRDetectError(f"无法读取图像：{image}")
        return img
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    return image


def _rectify(img: np.ndarray, spec: AnswerSheetSpec):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]

    pts = _find_fiducials(gray, w, h, spec)
    if pts is None:
        raise OMRDetectError("未找到四角定位块，请确认四角黑块完整、未裁边")

    tl, tr, br, bl = pts
    page_w = spec.page.width_mm
    page_h = spec.page.height_mm
    inset = spec.fiducials[0].x_mm
    size = spec.fiducials[0].w_mm

    # 用定位块中心距反推比例尺（不信任 EXIF）
    span_x_mm = page_w - 2 * inset - size
    span_y_mm = page_h - 2 * inset - size
    dx = float(np.hypot(tr[0] - tl[0], tr[1] - tl[1]))
    dy = float(np.hypot(bl[0] - tl[0], bl[1] - tl[1]))
    ppm = ((dx / span_x_mm) + (dy / span_y_mm)) / 2.0

    warnings: list[str] = []
    if abs(dx / span_x_mm - dy / span_y_mm) / ppm > 0.02:
        warnings.append("横向与纵向比例偏差较大，可能存在非等比缩放（打印请勿选『适应页面』）")

    out_w = int(round(page_w * ppm))
    out_h = int(round(page_h * ppm))

    half = size / 2
    dst = np.array(
        [[(inset + half) * ppm, (inset + half) * ppm],
         [(page_w - inset - half) * ppm, (inset + half) * ppm],
         [(page_w - inset - half) * ppm, (page_h - inset - half) * ppm],
         [(inset + half) * ppm, (page_h - inset - half) * ppm]],
        dtype=np.float32,
    )
    src = np.array([tl, tr, br, bl], dtype=np.float32)

    m = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(img, m, (out_w, out_h), flags=cv2.INTER_LINEAR,
                                 borderValue=(255, 255, 255))
    return warped, ppm, warnings


def _find_fiducials(gray: np.ndarray, w: int, h: int, spec: AnswerSheetSpec):
    """在四条边的定位带内，按象限各取一个最靠角的实心方块。

    限制在边带里搜索可以避开正文（题干文字、填涂点、答题框）造成的干扰；
    实心度阈值优先取严，找不到再放宽重试一次。
    """
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    img_area = float(w * h)
    lo, hi = img_area * 0.00025, img_area * 0.0020
    band_x, band_y = w * 0.17, h * 0.15

    corners = {
        "TL": (0.0, 0.0),
        "TR": (float(w), 0.0),
        "BL": (0.0, float(h)),
        "BR": (float(w), float(h)),
    }

    for solidity_min in (0.86, 0.74):
        found: dict[str, tuple[float, tuple[float, float]]] = {}
        for c in contours:
            area = cv2.contourArea(c)
            if area < lo or area > hi:
                continue
            x, y, bw, bh = cv2.boundingRect(c)
            if bw < 12 or bh < 12:
                continue
            if not (0.6 < bw / bh < 1.7):
                continue
            if area / float(bw * bh) < solidity_min:
                continue

            cx, cy = x + bw / 2, y + bh / 2
            if not (cx < band_x or cx > w - band_x or cy < band_y or cy > h - band_y):
                continue  # 落在正文区域，不可能是定位块

            key = ("T" if cy < h / 2 else "B") + ("L" if cx < w / 2 else "R")
            ref = corners[key]
            dist = math.hypot(cx - ref[0], cy - ref[1])
            prev = found.get(key)
            if prev is None or dist < prev[0]:
                found[key] = (dist, (cx, cy))

        if len(found) == 4:
            return (found["TL"][1], found["TR"][1], found["BR"][1], found["BL"][1])

    return None


# --------------------------------------------------------------------------
# 填涂判读
# --------------------------------------------------------------------------


def _ink(gray: np.ndarray, cx: float, cy: float, radius: float) -> float:
    """圆内平均墨量，0=全白，1=全黑。"""
    x0, y0 = int(max(cx - radius, 0)), int(max(cy - radius, 0))
    x1, y1 = int(min(cx + radius + 1, gray.shape[1])), int(min(cy + radius + 1, gray.shape[0]))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    patch = gray[y0:y1, x0:x1]
    yy, xx = np.ogrid[y0:y1, x0:x1]
    mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius ** 2
    if not mask.any():
        return 0.0
    return float((1.0 - patch[mask].astype(np.float32) / 255.0).mean())


def _read_bubbles(warped: np.ndarray, region, ppm: float, opts: ReadOptions) -> dict:
    gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
    samples: dict[str, float] = {}
    for b in region.bubbles:
        r = (b.d_mm / 2.0) * ppm * opts.inner_ratio
        samples[b.label] = _ink(gray, b.cx_mm * ppm, b.cy_mm * ppm, r)

    ranked = sorted(samples.items(), key=lambda kv: kv[1], reverse=True)
    top_label, top_ink = ranked[0]
    second_ink = ranked[1][1] if len(ranked) > 1 else 0.0

    filled = [k for k, v in samples.items() if v >= opts.filled]
    unsure = [k for k, v in samples.items() if opts.review <= v < opts.filled]

    reason = None
    review = False

    if not filled and not unsure:
        selected: list[str] = []
        reason = "未填涂"
    elif region.mode == "multi":
        selected = sorted(filled)
        if unsure:
            review = True
            reason = f"存在可疑选项：{'/'.join(sorted(unsure))}"
        elif not selected:
            selected = sorted(unsure)
            review = True
            reason = "墨量偏低，请确认"
    else:
        if len(filled) > 1:
            selected = sorted(filled)
            review = True
            reason = f"单选却检测到多涂：{'/'.join(selected)}"
        elif len(filled) == 1:
            selected = sorted(filled)
            if top_ink - second_ink < opts.single_margin:
                review = True
                reason = "与相邻选项墨量接近，疑似涂改"
        else:
            selected = sorted(unsure)
            review = True
            reason = "墨量偏低，请确认"

    return {
        "selected": selected,
        "samples": {k: round(v, 3) for k, v in samples.items()},
        "review": review,
        "reason": reason,
        "confidence": round(min(max(top_ink, 0.0), 1.0), 3),
        "score": float(region.score) if not review and selected else 0.0,
    }


def _compose_student_no(answers: dict[str, dict], regions):
    cols = [r for r in regions if r.kind == KIND_STUDENT_NO]
    if not cols:
        return None, []

    cols.sort(key=lambda r: r.digit_index if r.digit_index is not None else 0)
    digits: list[str] = []
    flags: list[str] = []
    for r in cols:
        res = answers.get(r.id, {})
        sel = res.get("selected") or []
        if len(sel) == 1 and not res.get("review"):
            digits.append(sel[0])
        else:
            digits.append("?")
            flags.append(f"考号第 {(r.digit_index or 0) + 1} 位无法确定")
    value = "".join(digits)
    return (None if "?" in value else value), flags


# --------------------------------------------------------------------------
# 主观题裁剪（交给 OCR / LLM 的输入）
# --------------------------------------------------------------------------


def _crop_box(warped: np.ndarray, box, ppm: float) -> dict:
    x0 = int(round(box.x_mm * ppm))
    y0 = int(round(box.y_mm * ppm))
    x1 = int(round(box.x2_mm * ppm))
    y1 = int(round(box.y2_mm * ppm))
    x0, y0 = max(x0, 0), max(y0, 0)
    x1 = min(x1, warped.shape[1])
    y1 = min(y1, warped.shape[0])
    crop = warped[y0:y1, x0:x1]
    return {
        "bbox_px": [x0, y0, x1, y1],
        "crop": crop,
        "ink_ratio": round(_ink_ratio(crop), 4),
    }


def _ink_ratio(crop: np.ndarray) -> float:
    if crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return float((gray < 160).mean())
