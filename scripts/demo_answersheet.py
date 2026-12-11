"""端到端演示：出卷 → 出答题卡 → 模拟学生填涂与扫描 → 识别比对。

运行：
    python3 scripts/demo_answersheet.py
产物：
    out/answersheet.pdf    答题卡（可直接打印）
    out/answersheet.json   坐标表（识别端唯一依据）
    out/scan_sim.png       模拟的扫描件（带倾斜与偏移）
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
import pypdfium2 as pdfium

from app.answersheet import (
    AnswerSheetSpec,
    build_spec,
    decode_document,
    render_pdf,
    spec_checksum,
)

OUT = ROOT / "out"
SCAN_DPI = 200


# --------------------------------------------------------------------------
# 1. 造一份卷子
# --------------------------------------------------------------------------


def sample_paper() -> list[dict]:
    items: list[dict] = []
    for no in range(1, 11):
        items.append({"question_id": f"q{no}", "no": no, "type": "single_choice",
                      "score": 5, "options": 4})
    items.append({"question_id": "q11", "no": 11, "type": "multi_choice", "score": 6, "options": 4})
    items.append({"question_id": "q12", "no": 12, "type": "multi_choice", "score": 6, "options": 4})
    items.append({"question_id": "q13", "no": 13, "type": "short_answer", "score": 12, "lines": 6})
    items.append({"question_id": "q14", "no": 14, "type": "short_answer", "score": 14, "lines": 8})
    return items


# --------------------------------------------------------------------------
# 2. 模拟学生作答
# --------------------------------------------------------------------------


def simulate_scan(pdf_path: Path, spec: AnswerSheetSpec, page_index: int,
                  student_no: str, choices: dict[str, list[str]]) -> np.ndarray:
    img = _pdf_to_bgr(pdf_path, SCAN_DPI, page_index)
    ppm = SCAN_DPI / 25.4

    for region in spec.pages[page_index].regions:
        for label in _wanted_labels(region, student_no, choices):
            bubble = next((b for b in region.bubbles if b.label == label), None)
            if bubble is None:
                continue
            _paint(img, bubble.cx_mm * ppm, bubble.cy_mm * ppm,
                   bubble.d_mm / 2 * ppm * 0.92)

    return _add_scan_noise(img)


def _wanted_labels(region, student_no: str, choices: dict[str, list[str]]) -> list[str]:
    if region.kind == "student_no":
        idx = region.digit_index or 0
        if idx < len(student_no):
            return [student_no[idx]]
        return []
    if region.kind == "choice":
        return choices.get(region.id, [])
    return []


def _paint(img: np.ndarray, cx: float, cy: float, r: float) -> None:
    jitter = 0.6
    cx += float(np.random.uniform(-jitter, jitter))
    cy += float(np.random.uniform(-jitter, jitter))
    cv2.ellipse(img, (int(cx), int(cy)), (int(r), int(r)), 0, 0, 360, (55, 55, 55), -1)


def _add_scan_noise(img: np.ndarray) -> np.ndarray:
    """模拟走纸歪斜 + 轻微平移，验证定位块能否自动纠回来。"""
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), 1.4, 1.0)
    m[0, 2] += 18
    m[1, 2] += 11
    out = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    noise = np.random.normal(0, 3.0, out.shape).astype(np.float32)
    out = np.clip(out.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    return out


def _pdf_to_bgr(pdf_path: Path, dpi: int, page_index: int = 0) -> np.ndarray:
    pdf = pdfium.PdfDocument(str(pdf_path))
    page = pdf[page_index]
    bitmap = page.render(scale=dpi / 72.0)
    pil = bitmap.to_pil().convert("RGB")
    arr = np.array(pil)
    pdf.close()
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


# --------------------------------------------------------------------------
# 3. 比对
# --------------------------------------------------------------------------


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    np.random.seed(7)

    items = sample_paper()
    total_score = sum(float(i["score"]) for i in items)
    spec = build_spec(paper_id="P-MATH-0001", title="高一数学 12 月月考 · 答题卡",
                      subtitle=f"满分 {total_score:g} 分 · 考试时间 120 分钟", items=items)

    pdf_path = render_pdf(spec, OUT / "answersheet.pdf")
    json_path = spec.dump(OUT / "answersheet.json")
    print(f"[出卡] {pdf_path.name}  {len(spec.pages)} 页  校验和 {spec_checksum(spec)[:12]}")

    truth_no = "20230415"
    truth_choices = {
        "Q1": ["A"], "Q2": ["C"], "Q3": [], "Q4": ["D"], "Q5": ["B"],
        "Q6": ["A"], "Q7": ["A", "C"],  # 故意多涂，应被标为复核
        "Q8": ["C"], "Q9": ["B"], "Q10": ["D"],
        "Q11": ["B", "D"], "Q12": ["A"],
    }

    scans = []
    for i in range(len(spec.pages)):
        page_scan = simulate_scan(pdf_path, spec, i, truth_no, truth_choices)
        scan_path = OUT / f"scan_p{i + 1}.png"
        cv2.imwrite(str(scan_path), page_scan)
        scans.append(page_scan)
        print(f"[扫描] {scan_path.name}  {page_scan.shape[1]}x{page_scan.shape[0]}")

    # 关键：识别只依赖磁盘上的 JSON，不依赖内存里的 spec
    reloaded = AnswerSheetSpec.load(json_path)
    result = decode_document(scans, reloaded)

    print(f"[校正] 等效 {result['pages'][0]['effective_dpi']} dpi，"
          f"画布 {result['pages'][0]['image_size']}，共 {result['page_count']} 页")
    if result["warnings"]:
        for w in result["warnings"]:
            print(f"  ! {w}")

    print(f"[考号] 识别={result['student_no']} 期望={truth_no} "
          f"{'✓' if result['student_no'] == truth_no else '✗'}")
    if result["student_no_flags"]:
        print(f"  ! {result['student_no_flags']}")

    hits = 0
    total = 0
    for qid, want in truth_choices.items():
        got = result["answers"][qid]
        total += 1
        ok = got["selected"] == want and not got["review"]
        hits += ok
        flag = "复核" if got["review"] else "    "
        mark = "✓" if ok else "✗"
        reason = f"  ← {got['reason']}" if got["reason"] else ""
        print(f"  {mark} {qid:<4} 识别={','.join(got['selected']) or '-':<6} "
              f"期望={','.join(want) or '-':<6} {flag} 墨量={got['confidence']:.2f}{reason}")

    print(f"\n[结果] 客观题 {hits}/{total} 完全一致；"
          f"另有 {sum(1 for v in result['answers'].values() if v['review'])} 个单元需人工复核")

    for rid, box in result["text_boxes"].items():
        print(f"  [{rid}] 主观题裁剪 {box['bbox_px']} 着墨率 {box['ink_ratio']:.2%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
