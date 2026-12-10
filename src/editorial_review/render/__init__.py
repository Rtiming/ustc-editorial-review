"""浏览器离线回放与图文圈注证据入口。"""

from .evidence_annotator import annotate_report_evidence
from .playwright_renderer import find_browser_executable, render_document
from .profiles import VIEWPORT_PROFILES, render_matrix

__all__ = [
    "VIEWPORT_PROFILES",
    "annotate_report_evidence",
    "find_browser_executable",
    "render_document",
    "render_matrix",
]
