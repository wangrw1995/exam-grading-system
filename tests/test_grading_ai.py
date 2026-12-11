"""AI 预评模块测试：请求格式、逐点归一化、双跑分歧、异常降级。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.grading import AIConfig, GradeRequest, OpenAICompatibleGrader

RUBRIC = [
    {"seq": 0, "text": "配方正确", "score": 4},
    {"seq": 1, "text": "得出最小值", "score": 6},
]


def _request(**overrides) -> GradeRequest:
    data = {
        "stem": "求 f(x)=x²-2x+3 的最小值",
        "reference": "2",
        "rubric": RUBRIC,
        "image_bytes": b"fake-png-bytes",
        "max_score": 10,
    }
    data.update(overrides)
    return GradeRequest(**data)


class _Handler(BaseHTTPRequestHandler):
    replies: list[str] = []
    calls: list[dict] = []

    def do_POST(self):  # noqa: N802 - http.server 的固定接口
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        type(self).calls.append(
            {
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": body,
            }
        )
        content = type(self).replies.pop(0) if type(self).replies else '{"points": []}'
        payload = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # noqa: D401 - 静默测试日志
        pass


@pytest.fixture()
def ai_server():
    _Handler.replies = []
    _Handler.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", _Handler
    finally:
        server.shutdown()
        thread.join()


def test_grader_parses_and_normalizes(ai_server):
    base_url, handler = ai_server
    handler.replies.append(
        json.dumps(
            {
                "points": [
                    {"seq": 0, "hit": True, "reason": "配方正确"},
                    {"seq": 1, "hit": False, "reason": "没写出最小值"},
                ],
                "confidence": 0.9,
                "summary": "基本正确",
            },
            ensure_ascii=False,
        )
    )

    grader = OpenAICompatibleGrader(AIConfig(base_url, "test-key", "vision-model"))
    result = grader.grade(_request())

    assert result.error is None
    assert [p["hit"] for p in result.points] == [True, False]
    assert result.points[0]["score"] == 4
    assert result.confidence == pytest.approx(0.9)

    call = handler.calls[0]
    assert call["auth"] == "Bearer test-key"
    assert call["path"].endswith("/chat/completions")
    content = call["body"]["messages"][1]["content"]
    assert content[1]["type"] == "image_url"


def test_double_run_conflict_is_flagged(ai_server):
    base_url, handler = ai_server
    handler.replies.extend(
        [
            json.dumps(
                {
                    "points": [{"seq": 0, "hit": True, "reason": "看起来对"}],
                    "confidence": 0.8,
                    "summary": "",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "points": [{"seq": 0, "hit": False, "reason": "步骤缺失"}],
                    "confidence": 0.6,
                    "summary": "",
                },
                ensure_ascii=False,
            ),
        ]
    )

    grader = OpenAICompatibleGrader(AIConfig(base_url, "k", "m", runs=2))
    result = grader.grade(_request(rubric=[RUBRIC[0]], max_score=4))

    assert result.error is None
    assert result.conflict_seqs == [0]
    assert result.points[0]["hit"] is False
    assert result.confidence == pytest.approx(0.7)
    assert len(handler.calls) == 2


def test_bad_json_becomes_error(ai_server):
    base_url, handler = ai_server
    handler.replies.append("这不是 JSON")

    grader = OpenAICompatibleGrader(AIConfig(base_url, "k", "m"))
    result = grader.grade(_request())

    assert result.error is not None
    assert "AI 调用失败" in result.error


def test_missing_image_skips_network(ai_server):
    base_url, handler = ai_server
    grader = OpenAICompatibleGrader(AIConfig(base_url, "k", "m"))

    result = grader.grade(_request(image_bytes=b""))

    assert result.error is not None
    assert "缺少作答图片" in result.error
    assert handler.calls == []
