"""将各来源的统计与证据覆盖写入统一契约。"""

from __future__ import annotations

from collections import Counter

from ..models import NormalizedDocument, SnapshotBundle
from .context_analyzer import analyze_document_context
from .docx_md import parse_local_document
from .wechat_html import parse_wechat_html


def parse_snapshot(bundle: SnapshotBundle) -> NormalizedDocument:
    wechat = bundle.source_kind in {"wechat_mp_article", "wechat_mp_preview"} or bool(
        bundle.extra.get("is_wechat_dom") and bundle.sanitized_file == "raw_sanitized.html"
    )
    doc = parse_wechat_html(bundle) if wechat else parse_local_document(bundle)
    counts = [sum(not char.isspace() for char in block.text) for block in doc.blocks]
    fonts = Counter(
        f"{size:g}" for block in doc.blocks if block.text.strip() for size in block.inline_font_sizes_px if size > 0
    )
    doc.stats.setdefault("image_node_count", 0)
    doc.stats.setdefault("unique_image_count", 0)
    doc.stats.setdefault("svg_count", 0)
    doc.stats.setdefault("svg_smil_count", 0)
    doc.stats.setdefault("css_animation_count", 0)
    doc.stats.setdefault("scroll_container_count", 0)
    doc.stats.setdefault("embedded_widget_count", 0)
    doc.stats.update(
        total_chars=sum(counts),
        block_count=len(doc.blocks),
        long_paragraph_count=sum(n > 270 for n in counts),
        hidden_link_count=sum(link.is_hidden for link in doc.links),
        inline_font_size_histogram=dict(sorted(fonts.items(), key=lambda item: float(item[0]))),
    )
    # 仅以正文/封面实际引用的图片素材计算图片覆盖度，避免微信全局壳层 CSS 中的废弃图标污染覆盖度
    images = [
        asset
        for asset in doc.assets
        if asset.kind in {"image", "cover", "svg_external"}
        and asset.extra.get("scope") != "shell"
        and (
            asset.kind in {"cover", "svg_external"}
            or asset.block_ids
            or asset.extra.get("scope") in {"article", "cover"}
            or "res.wx.qq.com/" not in (asset.original_url or "")
        )
    ]
    styles = [asset for asset in doc.assets if asset.kind == "stylesheet"]

    def resources(assets: list, expected: int = 0) -> str:
        if not assets:
            return "partial" if expected else "not_applicable"
        if any(asset.status != "downloaded" or not asset.local_path for asset in assets):
            return "partial"
        return "complete"

    failed = bundle.status != "ok"
    doc.coverage.update(
        body="unavailable" if failed or not doc.extra.get("body_found") else "complete",
        metadata="unavailable" if failed else "complete" if doc.metadata.title else "partial",
        images="unavailable" if failed else resources(images, doc.stats["image_node_count"]),
        stylesheets="unavailable" if failed else resources(styles),
        mobile_layout="unavailable" if failed or doc.sanitized_html_path else "not_applicable",
        dark_mode="unavailable" if failed or doc.sanitized_html_path else "not_applicable",
    )
    analyze_document_context(doc)
    return doc
