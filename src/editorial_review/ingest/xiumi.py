"""读取秀米公网预览结构树或同一份离线导出。"""

from __future__ import annotations

import gzip
import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..models import SnapshotBundle
from .base import (
    HTML_LIMIT,
    AssetStore,
    SourceAdapter,
    check_public_url,
    check_web_url,
    fetch,
    new_bundle,
    save_bundle,
    save_payload,
    scrub_data,
    scrub_text,
    text_secrets,
    url_secrets,
)
from .wechat_mp import html_references, resource_url, static_fields

_XIUMI = frozenset({"v.xiumius.cn", "a.xiumius.cn", "r.xiumius.cn", "v.xiumi.us"})
XIUMI_IMAGE_KEYS = {"src", "data-src", "image", "image_url", "img", "img_url"}
_CONTENT_KEYS = {
    "content",
    "contents",
    "children",
    "components",
    "root",
    "body",
    "data",
    "blocks",
    "items",
    "nodes",
    "pages",
    "show_data",
    "sections",
    "elements",
    "html",
    "text",
}
_NON_CONTENT = {"_comp", "style", "styles", "metadata", "config", "authorAppendix", "$appendix"}


def xiumi_content(value: Any, path: str = "$") -> Iterator[tuple[str, str, str]]:
    """同一图层以成品HTML或结构子树为准，防止正文与素材重复计数。"""
    if isinstance(value, list):
        for index, child in enumerate(value):
            yield from xiumi_content(child, f"{path}[{index}]")
    elif isinstance(value, dict):
        comp = value.get("_comp")
        rendered = comp.get("_$raHTML") if isinstance(comp, dict) else None
        if isinstance(rendered, str) and rendered.strip():
            yield "html", rendered, f"{path}._comp._$raHTML"
            return
        for key, child in value.items():
            if key in _NON_CONTENT:
                continue
            current = f"{path}.{key}"
            if key in XIUMI_IMAGE_KEYS and isinstance(child, str) and child:
                yield "image", child, current
            elif key in _CONTENT_KEYS or isinstance(child, (list, dict)):
                yield from xiumi_content(child, current)
    elif isinstance(value, str) and value.strip():
        yield ("html" if re.search(r"<[a-zA-Z][^>]*>", value) else "text"), value, path


def xiumi_references(value: Any, base: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key in ("cover", "cover_url", "wxcover_1_1", "wxcover_235_1"):
            if isinstance(value.get(key), str) and value[key]:
                yield resource_url(value[key], base), "cover"
    for kind, item, _ in xiumi_content(value):
        if kind == "image":
            yield resource_url(item, base), kind
        elif kind == "html":
            yield from html_references(BeautifulSoup(item, "html.parser"), base, wechat=False)


def _json_bytes(raw: bytes) -> bytes:
    if not raw.startswith(b"\x1f\x8b"):
        return raw
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        result = stream.read(HTML_LIMIT + 1)
    if len(result) > HTML_LIMIT:
        raise ValueError("秀米结构树解压后超出大小上限")
    return result


class XiumiPreviewAdapter(SourceAdapter):
    def can_handle(self, source: str) -> bool:
        parts = urlsplit(source)
        return (parts.scheme in {"http", "https"} and parts.hostname in _XIUMI) or (
            not parts.scheme and Path(source).suffix.lower() == ".json"
        )

    def ingest(
        self,
        source: str,
        out_dir: str | Path,
        *,
        download_assets: bool = True,
        from_html: str | None = None,
        **kwargs: Any,
    ) -> SnapshotBundle:
        bundle = new_bundle(source, "xiumi_preview", out_dir)
        try:
            online = urlsplit(source).scheme in {"http", "https"}
            secrets = url_secrets(source) if online else set()
            local = Path(from_html or source).resolve() if from_html or not online else None
            base = source if online else ""
            if local is None:
                raw, _, bundle.http_status, base = fetch(source, lambda url: check_web_url(url, _XIUMI))
            else:
                raw = local.read_bytes()
            if raw.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
                markup = raw.decode("utf-8-sig", errors="replace")
                secrets |= text_secrets(markup)
                soup = BeautifulSoup(markup, "html.parser")
                _, data = static_fields(
                    soup,
                    set(),
                    "injectedData",
                    {"showInfo"},
                    dotted_fields=True,
                )
                show_info = data.get("showInfo")
                target = show_info.get("show_data_url") if isinstance(show_info, dict) else None
                if not isinstance(target, str) or not target:
                    if local is None:
                        raise ValueError("预览页缺少结构树地址")
                    # 无结构树入口的离线稿可能是导出的成品HTML，保留它的实际版面。
                    save_payload(bundle, "raw_sanitized.html", raw, scrub_text(markup, secrets).encode())
                    bundle.extra["base_url"] = scrub_text(base.split("?", 1)[0], secrets)
                    bundle.assets = AssetStore(bundle.snapshot_dir).collect(
                        html_references(soup, base, wechat=False),
                        download=download_assets,
                        secrets=secrets,
                        local_root=local.parent,
                    )
                    return save_bundle(bundle)
                if local is not None:
                    parts = urlsplit(target)
                    relative = Path(parts.path)
                    filename = relative.name if parts.netloc or relative.is_absolute() else relative
                    candidate = (local.parent / filename).resolve()
                    if parts.scheme not in {"", "http", "https"} or not candidate.is_relative_to(local.parent):
                        raise ValueError("离线预览需要同目录结构树JSON")
                    raw = candidate.read_bytes()
                    base = resource_url(target, base) if base or parts.netloc else ""
                else:
                    target = resource_url(target, base)
                    secrets |= url_secrets(target)
                    raw, _, bundle.http_status, base = fetch(target, check_public_url)
            payload = _json_bytes(raw)
            data = json.loads(payload)
            if not isinstance(data, (list, dict)):
                raise ValueError("秀米结构树必须是对象或数组")
            secrets |= text_secrets(payload.decode("utf-8-sig"))
            clean = scrub_data(data, secrets)
            save_payload(bundle, "xiumi_show.json", raw, json.dumps(clean, ensure_ascii=False).encode())
            bundle.extra["base_url"] = scrub_data(base.split("?", 1)[0], secrets)
            bundle.assets = AssetStore(bundle.snapshot_dir).collect(
                xiumi_references(data, base),
                download=download_assets,
                secrets=secrets,
                local_root=local.parent if local else None,
            )
        except HTTPError as exc:
            bundle.status = "permission_required" if exc.code in {401, 403} else "error"
            bundle.http_status = exc.code
            exc.close()
        except (OSError, ValueError, EOFError) as exc:
            bundle.status = "error"
            bundle.error_message = type(exc).__name__
        return save_bundle(bundle)
