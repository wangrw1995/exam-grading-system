"""主观题 AI 预评。

定位：AI 只出"初稿"，不做终审。因此：
* 让模型逐条判定评分要点是否命中，分数由系统按题库分值求和，不让模型直接报总分；
* 结果一律 needs_review=True，必须经过人工确认才能定稿；
* 支持多次采样，逐点取多数；多次判定不一致的得分点按未命中处理并标注，交给人看。

默认使用 OpenAI 兼容的 /chat/completions 接口（多模态），
通过 EXAM_AI_BASE_URL / EXAM_AI_API_KEY / EXAM_AI_MODEL 配置，
可对接云端或学校自建的兼容服务。
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class GradeRequest:
    """一道主观题的预评输入。图片是答题卡裁剪出的学生作答区域。"""

    stem: str
    reference: str
    rubric: list[dict[str, Any]]  # [{"seq": 1, "text": "...", "score": 4}]
    image_bytes: bytes
    max_score: float


@dataclass
class GradeOutput:
    points: list[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    summary: str = ""
    conflict_seqs: list[int] = field(default_factory=list)
    error: str | None = None


class SubjectiveGrader(Protocol):
    def grade(self, request: GradeRequest) -> GradeOutput: ...


@dataclass(frozen=True)
class AIConfig:
    base_url: str
    api_key: str
    model: str
    timeout: float = 60.0
    runs: int = 1


def config_from_env() -> AIConfig | None:
    key = os.environ.get("EXAM_AI_API_KEY", "").strip()
    model = os.environ.get("EXAM_AI_MODEL", "").strip()
    if not key or not model:
        return None

    base = os.environ.get("EXAM_AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    try:
        timeout = float(os.environ.get("EXAM_AI_TIMEOUT", "60"))
    except ValueError:
        timeout = 60.0
    try:
        runs = max(1, int(os.environ.get("EXAM_AI_RUNS", "1")))
    except ValueError:
        runs = 1
    return AIConfig(base_url=base, api_key=key, model=model, timeout=timeout, runs=runs)


def make_grader_from_env() -> SubjectiveGrader | None:
    config = config_from_env()
    return OpenAICompatibleGrader(config) if config else None


SYSTEM_PROMPT = """你是一位严谨的中学阅卷老师，负责根据评分要点判定学生主观题作答。

要求：
1. 只依据给出的评分要点逐点判断学生是否真正答到，不做同情分，不臆造步骤。
2. 图片空白、字迹无法辨认、答非所问时，对应得分点一律 hit=false，并在 reason 说明。
3. seq 必须覆盖全部评分要点，不得新增、遗漏或改动编号。
4. 只输出 JSON，不要输出 Markdown 代码块或额外解释。

JSON 结构：
{"points":[{"seq":1,"hit":true,"reason":"..."}],"confidence":0.0,"summary":"..."}
其中 confidence 为 0~1 的整题判定把握。"""


class OpenAICompatibleGrader:
    def __init__(self, config: AIConfig):
        self.config = config

    def grade(self, request: GradeRequest) -> GradeOutput:
        if not request.image_bytes:
            return GradeOutput(error="缺少作答图片，无法进行 AI 预评")

        outputs: list[GradeOutput] = []
        for index in range(self.config.runs):
            try:
                outputs.append(self._call(request, temperature=0.0 if index == 0 else 0.2))
            except Exception as exc:  # noqa: BLE001 - 单题失败不能拖垮整份答卷
                return GradeOutput(error=f"AI 调用失败：{type(exc).__name__}: {exc}")

        if len(outputs) == 1:
            return outputs[0]
        return _merge_runs(request, outputs)

    def _call(self, request: GradeRequest, temperature: float) -> GradeOutput:
        payload = {
            "model": self.config.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _user_text(request)},
                        {
                            "type": "image_url",
                            "image_url": {"url": _data_url(request.image_bytes)},
                        },
                    ],
                },
            ],
        }
        http_request = urllib.request.Request(
            f"{self.config.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
        )
        try:
            with urllib.request.urlopen(http_request, timeout=self.config.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:300]
            raise RuntimeError(f"HTTP {exc.code}: {detail or exc.reason}") from exc

        content = body["choices"][0]["message"]["content"]
        return _normalize(request, _parse_json(content))


def run_grades(grader: SubjectiveGrader, requests: list[GradeRequest]) -> list[GradeOutput]:
    """批量执行。纯网络/计算，不碰数据库，可安全放进线程池。"""
    return [grader.grade(request) for request in requests]


# --------------------------------------------------------------------------
# 解析与合并
# --------------------------------------------------------------------------


def _data_url(image_bytes: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")


def _user_text(request: GradeRequest) -> str:
    lines = ["【题目】", request.stem, "", "【参考答案】", request.reference or "（无）", "", "【评分要点】"]
    for point in request.rubric:
        lines.append(f"{point['seq']}. {point['text']}（{point.get('score', 0):g} 分）")
    lines.append("")
    lines.append(f"本题满分 {request.max_score:g} 分。请对照图片中的学生作答，逐点判定。")
    return "\n".join(lines)


def _parse_json(content: Any) -> dict:
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    text = str(content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型返回内容不是合法 JSON")
    return json.loads(text[start : end + 1])


def _normalize(request: GradeRequest, parsed: dict) -> GradeOutput:
    given: dict[int, dict] = {}
    for raw in parsed.get("points") or []:
        try:
            given[int(raw.get("seq"))] = raw
        except (TypeError, ValueError, AttributeError):
            continue

    points = []
    for rubric_point in request.rubric:
        seq = int(rubric_point["seq"])
        raw = given.get(seq)
        points.append(
            {
                "seq": seq,
                "text": rubric_point.get("text", ""),
                "score": float(rubric_point.get("score") or 0),
                "hit": bool(raw.get("hit")) if raw else False,
                "reason": str(raw.get("reason") or "").strip()
                if raw
                else "模型未给出该得分点判定",
            }
        )

    try:
        confidence = min(max(float(parsed.get("confidence")), 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = 0.0

    return GradeOutput(
        points=points,
        confidence=confidence,
        summary=str(parsed.get("summary") or "").strip(),
    )


def _merge_runs(request: GradeRequest, outputs: list[GradeOutput]) -> GradeOutput:
    points = []
    conflicts: list[int] = []

    for rubric_point in request.rubric:
        seq = int(rubric_point["seq"])
        hits = [_hit_of(output, seq) for output in outputs]
        reasons = [_reason_of(output, seq) for output in outputs]
        positive = sum(1 for hit in hits if hit)

        if positive * 2 == len(hits):
            hit = False
            conflicts.append(seq)
            reason = "多次判定不一致，需人工确认：" + " / ".join(r for r in reasons if r)
        else:
            hit = positive * 2 > len(hits)
            reason = next((r for r, h in zip(reasons, hits) if h == hit), "")

        points.append(
            {
                "seq": seq,
                "text": rubric_point.get("text", ""),
                "score": float(rubric_point.get("score") or 0),
                "hit": hit,
                "reason": reason,
            }
        )

    confidence = sum(o.confidence for o in outputs) / len(outputs)
    summary = outputs[0].summary
    if conflicts:
        summary = (summary + " " if summary else "") + f"有 {len(conflicts)} 个得分点多次判定不一致。"

    return GradeOutput(
        points=points,
        confidence=round(confidence, 3),
        summary=summary,
        conflict_seqs=conflicts,
    )


def _hit_of(output: GradeOutput, seq: int) -> bool:
    return next((p["hit"] for p in output.points if p["seq"] == seq), False)


def _reason_of(output: GradeOutput, seq: int) -> str:
    return next((p["reason"] for p in output.points if p["seq"] == seq), "")
