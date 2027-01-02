"""将本地稿件复制到可独立复跑的快照目录。"""

from __future__ import annotations

import email
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup

from ..models import AssetRef, SnapshotBundle
from ..redaction import sanitize_wechat_html
from .base import (
    AssetStore,
    SourceAdapter,
    digest,
    new_bundle,
    safe_url,
    save_bundle,
    save_payload,
    scrub_text,
    text_secrets,
)
from .wechat_mp import html_references, resource_url

LOCAL_TYPES = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".docx": "docx",
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".shtml": "html",
    ".mhtml": "mhtml",
    ".mht": "mhtml",
}
MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[\"'][^\"']*[\"'])?\s*\)")


def _decode_text_with_fallback(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _ensure_full_html_document(markup: str) -> str:
    """对秀米/135编辑器复制出的无<html>外壳富文本片段自动补齐标准移动视口与UTF-8文档头。"""
    if re.search(r"<html\b|<!doctype\s+html", markup, re.I):
        return markup
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<style>html,body{margin:0;padding:0;background:#fff;color:#222;"
        "font-family:'PingFang SC','Microsoft YaHei',sans-serif;line-height:1.6}"
        "#js_content{max-width:677px;margin:0 auto;padding:12px 14px;box-sizing:border-box}"
        "#js_content img{max-width:100% !important;height:auto !important}</style>"
        f"</head><body><div id='js_content'>{markup}</div></body></html>"
    )


def _unpack_mhtml(raw: bytes, store: AssetStore, secrets: set[str]) -> tuple[str, list[AssetRef], str]:
    """解包浏览器“另存为单一文件”导出的 MHTML (.mhtml/.mht) 网页归档，恢复正文 HTML 与内嵌图片/样式表。"""
    msg = email.message_from_bytes(raw)
    base_url = str(msg.get("Snapshot-Content-Location") or msg.get("Content-Location") or "").strip()
    html_text = ""
    embedded_assets: list[AssetRef] = []
    cid_to_url: dict[str, str] = {}

    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        loc = str(part.get("Content-Location") or "").strip()
        cid = str(part.get("Content-ID") or "").strip().strip("<>")
        if ctype == "text/html" and not html_text:
            charset = part.get_content_charset()
            if charset:
                try:
                    html_text = payload.decode(charset, errors="replace")
                except LookupError:
                    html_text = _decode_text_with_fallback(payload)
            else:
                html_text = _decode_text_with_fallback(payload)
            if loc and not base_url:
                base_url = loc
            continue
        if ctype.startswith(("image/", "font/")) or ctype == "text/css":
            kind = "stylesheet" if ctype == "text/css" else ("font" if ctype.startswith("font/") else "image")
            ref_url = loc or (f"cid:{cid}" if cid else "")
            if not ref_url:
                continue
            key = digest(ref_url.encode("utf-8"))
            disp = safe_url(ref_url) if ref_url.startswith(("http://", "https://")) else ref_url
            ref = AssetRef(f"a{key[:16]}", kind, scrub_text(disp, secrets), key, extra={"scope": "article"})
            try:
                store.persist(ref, payload, ctype, secrets)
                embedded_assets.append(ref)
                if cid and loc:
                    cid_to_url[f"cid:{cid}"] = loc
            except ValueError:
                continue

    if not html_text:
        raise ValueError("MHTML归档中未找到text/html正文")
    for cid_ref, loc_url in cid_to_url.items():
        html_text = html_text.replace(cid_ref, loc_url)
    return html_text, embedded_assets, base_url


def _sanitize_docx(raw: bytes) -> bytes:
    with ZipFile(BytesIO(raw)) as source:
        xml = {
            info.filename: source.read(info).decode("utf-8")
            for info in source.infolist()
            if info.filename.endswith((".xml", ".rels"))
        }
        secrets = set().union(*(text_secrets(text) for text in xml.values()))
        cleaned = {name: scrub_text(text, secrets).encode() for name, text in xml.items()}
        altered = {name: data for name, data in cleaned.items() if data != xml[name].encode()}
        if not altered:
            return raw
        output = BytesIO()
        with ZipFile(output, "w") as target:
            for info in source.infolist():
                target.writestr(info, altered[info.filename] if info.filename in altered else source.read(info))
        return output.getvalue()


def _docx_images(payload: bytes, store: AssetStore) -> list[AssetRef]:
    try:
        from docx import Document
        from docx.oxml.ns import qn
    except ImportError:
        return []
    document = Document(BytesIO(payload))
    refs: dict[str, AssetRef] = {}
    for element in document.element.body.iter(qn("a:blip")):
        rel_id = element.get(qn("r:embed"))
        if not rel_id or rel_id not in document.part.rels:
            continue
        if rel_id in refs:
            refs[rel_id].occurrence_count += 1
            continue
        part = document.part.rels[rel_id].target_part
        url = f"docx:{rel_id}"
        key = digest(url.encode())
        ref = refs[rel_id] = AssetRef(f"a{key[:16]}", "image", url, key)
        try:
            store.persist(ref, part.blob, part.content_type)
        except (ValueError, ImportError, OSError):
            ref.status = "failed"
    return list(refs.values())


class LocalFileAdapter(SourceAdapter):
    def can_handle(self, source: str) -> bool:
        return "://" not in source and Path(source).suffix.lower() in LOCAL_TYPES

    def ingest(
        self,
        source: str,
        out_dir: str | Path,
        *,
        download_assets: bool = True,
        **kwargs: Any,
    ) -> SnapshotBundle:
        path = Path(source).expanduser().resolve()
        suffix = path.suffix.lower()
        kind = LOCAL_TYPES[suffix]
        bundle = new_bundle(str(path), kind, out_dir)
        try:
            raw = path.read_bytes()
            if kind == "docx":
                clean = _sanitize_docx(raw)
                save_payload(bundle, "source.docx", raw, clean)
                if download_assets:
                    bundle.assets = _docx_images(clean, AssetStore(bundle.snapshot_dir))
                return save_bundle(bundle)
            if kind == "mhtml":
                store = AssetStore(bundle.snapshot_dir)
                mhtml_html, embedded, base_url = _unpack_mhtml(raw, store, set())
                secrets = text_secrets(mhtml_html)
                wrapped = _ensure_full_html_document(mhtml_html)
                clean = scrub_text(sanitize_wechat_html(wrapped)[0], secrets)
                save_payload(bundle, "raw_sanitized.html", raw, clean.encode("utf-8"))
                if base_url:
                    bundle.extra["base_url"] = scrub_text(base_url.split("?", 1)[0], secrets)
                soup = BeautifulSoup(wrapped, "html.parser")
                if soup.select_one("#js_content") is not None and ("rich_media" in wrapped or "cgiDataNew" in wrapped):
                    bundle.extra["is_wechat_dom"] = True
                seen_hashes = {a.url_hash for a in embedded}
                extra_refs = [
                    r
                    for r in html_references(soup, base_url, wechat=bool(bundle.extra.get("is_wechat_dom")))
                    if digest(r[0].encode("utf-8")) not in seen_hashes
                ]
                fetched = (
                    store.collect(extra_refs, download=download_assets, secrets=secrets, local_root=path.parent)
                    if extra_refs
                    else []
                )
                bundle.assets = [*embedded, *fetched]
                return save_bundle(bundle)
            text = _decode_text_with_fallback(raw)
            secrets = text_secrets(text)
            if kind == "html":
                text = _ensure_full_html_document(text)
            clean = scrub_text(sanitize_wechat_html(text)[0] if kind == "html" else text, secrets)
            save_payload(
                bundle, "raw_sanitized.html" if kind == "html" else f"source{suffix}", raw, clean.encode("utf-8")
            )
            refs: list[tuple[str, str]] = []
            if kind == "html":
                soup = BeautifulSoup(text, "html.parser")
                if soup.select_one("#js_content") is not None and ("rich_media" in text or "cgiDataNew" in text):
                    bundle.extra["is_wechat_dom"] = True
                refs = html_references(soup, "", wechat=bool(bundle.extra.get("is_wechat_dom")))
            elif kind == "markdown":
                refs = [(resource_url(match[2] or match[3]), "image") for match in MD_IMAGE.finditer(text)]
            bundle.assets = AssetStore(bundle.snapshot_dir).collect(
                refs,
                download=download_assets,
                secrets=secrets,
                local_root=path.parent,
            )
        except (OSError, ValueError, BadZipFile) as exc:
            bundle.status = "error"
            bundle.error_message = type(exc).__name__
        return save_bundle(bundle)
