"""多来源稿件采集入口。"""

from .base import AssetStore, SourceAdapter
from .registry import ingest_source, load_snapshot

__all__ = ["AssetStore", "SourceAdapter", "ingest_source", "load_snapshot"]
