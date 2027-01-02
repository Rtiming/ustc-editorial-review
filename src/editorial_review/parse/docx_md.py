"""本地文稿与秀米结构树归一化。"""

from __future__ import annotations

import json
import re
from io import BytesIO
from typing import Any

from bs4 import BeautifulSoup

from ..ingest.base import digest, safe_url, scrub_text, snapshot_path
from ..ingest.local_file import MD_IMAGE
from ..ingest.wechat_mp import metadata_tag, resource_url
from ..ingest.xiumi import xiumi_content
from ..models import AssetRef, ContentBlock, DocumentMetadata, LinkEntity, NormalizedDocument, SnapshotBundle
from .wechat_html import _URL, _asset_for, collect_credits, document_from_bundle, extract_html

_MD_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_MD_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _add_link(doc: NormalizedDocument, kind: str, url: str, text: str, block_id: str) -> None:
    doc.links.append(
        LinkEntity(
            f"l{len(doc.links) + 1:03d}",
            kind,
            safe_url(url),
            scrub_text(text),
            block_id=block_id,
        )
    )


def _raw_links(doc: NormalizedDocument, text: str, block_id: str) -> None:
    for item in _URL.finditer(text):
        url = item[0].rstrip(".,;:)")
        _add_link(doc, "raw_text_url", url, safe_url(url), block_id)


def _append_block(
    doc: NormalizedDocument,
    text: str,
    role: str,
    *,
    assets: list[AssetRef] | None = None,
    **kwargs: Any,
) -> ContentBlock:
    refs = assets or []
    block = ContentBlock(
        f"b{len(doc.blocks) + 1:03d}",
        len(doc.blocks),
        role,
        scrub_text(text),
        asset_ids=list(dict.fromkeys(asset.asset_id for asset in refs)),
        **kwargs,
    )
    for asset in refs:
        if block.block_id not in asset.block_ids:
            asset.block_ids.append(block.block_id)
    doc.blocks.append(block)
    return block


def _image_stats(doc: NormalizedDocument, refs: list[AssetRef]) -> None:
    doc.stats.update(
        image_node_count=len(refs),
        unique_image_count=len({ref.sha256 or ref.url_hash for ref in refs}),
    )


def _parse_plain(doc: NormalizedDocument, source: str, *, markdown: bool) -> None:
    paragraphs: list[tuple[str, str]] = []
    lines: list[str] = []
    fence = ""

    def flush() -> None:
        if lines:
            paragraphs.append(("paragraph", "\n".join(lines)))
            lines.clear()

    for line in source.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line) if markdown else None
        if marker:
            if not fence:
                flush()
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                if lines:
                    paragraphs.append(("code", "\n".join(lines)))
                    lines.clear()
                fence = ""
            else:
                lines.append(line)
        elif fence:
            lines.append(line)
        elif not line.strip():
            flush()
        elif markdown and (heading := _MD_HEADING.match(line)):
            flush()
            paragraphs.append(("heading" if heading[1] == "#" else "subheading", heading[2]))
        elif markdown and len(lines) == 1 and re.fullmatch(r" {0,3}(?:=+|-+)", line):
            paragraphs.append(("heading" if "=" in line else "subheading", lines.pop()))
        elif markdown and (bullet := _MD_LIST.match(line)):
            flush()
            paragraphs.append(("list_item", line[bullet.end() :]))
        elif markdown and line.lstrip().startswith(">"):
            flush()
            paragraphs.append(("quote", line.lstrip()[1:].lstrip()))
        else:
            lines.append(line)
    flush()

    mapping = {key: ref for ref in doc.assets for key in (ref.original_url, ref.url_hash)}
    images: list[AssetRef] = []
    for role, body in paragraphs:
        inline = markdown and role != "code"
        refs: list[AssetRef] = []
        inline_links: list[tuple[str, str]] = []
        if inline:
            for match in MD_IMAGE.finditer(body):
                ref = _asset_for(doc, mapping, resource_url(match[2] or match[3]), "image")
                ref.alt = ref.alt or scrub_text(match[1])
                refs.append(ref)
            body = MD_IMAGE.sub(lambda m: m[1], body)
            inline_links = [(m[2] or m[3], m[1]) for m in _MD_LINK.finditer(body)]
            text_for_urls = _MD_LINK.sub("", body)
            body = _MD_LINK.sub(lambda m: m[1], body)
            body = re.sub(r"(?<!\w)(\*\*|__|\*|_|`)(?=\S)(.+?)(?<=\S)\1", r"\2", body)
        else:
            text_for_urls = body
        block = _append_block(doc, body, "paragraph" if role == "code" else role, assets=refs)
        if role == "heading" and not doc.metadata.title:
            doc.metadata.title = block.text
            doc.metadata.title_sources["heading"] = block.text
        for url, text in inline_links:
            _add_link(doc, "anchor", url, text, block.block_id)
        _raw_links(doc, text_for_urls, block.block_id)
        images.extend(refs)
    _image_stats(doc, images)


def _parse_docx(doc: NormalizedDocument, payload: bytes) -> None:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    source = Document(BytesIO(payload))
    properties = source.core_properties
    doc.metadata = DocumentMetadata(
        title=scrub_text(properties.title),
        author=scrub_text(properties.author),
        digest=scrub_text(properties.subject),
    )
    if doc.metadata.title:
        doc.metadata.title_sources["core_properties"] = doc.metadata.title
    images: list[AssetRef] = []
    mapping = {ref.url_hash: ref for ref in doc.assets}
    for xml in source.element.body.iter(qn("w:p")):
        paragraph = Paragraph(xml, source)
        style = paragraph.style.name if paragraph.style else ""
        role = "paragraph"
        if style == "Title" or style.lower() in {"heading 1", "标题 1"}:
            role = "heading"
        elif style.lower().startswith(("heading ", "标题 ")):
            role = "subheading"
        elif any(parent.tag == qn("w:tc") for parent in xml.iterancestors()):
            role = "table_cell"
        elif style.startswith("List"):
            role = "list_item"
        refs = []
        for image in xml.iter(qn("a:blip")):
            rel_id = image.get(qn("r:embed")) or image.get(qn("r:link"))
            if not rel_id or rel_id not in paragraph.part.rels:
                continue
            relation = paragraph.part.rels[rel_id]
            url = relation.target_ref if relation.is_external else f"docx:{rel_id}"
            key = digest(url.encode())
            ref = mapping.get(key)
            if ref is None:
                ref = _asset_for(doc, mapping, url, "image")
                if not relation.is_external:
                    part = relation.target_part
                    ref.mime_type, ref.byte_size, ref.sha256 = part.content_type, len(part.blob), digest(part.blob)
                    try:
                        from PIL import Image

                        with Image.open(BytesIO(part.blob)) as picture:
                            ref.width, ref.height = picture.size
                    except (ImportError, OSError, ValueError):
                        pass
            refs.append(ref)
        # python-docx的旧版本不把跨run超链接并入paragraph.text。
        text_parts: list[str] = []
        raw_parts: list[str] = []
        links: list[tuple[str, str]] = []
        for child in xml:
            if child.tag not in {qn("w:r"), qn("w:hyperlink")}:
                continue
            text = "".join(
                node.text or "" if node.tag == qn("w:t") else "\t" if node.tag == qn("w:tab") else "\n"
                for node in child.iter()
                if node.tag in {qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")}
            )
            text_parts.append(text)
            if child.tag == qn("w:hyperlink"):
                rel_id = child.get(qn("r:id"))
                anchor = child.get(qn("w:anchor"))
                if rel_id in paragraph.part.rels:
                    links.append((paragraph.part.rels[rel_id].target_ref, text))
                elif anchor:
                    links.append((f"#{anchor}", text))
            else:
                raw_parts.append(text)
        text = "".join(text_parts)
        if not text.strip() and not refs and not links:
            continue
        block = _append_block(
            doc,
            text,
            role,
            assets=refs,
            has_bold=any(run.bold for run in paragraph.runs),
            inline_font_sizes_px=list(
                dict.fromkeys(run.font.size.pt * 4 / 3 for run in paragraph.runs if run.font.size)
            ),
        )
        if role == "heading" and not doc.metadata.title:
            doc.metadata.title = block.text
            doc.metadata.title_sources["heading"] = block.text
        for url, label in links:
            _add_link(doc, "anchor", url, label, block.block_id)
        _raw_links(doc, "".join(raw_parts), block.block_id)
        images.extend(refs)
    _image_stats(doc, images)


def _parse_xiumi(doc: NormalizedDocument, data: Any) -> None:
    base = doc.extra.get("base_url", "")
    mapping = {key: ref for ref in doc.assets for key in (ref.original_url, ref.url_hash)}
    images: list[AssetRef] = []
    fragment_images = 0
    fragment_svgs = 0

    if isinstance(data, dict):
        title, desc = data.get("title"), data.get("desc") or data.get("description")
        cover = data.get("cover_url") or data.get("cover")
        doc.metadata = DocumentMetadata(
            title=scrub_text(title) if isinstance(title, str) else "",
            digest=scrub_text(desc) if isinstance(desc, str) else "",
            cover_url=safe_url(resource_url(cover, base)) if isinstance(cover, str) else "",
        )
        if doc.metadata.title:
            doc.metadata.title_sources["xiumi"] = doc.metadata.title
    for kind, value, path in xiumi_content(data):
        if kind == "image":
            ref = _asset_for(doc, mapping, resource_url(value, base), "image")
            _append_block(doc, "", "paragraph", assets=[ref], extra={"source_path": path})
            images.append(ref)
        elif kind == "html":
            soup = BeautifulSoup(value, "html.parser")
            before = len(doc.blocks)
            extract_html(doc, soup, soup.body or soup)
            for block in doc.blocks[before:]:
                block.extra["source_path"] = path
            fragment_images += doc.stats["image_node_count"]
            fragment_svgs += doc.stats["svg_count"]
            mapping.update({key: ref for ref in doc.assets for key in (ref.original_url, ref.url_hash)})
        else:
            block = _append_block(doc, value, "paragraph", extra={"source_path": path})
            _raw_links(doc, value, block.block_id)
    doc.stats.update(
        image_node_count=len(images) + fragment_images,
        unique_image_count=len(
            {ref.sha256 or ref.url_hash for ref in doc.assets if ref.block_ids and ref.kind in {"image", "cover"}}
        ),
        svg_count=fragment_svgs,
    )


_MAIN_ARTICLE_SELECTORS = (
    "#js_content",
    "article",
    "[role='main']",
    "main",
    ".rich_media_content",
    ".xiumi_content",
    "._135editor",
    ".article-content",
    ".post-content",
    ".entry-content",
    ".news-content",
    ".v_news_content",
    ".trs_editor_view",
)


def _select_article_root(soup: BeautifulSoup, source_kind: str):
    if source_kind == "web_article":
        for sel in _MAIN_ARTICLE_SELECTORS:
            node = soup.select_one(sel)
            if node is not None and (node.get_text(strip=True) or node.find(("img", "svg"))):
                return node
        # 通用网页回退到 body 前剔除导航栏、侧栏等壳层噪音（不改动落盘的原始渲染 HTML）
        if soup.body is not None:
            for noise in soup.body.select("nav, aside, .sidebar, .breadcrumb, .navbar, .site-header, .site-footer"):
                noise.decompose()
            return soup.body
    else:
        js_node = soup.select_one("#js_content")
        if js_node is not None and (js_node.get_text(strip=True) or js_node.find(("img", "svg"))):
            return js_node
    return soup.body or soup


def parse_local_document(bundle: SnapshotBundle) -> NormalizedDocument:
    doc = document_from_bundle(bundle)
    if bundle.status != "ok" or not bundle.sanitized_file:
        return doc
    path = snapshot_path(bundle, bundle.sanitized_file)
    if bundle.source_kind == "docx":
        _parse_docx(doc, path.read_bytes())
    elif bundle.source_kind == "xiumi_preview" and path.suffix == ".json":
        _parse_xiumi(doc, json.loads(path.read_bytes()))
        replay_name = bundle.extra.get("replay_html_file")
        if isinstance(replay_name, str) and replay_name:
            replay_file = snapshot_path(bundle, replay_name)
            if replay_file.is_file():
                doc.sanitized_html_path = str(replay_file)
    elif bundle.source_kind in {"html", "mhtml", "xiumi_preview", "web_article"}:
        doc.sanitized_html_path = str(path)
        soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        og_title = metadata_tag(soup, "og:title")
        heading = soup.find("h1")
        title_node = heading if heading is not None else soup.title
        title_txt = (
            (heading.get_text(" ", strip=True) if heading is not None else "")
            or og_title
            or (title_node.get_text(" ", strip=True) if title_node is not None else "")
        )
        doc.metadata = DocumentMetadata(
            title=scrub_text(title_txt),
            digest=scrub_text(metadata_tag(soup, "og:description") or metadata_tag(soup, "description") or ""),
            author=scrub_text(metadata_tag(soup, "author") or metadata_tag(soup, "og:article:author") or ""),
            account_name=scrub_text(metadata_tag(soup, "og:site_name") or ""),
            cover_url=safe_url(metadata_tag(soup, "og:image") or ""),
        )
        pub_raw = metadata_tag(soup, "article:published_time") or metadata_tag(soup, "og:release_date")
        if pub_raw:
            from .wechat_html import _iso

            doc.metadata.publish_time_iso = _iso(pub_raw)
        root_node = _select_article_root(soup, bundle.source_kind)
        extract_html(doc, soup, root_node)
        if not doc.metadata.title:
            first_head = next(
                (b.text.strip() for b in doc.blocks if b.role in ("heading", "subheading") and b.text.strip()), ""
            )
            first_short = next((b.text.strip() for b in doc.blocks[:3] if 2 <= len(b.text.strip()) <= 42), "")
            doc.metadata.title = first_head or first_short
    else:
        _parse_plain(doc, path.read_text(encoding="utf-8"), markdown=bundle.source_kind == "markdown")
    doc.extra["body_found"] = bool(doc.blocks) or bool(doc.stats.get("image_node_count"))
    collect_credits(doc)
    return doc
