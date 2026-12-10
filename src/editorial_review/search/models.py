"""统一检索与文章读取数据契约。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


def normalize_date_bound(value: str | None, *, is_end: bool = False) -> str | None:
    """将 YYYY / YYYY-MM / YYYY-MM-DD（含斜杠写法）规范化为完整 YYYY-MM-DD 边界。"""
    raw = (value or "").strip()
    if not raw:
        return None
    m = re.match(r"^(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?", raw)
    if not m:
        return raw[:10]
    y = int(m.group(1))
    mo = int(m.group(2)) if m.group(2) else (12 if is_end else 1)
    if m.group(3):
        d = int(m.group(3))
    elif is_end:
        d = (
            31
            if mo in (1, 3, 5, 7, 8, 10, 12)
            else (29 if mo == 2 and (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else (28 if mo == 2 else 30))
        )
    else:
        d = 1
    return f"{y:04d}-{mo:02d}-{d:02d}"


@dataclass
class SearchHit:
    """跨源归一化后的单条推文检索命中记录。"""

    hit_id: str
    source_channel: str  # local_saved | local_drafts | orangepi_wemp | sogou_weixin
    title: str
    account: str = ""
    publish_time: str = ""
    url: str = ""
    article_id: str | None = None
    draft_id: str | None = None
    snippet: str = ""
    has_full_content: bool = False
    matched_queries: list[str] = field(default_factory=list)
    score: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChannelReport:
    """单个检索通道的运行与覆盖状态（严分未命中、需验证、冷却中与不可用）。"""

    channel: str
    status: str  # ok | unavailable | verification_required | cooldown | skipped | error
    hit_count: int = 0
    note: str = ""
    retry_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ArticleDocument:
    """单篇推文精读返回结构（支持分页与一键归档入本地库）。"""

    status: str  # ok | verification_required | expired | not_found | content_unavailable | error
    source_channel: str
    article_id: str = ""
    title: str = ""
    account: str = ""
    publish_time: str = ""
    url: str = ""
    content: str = ""
    content_sha256: str = ""
    total_chars: int = 0
    truncated: bool = False
    next_offset: int | None = None
    saved_id: str | None = None
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
