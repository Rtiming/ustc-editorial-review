"""通用网页链接采集适配器（新闻网、编辑器分享页、公开专栏、博客与远程HTML/Markdown稿件）。

严格遵守公网 SSRF 防护（拦截回环、内网、链路本地与保留地址）以及人机验证即停原则（遇验证码或反爬挑战页立即返回 verification_required，绝不绕过）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ..models import SnapshotBundle
from ..redaction import sanitize_wechat_html
from .base import (
    AssetStore,
    SourceAdapter,
    check_public_url,
    fetch,
    is_verification_page,
    new_bundle,
    save_bundle,
    save_payload,
    scrub_text,
    text_secrets,
    url_secrets,
)
from .wechat_mp import html_references

_CAPTCHA_MARKERS = (
    "cf-turnstile",
    "challenges.cloudflare.com/turnstile",
    "g-recaptcha",
    "h-captcha",
    "verify you are human",
    "完成验证后即可继续访问",
)


def _decode_web_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _is_generic_challenge_page(html_text: str, final_url: str) -> bool:
    if is_verification_page(html_text, final_url):
        return True
    low = (html_text or "").lower()
    if any(m in low for m in _CAPTCHA_MARKERS):
        soup = BeautifulSoup(html_text, "html.parser")
        # 仅当页面无实质正文段落（常见于整页人机验证拦截门）时判为验证拦截，避免误判带评论验证码的正常文章页
        p_chars = sum(len(p.get_text(strip=True)) for p in soup.find_all("p"))
        if p_chars < 120 and soup.find("article") is None:
            return True
    return False


class WebArticleAdapter(SourceAdapter):
    """采集任意公网 HTTP/HTTPS 文章页、编辑器分享页或远程 Markdown/纯文本稿件。"""

    def can_handle(self, source: str) -> bool:
        parts = urlsplit(source)
        return parts.scheme in {"http", "https"} and bool(parts.hostname)

    def ingest(
        self,
        source: str,
        out_dir: str | Path,
        *,
        download_assets: bool = True,
        from_html: str | None = None,
        **kwargs: Any,
    ) -> SnapshotBundle:
        bundle = new_bundle(source, "web_article", out_dir)
        try:
            secrets = url_secrets(source)
            final_url = source
            mime = "text/html"
            if from_html is not None:
                local = Path(from_html).expanduser().resolve()
                raw = local.read_bytes()
            else:
                raw, mime, bundle.http_status, final_url = fetch(source, check_public_url)
                secrets |= url_secrets(final_url)

            text = _decode_web_bytes(raw)
            secrets |= text_secrets(text)
            url_path = urlsplit(final_url).path.lower()

            # 远程 Markdown 或纯文本直链
            looks_like_html = bool(
                re.search(r"<!doctype\s+html|<html\b|<body\b|<article\b|<section\b|<div\b|<p\b", text, re.I)
            )
            if not looks_like_html and (
                mime in {"text/markdown", "text/plain"} or url_path.endswith((".md", ".markdown", ".txt"))
            ):
                is_md = mime == "text/markdown" or url_path.endswith((".md", ".markdown"))
                bundle.source_kind = "markdown" if is_md else "text"
                ext = ".md" if is_md else ".txt"
                clean_txt = scrub_text(text, secrets)
                save_payload(bundle, f"source{ext}", raw, clean_txt.encode("utf-8"))
                return save_bundle(bundle)

            if _is_generic_challenge_page(text, final_url):
                bundle.status = "verification_required"
                return save_bundle(bundle)

            clean_html = scrub_text(sanitize_wechat_html(text)[0], secrets)
            soup = BeautifulSoup(text, "html.parser")
            if soup.select_one("#js_content") is not None and ("rich_media" in text or "cgiDataNew" in text):
                bundle.extra["is_wechat_dom"] = True
            save_payload(bundle, "raw_sanitized.html", raw, clean_html.encode("utf-8"))
            bundle.extra["base_url"] = scrub_text(final_url.split("?", 1)[0], secrets)
            bundle.assets = AssetStore(bundle.snapshot_dir).collect(
                html_references(soup, final_url, wechat=bool(bundle.extra.get("is_wechat_dom"))),
                download=download_assets,
                secrets=secrets,
                local_root=Path(from_html).expanduser().resolve().parent if from_html else None,
            )
        except HTTPError as exc:
            bundle.status = "permission_required" if exc.code in {401, 403} else "error"
            bundle.http_status = exc.code
            exc.close()
        except (OSError, ValueError) as exc:
            bundle.status = "error"
            bundle.error_message = type(exc).__name__
        return save_bundle(bundle)
