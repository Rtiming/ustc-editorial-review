"""统一入口与快照回读。"""

from __future__ import annotations

import json
from pathlib import Path

from ..models import SnapshotBundle
from .base import digest, snapshot_path
from .local_file import LocalFileAdapter
from .web_article import WebArticleAdapter
from .wechat_mp import WeChatMPAdapter
from .xiumi import XiumiPreviewAdapter


def ingest_source(
    source: str,
    out_dir: str | Path,
    *,
    download_assets: bool = True,
    from_html: str | None = None,
    source_kind_hint: str | None = None,
) -> SnapshotBundle:
    wechat, xiumi, local, web = WeChatMPAdapter(), XiumiPreviewAdapter(), LocalFileAdapter(), WebArticleAdapter()
    if source_kind_hint == "xiumi_preview" or (xiumi.can_handle(source) and from_html is not None):
        adapter = xiumi
    elif source_kind_hint == "web_article":
        adapter = web
    elif source_kind_hint in {"wechat_mp_preview", "wechat_mp_article"} or (
        wechat.can_handle(source) and from_html is not None
    ):
        adapter = wechat
    elif from_html is not None and web.can_handle(source):
        adapter = web
    elif from_html is not None:
        adapter = wechat
    else:
        adapter = next((item for item in (wechat, xiumi, local, web) if item.can_handle(source)), None)
    if adapter is None:
        raise ValueError("不支持的稿件来源")
    return adapter.ingest(
        source,
        out_dir,
        download_assets=download_assets,
        from_html=from_html,
        source_kind_hint=source_kind_hint,
    )


def load_snapshot(snapshot_dir: str | Path) -> SnapshotBundle:
    root = Path(snapshot_dir).resolve()
    data = json.loads((root / "snapshot_meta.json").read_text(encoding="utf-8"))
    bundle = SnapshotBundle.from_dict({**data, "snapshot_dir": str(root)})
    if bundle.sanitized_file and bundle.sanitized_sha256:
        if digest(snapshot_path(bundle, bundle.sanitized_file).read_bytes()) != bundle.sanitized_sha256:
            raise ValueError("快照正文SHA-256校验失败")
    return bundle
