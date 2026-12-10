"""将本地稿件复制到可独立复跑的快照目录。"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup

from ..models import AssetRef, SnapshotBundle
from ..redaction import sanitize_wechat_html
from .base import AssetStore, SourceAdapter, digest, new_bundle, save_bundle, save_payload, scrub_text, text_secrets
from .wechat_mp import html_references, resource_url

LOCAL_TYPES = {".md": "markdown", ".txt": "text", ".docx": "docx", ".html": "html", ".htm": "html"}
MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[\"'][^\"']*[\"'])?\s*\)")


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
            text = raw.decode("utf-8-sig")
            secrets = text_secrets(text)
            clean = scrub_text(sanitize_wechat_html(text)[0] if kind == "html" else text, secrets)
            save_payload(bundle, "raw_sanitized.html" if kind == "html" else f"source{suffix}", raw, clean.encode())
            refs: list[tuple[str, str]] = []
            if kind == "html":
                refs = html_references(BeautifulSoup(text, "html.parser"), "", wechat=False)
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
