"""答题卡：版式、渲染与识别。"""

from app.answersheet.layout import LayoutOptions, build_spec
from app.answersheet.omr import OMRDetectError, ReadOptions, decode, decode_document
from app.answersheet.render import render_pdf, spec_checksum
from app.answersheet.spec import AnswerSheetSpec

__all__ = [
    "AnswerSheetSpec",
    "LayoutOptions",
    "OMRDetectError",
    "ReadOptions",
    "build_spec",
    "decode",
    "decode_document",
    "render_pdf",
    "spec_checksum",
]
