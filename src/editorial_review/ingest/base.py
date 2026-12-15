"""采集适配器与私有快照存储。"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import os
import re
import socket
import tempfile
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..models import AssetRef, SnapshotBundle
from ..redaction import SENSITIVE_QUERY_KEYS, build_source_ref, redact_text, redact_url

HTML_LIMIT = 24 * 1024 * 1024
ASSET_LIMIT = 20 * 1024 * 1024
_TIMEOUT = 10
_HOST_FAIL_THRESHOLD = 3
_KEYS = "|".join(sorted(SENSITIVE_QUERY_KEYS, key=len, reverse=True))
_QUERY_PREFIX = r"(?:[?&]|&amp;|%[23][6fF]|\\u00(?:26|3[fF])|\\x(?:26|3[fF]))"
_STRONG_KEYS = "|".join(sorted(SENSITIVE_QUERY_KEYS - {"key", "token"}, key=len, reverse=True))
_PARAM = re.compile(rf"""(?i)((?:{_QUERY_PREFIX})(?:{_KEYS})\s*(?:=|%3d|\\u003d|\\x3d)\s*)([^&#\s"'<>\\]+)""")
_PROPERTY = re.compile(
    rf"""(?i)((?<![\w$.-])(?:var\s+|window\.)?["']?(?:{_STRONG_KEYS}|is_temp_url)['"]?\s*[:=]\s*)(["'])(.*?)\2"""
)
_URL_TEXT = re.compile(r"""https?://[^\s"'<>]+""")


CSS_URL = re.compile(r"""(url\(\s*)(['"]?)([^)'"]+?)\2(\s*\))""", re.I)
CSS_IMPORT = re.compile(r"""(@import\s+)(['"])([^'"]+)\2""", re.I)
_CSS_IMPORT_URL = re.compile(r"""@import\s+url\(\s*(['"]?)([^)'"]+?)\1\s*\)""", re.I)
_CSS_DATA_URL_QUOTED = re.compile(r"""url\(\s*(['"])data:.*?\1\s*\)""", re.I | re.S)
_CSS_DATA_URL_BARE = re.compile(r"""url\(\s*data:[^)]*\)""", re.I | re.S)


def css_references(
    text: str, base_url: str, *, scope: str | None = None
) -> list[tuple[str, str] | tuple[str, str, str]]:
    # 先剥离已内联的 data: URI，避免把 SVG data URI 内部的 url(#linearGradient-1) / url(%23clip...) 误当远程素材抓取
    stripped = _CSS_DATA_URL_QUOTED.sub("", text)
    stripped = _CSS_DATA_URL_BARE.sub("", stripped)
    imports = {match[3].strip() for match in CSS_IMPORT.finditer(stripped)}
    imports.update(match[2].strip() for match in _CSS_IMPORT_URL.finditer(stripped))
    urls = dict.fromkeys([*(match[3].strip() for match in CSS_URL.finditer(stripped)), *sorted(imports)])
    refs: list[tuple[str, str] | tuple[str, str, str]] = []
    for value in urls:
        cleaned = value.strip()
        lower = cleaned.lower()
        if (
            not cleaned
            or cleaned.startswith("#")
            or unquote(cleaned).startswith("#")
            or lower.startswith(("data:", "javascript:", "about:", "blob:"))
        ):
            continue
        url = "https:" + cleaned if cleaned.startswith("//") else urljoin(base_url, cleaned)
        # 跳过微信全量表情库 CSS 图标，避免单篇抓取额外拉取两百余张正文未使用的表情素材
        if "res.wx.qq.com/t/wx_fed/we-emoji/" in url:
            continue
        path = urlsplit(url).path.split(";", 1)[0].lower()
        kind = (
            "stylesheet"
            if cleaned in imports
            else "font"
            if path.endswith((".woff", ".woff2", ".ttf", ".otf"))
            else "image"
        )
        refs.append((url, kind, scope) if scope else (url, kind))
    return refs


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scrub_text(text: str, secrets: Iterable[str] = ()) -> str:
    # 补齐共享脱敏接口未覆盖的短值、对象字段和编码参数。
    for secret in sorted({v for v in secrets if v}, key=len, reverse=True):
        if len(secret) >= 6 and secret != "[REDACTED]":
            for value in {secret, quote(secret, safe=""), quote_plus(secret), html.escape(secret)}:
                text = text.replace(value, "[REDACTED]")
    text = _PARAM.sub(r"\1[REDACTED]", redact_text(text))
    return _PROPERTY.sub(
        lambda m: (
            f"{m[1]}{m[2]}[REDACTED]{m[2]}"
            if m[3] and not (m[1].lstrip().startswith("is_temp_url") and m[3] in {"0", "1"})
            else m[0]
        ),
        text,
    )


def url_secrets(url: str) -> set[str]:
    return {value for key, value in parse_qsl(urlsplit(url).query) if key.lower() in SENSITIVE_QUERY_KEYS and value}


def text_secrets(text: str) -> set[str]:
    decoded = html.unescape(text)
    decoded = re.sub(r"\\(?:u00|x)(26|3[dD]|3[fF])", lambda m: chr(int(m[1], 16)), decoded)
    query = {unquote(m[2]) for m in _PARAM.finditer(decoded)}
    return query | {m[3] for m in _PROPERTY.finditer(decoded) if m[3] and m[3] not in {"0", "1"}}


def safe_url(url: str) -> str:
    return scrub_text(redact_url(html.unescape(url))) if url else ""


def is_verification_page(html_text: str, final_url: str = "") -> bool:
    """判定响应是否为微信人机验证/反爬拦截页（严格触发即停，绝不绕过）。"""
    low_url = (final_url or "").lower()
    if any(m in low_url for m in ("wappoc_appmsgcaptcha", "secitptpage/verify", "antispider")):
        return True
    body = html_text or ""
    if "js_content" in body:
        return False
    return any(
        marker in body
        for marker in ("环境异常", "完成验证后即可继续访问", "wappoc_appmsgcaptcha", "去验证", "请输入验证码")
    )


def scrub_data(value: Any, secrets: Iterable[str] = ()) -> Any:
    if isinstance(value, str):
        return scrub_text(_URL_TEXT.sub(lambda m: safe_url(m[0]), value), secrets)
    if isinstance(value, list):
        return [scrub_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {
            scrub_text(key, secrets): "[REDACTED]"
            if key.lower() in SENSITIVE_QUERY_KEYS and item
            else scrub_data(item, secrets)
            for key, item in value.items()
        }
    return value


def write_private(path: Path, data: bytes) -> None:
    # 原子替换避免中断时把半份文件留给后续离线复跑。
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def new_bundle(source: str, kind: str, out_dir: str | Path) -> SnapshotBundle:
    return SnapshotBundle(
        snapshot_id=digest(f"{kind}\0{source}".encode())[:16],
        source_kind=kind,
        source_ref=scrub_text(build_source_ref(source, kind)),
        captured_at=datetime.now(timezone.utc).isoformat(),
        status="ok",
        snapshot_dir=str(Path(out_dir).resolve()),
    )


def snapshot_path(bundle: SnapshotBundle, filename: str) -> Path:
    root = Path(bundle.snapshot_dir).resolve()
    path = (root / filename).resolve()
    if not path.is_relative_to(root):
        raise ValueError("快照路径超出快照目录")
    return path


def save_bundle(bundle: SnapshotBundle) -> SnapshotBundle:
    root = Path(bundle.snapshot_dir)
    manifest = {asset.url_hash: asset.to_dict() for asset in bundle.assets}
    for name, value in (("asset_manifest.json", manifest), ("snapshot_meta.json", bundle.to_dict())):
        write_private(root / name, json.dumps(value, ensure_ascii=False, indent=2).encode())
    return bundle


def save_payload(bundle: SnapshotBundle, filename: str, raw: bytes, sanitized: bytes) -> None:
    write_private(snapshot_path(bundle, filename), sanitized)
    bundle.sanitized_file = filename
    bundle.raw_sha256 = digest(raw)
    bundle.sanitized_sha256 = digest(sanitized)
    if raw == sanitized:
        bundle.raw_file = filename


def check_web_url(url: str, hosts: frozenset[str] | None = None) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.port not in {None, 80, 443}
        or (hosts is not None and parts.hostname not in hosts)
    ):
        raise ValueError("不支持的资源地址")


def check_public_url(url: str) -> None:
    check_web_url(url)
    host = urlsplit(url).hostname
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("资源地址不是公网地址")


class CheckedRedirect(HTTPRedirectHandler):
    def __init__(self, check: Callable[[str], None]):
        self.check = check

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, check: Callable[[str], None], *, limit: int = HTML_LIMIT) -> tuple[bytes, str, int, str]:
    # 微信静态 CDN（mmbiz.qpic.cn / res.wx.qq.com 等）在校园网常被调度至不可达 43.171.*，
    # 或在代理 Fake-IP 模式下被系统 DNS 解析到 198.18.0.0/15；优先通过白名单内严格验真的公网 IPv4 拉取。
    from .cdn_resolver import fetch_wechat_cdn_direct, is_wechat_static_cdn_url

    if is_wechat_static_cdn_url(url):
        if check is check_public_url:
            check_web_url(url)
        else:
            check(url)
        try:
            return fetch_wechat_cdn_direct(url, limit=limit, timeout=_TIMEOUT)
        except Exception:
            pass
    check(url)
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Editorial Review)",
            "Accept-Encoding": "identity",
            "Referer": "https://mp.weixin.qq.com/",
        },
    )
    with build_opener(CheckedRedirect(check)).open(request, timeout=_TIMEOUT) as response:
        length = response.headers.get("Content-Length")
        if length is not None and not 0 <= int(length) <= limit:
            raise ValueError("资源字节长度超限")
        data = response.read(limit + 1)
        if len(data) > limit or (length is not None and len(data) != int(length)):
            raise ValueError("资源字节长度不符")
        return data, response.headers.get_content_type(), response.status, response.geturl()


class SourceAdapter(ABC):
    @abstractmethod
    def can_handle(self, source: str) -> bool: ...

    @abstractmethod
    def ingest(self, source: str, out_dir: str | Path, **kwargs: Any) -> SnapshotBundle: ...


class AssetStore:
    """在内存中使用原地址，落盘用散列定位并共享相同请求的结果。"""

    _extensions = {
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/gif": "gif",
        "image/webp": "webp",
        "image/svg+xml": "svg",
        "image/bmp": "bmp",
        "image/x-ms-bmp": "bmp",
        "image/x-icon": "ico",
        "image/vnd.microsoft.icon": "ico",
        "image/avif": "avif",
        "text/css": "css",
        "font/woff": "woff",
        "font/woff2": "woff2",
        "font/ttf": "ttf",
        "font/otf": "otf",
        "application/font-woff": "woff",
        "application/font-woff2": "woff2",
        "application/x-font-woff": "woff",
        "application/x-font-ttf": "ttf",
        "application/font-sfnt": "ttf",
    }

    def __init__(self, out_dir: str | Path):
        self.root = Path(out_dir)

    @staticmethod
    def _sniff_font_mime(data: bytes) -> str | None:
        if len(data) < 4:
            return None
        head = data[:4]
        if head == b"wOF2":
            return "font/woff2"
        if head == b"wOFF":
            return "font/woff"
        if head in (b"\x00\x01\x00\x00", b"true"):
            return "font/ttf"
        if head == b"OTTO":
            return "font/otf"
        return None

    def persist(self, ref: AssetRef, data: bytes, mime: str, secrets: Iterable[str] = ()) -> AssetRef:
        mime = mime.strip().lower()
        if mime == "image/jpg":
            mime = "image/jpeg"
        if ref.kind == "font" and mime in {"application/octet-stream", "binary/octet-stream", ""}:
            sniffed = self._sniff_font_mime(data)
            if sniffed:
                mime = sniffed
        ext = self._extensions.get(mime)
        if not ext or not data or len(data) > ASSET_LIMIT:
            raise ValueError("未知或异常的资源类型")
        if ref.kind == "stylesheet" and mime != "text/css":
            raise ValueError("样式表类型不匹配")
        if ref.kind == "font" and ext not in {"woff", "woff2", "ttf", "otf"}:
            raise ValueError("字体类型不匹配")
        if ref.kind in {"image", "cover", "icon", "svg_external"} and not mime.startswith("image/"):
            raise ValueError("图片类型不匹配")
        if mime == "image/svg+xml":
            import warnings

            from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

            markup = scrub_text(data.decode("utf-8-sig"), secrets)
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
                svg = BeautifulSoup(markup, "html.parser").find()
            if svg is None or svg.name != "svg":
                raise ValueError("SVG根元素无效")
            data = markup.encode()
        elif mime.startswith("image/"):
            from io import BytesIO

            from PIL import Image

            with Image.open(BytesIO(data)) as image:
                actual = Image.MIME.get(image.format)
                if actual != mime and {actual, mime} != {"image/x-icon", "image/vnd.microsoft.icon"}:
                    raise ValueError("图片字节与MIME不匹配")
                ref.width, ref.height = image.size
                image.verify()
        elif mime == "text/css":
            stylesheet = data.decode("utf-8-sig")
            if stylesheet.lstrip().startswith("<"):
                raise ValueError("样式表响应是HTML")
            data = scrub_text(stylesheet, secrets).encode()
        path = Path("assets") / f"{ref.url_hash[:16]}.{ext}"
        write_private(self.root / path, data)
        ref.local_path = path.as_posix()
        ref.sha256, ref.mime_type, ref.byte_size = digest(data), mime, len(data)
        ref.status = "downloaded"
        return ref

    def collect(
        self,
        references: Iterable[tuple[str, str] | tuple[str, str, str]],
        *,
        download: bool = True,
        secrets: Iterable[str] = (),
        local_root: Path | None = None,
    ) -> list[AssetRef]:
        groups: dict[str, tuple[str, AssetRef]] = {}
        scope_priority = {"article": 3, "cover": 2, "shell": 1}

        def register(items: Iterable[tuple[str, str] | tuple[str, str, str]]) -> list[tuple[str, AssetRef]]:
            new: list[tuple[str, AssetRef]] = []
            for entry in items:
                if len(entry) == 3:
                    url, kind, scope = entry
                else:
                    url, kind = entry
                    scope = "cover" if kind == "cover" else None
                if not url:
                    continue
                key = digest(url.encode())
                if key in groups:
                    existing = groups[key][1]
                    existing.occurrence_count += 1
                    if scope and scope_priority.get(scope, 0) > scope_priority.get(existing.extra.get("scope", ""), 0):
                        existing.extra["scope"] = scope
                    continue
                try:
                    display = safe_url(url) if not url.startswith("data:") else "data:[embedded]"
                except ValueError:
                    display = "[invalid URL]"
                extra = {"scope": scope} if scope else {}
                ref = AssetRef(f"a{key[:16]}", kind, scrub_text(display, secrets), key, extra=extra)
                groups[key] = (url, ref)
                new.append((url, ref))
            return new

        pending = register(references)
        import threading

        host_lock = threading.Lock()
        host_failures: dict[str, int] = {}
        host_successes: dict[str, int] = {}
        host_tripped: dict[str, str] = {}

        def download_one(item: tuple[str, AssetRef]) -> list[tuple[str, str]]:
            from base64 import b64decode
            from mimetypes import guess_type
            from urllib.parse import unquote_to_bytes

            url, ref = item
            host = (urlsplit(url).hostname or "").lower()
            if host:
                with host_lock:
                    tripped_err = host_tripped.get(host)
                if tripped_err:
                    ref.status = "failed"
                    ref.extra["error_type"] = "HostCircuitOpen"
                    ref.extra["root_error"] = tripped_err
                    return []
            attempts = 2 if ref.kind in {"stylesheet", "image", "cover"} else 1
            last_exc: Exception | None = None
            fetched: tuple[bytes, str, str] | None = None
            for attempt in range(attempts):
                try:
                    parts = urlsplit(url)
                    final_url = url
                    if parts.scheme == "data":
                        header, payload = url[5:].split(",", 1)
                        data = (
                            b64decode(payload, validate=True)
                            if header.endswith(";base64")
                            else unquote_to_bytes(payload)
                        )
                        mime = header.split(";", 1)[0]
                    elif parts.scheme in {"http", "https"}:
                        data, mime, _, final_url = fetch(url, check_public_url, limit=ASSET_LIMIT)
                    elif local_root is not None and not parts.scheme and not parts.netloc:
                        path = (local_root / unquote(parts.path)).resolve()
                        if not path.is_relative_to(local_root) or path.stat().st_size > ASSET_LIMIT:
                            raise ValueError("本地资源超出范围")
                        data, mime = path.read_bytes(), guess_type(path.name)[0] or ""
                    else:
                        return []
                    fetched = (data, mime, final_url)
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt + 1 < attempts and isinstance(exc, OSError):
                        continue
                    break
            if fetched is not None:
                data, mime, final_url = fetched
                if host:
                    with host_lock:
                        host_successes[host] = host_successes.get(host, 0) + 1
                        host_failures[host] = 0
                try:
                    self.persist(ref, data, mime, set(secrets) | url_secrets(url) | url_secrets(final_url))
                    if mime == "text/css":
                        ref.extra["base_url"] = scrub_text(safe_url(final_url), secrets)
                        css_scope = ref.extra.get("scope") or "shell"
                        return css_references(data.decode("utf-8-sig"), final_url, scope=css_scope)
                    return []
                except Exception as exc:
                    last_exc = exc
            # 仅当某域名全程零成功且连续失败达阈值时熔断（防止偶发抖动误伤可达的样式表 CDN）。
            ref.status = "failed"
            ref.extra["error_type"] = type(last_exc).__name__ if last_exc else "UnknownError"
            if host and isinstance(last_exc, OSError):
                with host_lock:
                    if host_successes.get(host, 0) == 0:
                        count = host_failures.get(host, 0) + 1
                        host_failures[host] = count
                        if count >= _HOST_FAIL_THRESHOLD and host not in host_tripped:
                            host_tripped[host] = type(last_exc).__name__
            return []

        if download:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for _ in range(5):
                    if not pending:
                        break
                    dependencies = [item for result in pool.map(download_one, pending) for item in result]
                    # 防止外部样式表的循环导入或依赖过大拖垮采集。
                    pending = register(dependencies[:256])
        return [ref for _, ref in groups.values()]
