"""微信公众号采集与静态字段解读。"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..models import SnapshotBundle
from ..redaction import sanitize_wechat_html
from .base import (
    HTML_LIMIT,
    AssetStore,
    SourceAdapter,
    check_web_url,
    css_references,
    fetch,
    new_bundle,
    save_bundle,
    save_payload,
    scrub_text,
    text_secrets,
    url_secrets,
)

WECHAT = frozenset({"mp.weixin.qq.com"})
_MISSING = object()
_STRING = r"""(?:"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|`(?:\\[\s\S]|[^`\\])*`)"""
_TOKEN = re.compile(rf"""(?P<comment>//[^\r\n]*|/\*[\s\S]*?\*/)|{_STRING}|[$\w]+|\|\||[^\s]""")
_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|.)", re.S)
_CLOSE = {"{": "}", "[": "]", "(": ")"}
_COVER_FIELDS = {"msg_cdn_url", "cdn_url", "cdn_url_1_1", "cdn_url_235_1", "cdn_url_16_9"}


def _unquote(token: str) -> str:
    def decode(match: re.Match[str]) -> str:
        if match[1] or match[2]:
            return chr(int(match[1] or match[2], 16))
        char = match[0][-1]
        return {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "\n": ""}.get(char, char)

    return _ESCAPE.sub(decode, token[1:-1]).encode("utf-16", errors="surrogatepass").decode("utf-16", errors="replace")


def _tokens(script: str) -> list[str]:
    return [m[0] for m in _TOKEN.finditer(script) if m.lastgroup != "comment"]


def _chunks(tokens: list[str], start: int = 0) -> Iterator[list[str]]:
    # 括号内的逗号属于嵌套对象，避免把付费简介等字段读成稿件字段。
    stack: list[str] = []
    for i in range(start, len(tokens)):
        token = tokens[i]
        if token in _CLOSE:
            stack.append(_CLOSE[token])
        elif stack and token == stack[-1]:
            stack.pop()
        elif not stack and token in {",", ";", "}", "]", ")"}:
            if i > start:
                yield tokens[start:i]
            if token in {"}", "]", ")"}:
                return
            start = i + 1
    if start < len(tokens):
        yield tokens[start:]


def _literal(tokens: list[str], depth: int = 0) -> Any:
    if not tokens or depth > 20:
        return _MISSING
    first, last = tokens[0], tokens[-1]
    if first.startswith(('"', "'")):
        if tokens[1:] == [".", "length", ">", "0", "?", "1", ":", "0"]:
            return int(bool(_unquote(first)))
        if tokens[1:] == [".", "htmlDecode", "(", ")"]:
            return html.unescape(_unquote(first))
        # 微信模板常见 `'标题'.html(false)` 与 `'0' * 1` / `'' * 1 || 0` 写法
        if len(tokens) == 6 and tokens[1:4] == [".", "html", "("] and tokens[5] == ")":
            return html.unescape(_unquote(first))
        if tokens[1:] == ["*", "1"]:
            raw_val = _unquote(first).strip()
            if not raw_val:
                return 0
            if re.fullmatch(r"-?\d+(?:\.\d+)?", raw_val):
                return float(raw_val) if "." in raw_val else int(raw_val)
            return _MISSING
        if len(tokens) == 5 and tokens[1:] == ["?", "1", ":", "0"]:
            return 1 if _unquote(first) else 0
    if tokens[:4] == ["JSON", ".", "parse", "("] and last == ")":
        value = _literal(tokens[4:-1], depth + 1)
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return _MISSING
    if first == "{" and last == "}":
        return _object(tokens, None, depth + 1)
    if first == "[" and last == "]":
        return [value for chunk in _chunks(tokens[1:-1]) if (value := _literal(chunk, depth + 1)) is not _MISSING]
    if len(tokens) == 1:
        if first[0] in "'\"":
            return _unquote(first)
        if first in {"true", "false", "null", "undefined"}:
            return {"true": True, "false": False, "null": None, "undefined": None}[first]
    joined = "".join(tokens)
    if re.fullmatch(r"-?\d+(?:\.\d+)?", joined):
        return float(joined) if "." in joined else int(joined)
    if (
        len(tokens) >= 4
        and tokens[1] == "("
        and last == ")"
        and first
        in {
            "htmlDecode",
            "JsDecode",
            "decodeURIComponent",
            "Number",
            "parseInt",
            "String",
        }
    ):
        value = _literal(next(_chunks(tokens[2:-1]), []), depth + 1)
        if value is _MISSING:
            return _MISSING
        try:
            if first in {"htmlDecode", "JsDecode"}:
                return html.unescape(str(value))
            if first == "decodeURIComponent":
                return unquote(str(value))
            if first == "String":
                return str(value)
            return int(value or 0)
        except (ValueError, TypeError, OverflowError):
            return _MISSING
    if "||" in tokens:
        i = tokens.index("||")
        value = _literal(tokens[:i], depth + 1)
        if value is not _MISSING:
            return value or _literal(tokens[i + 1 :], depth + 1)
    return _MISSING


def _object(tokens: list[str], keys: set[str] | None, depth: int = 0) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for chunk in _chunks(tokens, 1):
        if len(chunk) < 3 or chunk[1] != ":":
            continue
        key = _unquote(chunk[0]) if chunk[0][0] in "'\"" else chunk[0]
        if keys is None or key in keys:
            value = _literal(chunk[2:], depth + 1)
            if value is not _MISSING:
                fields[key] = value
    return fields


def static_fields(
    soup: BeautifulSoup,
    assignments: set[str],
    object_name: str,
    fields: set[str],
    *,
    dotted_fields: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    variables: dict[str, Any] = {}
    obj: dict[str, Any] = {}
    markers = re.compile(r"\b(?:" + "|".join(sorted(assignments | {object_name})) + r")\s*(?:=|\.)")
    for tag in soup.find_all("script"):
        script = tag.string or ""
        if not markers.search(script):
            continue
        tokens = _tokens(script)
        for i, token in enumerate(tokens[:-2]):
            if (
                dotted_fields
                and token == object_name
                and tokens[i + 1] == "."
                and tokens[i + 2] in fields
                and tokens[i + 3 : i + 4] == ["="]
            ):
                value = _literal(next(_chunks(tokens, i + 4), []))
                if value is not _MISSING:
                    obj[tokens[i + 2]] = value
                continue
            if token not in assignments and token != object_name:
                continue
            if tokens[i + 1] != "=" or (i and tokens[i - 1] not in {"var", "let", "const", ".", ";", "}", "{"}):
                continue
            start = i + 2
            if token == object_name and tokens[start] == "{":
                obj.update(_object(tokens[start:], fields))
            elif token in assignments:
                value = _literal(next(_chunks(tokens, start), []))
                if value is not _MISSING:
                    variables.setdefault(token, value)
    return variables, obj


def metadata_tag(soup: BeautifulSoup, name: str) -> str | None:
    tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
    return str(tag.get("content", "")) if tag else None


def resource_url(url: str, base_url: str = "") -> str:
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    resolved = urljoin(base_url, url)
    # 微信旧版头像/正文图偶见明文 http://mmbiz.qpic.cn 或 http://wx.qlogo.cn，统一升级 HTTPS 以支持 TLS 验真拉取
    if resolved.startswith(
        (
            "http://mmbiz.qpic.cn/",
            "http://mmecoa.qpic.cn/",
            "http://res.wx.qq.com/",
            "http://wx.qlogo.cn/",
            "http://mmbiz.qlogo.cn/",
        )
    ):
        return "https://" + resolved[len("http://") :]
    return resolved


def html_references(soup: BeautifulSoup, base_url: str, *, wechat: bool) -> list[tuple[str, str, str]]:
    refs: list[tuple[str, str, str]] = [
        (resource_url(str(tag["href"]), base_url), "stylesheet", "shell")
        for tag in soup.select("link[rel~=stylesheet][href]")
    ]
    root = soup.select_one("#js_content") if wechat else soup.body or soup
    root_nodes: set[int] = set()
    if root is not None:
        root_nodes = {id(root), *(id(n) for n in root.find_all(True))}
    for node in soup.select("style, [style]"):
        css = node.string if node.name == "style" else node.get("style")
        if isinstance(css, str):
            node_scope = "article" if (node.name != "style" and id(node) in root_nodes) else "shell"
            for item in css_references(css, base_url, scope=node_scope):
                refs.append((item[0], item[1], item[2] if len(item) == 3 else node_scope))
    if root is not None:
        for tag in root.select("img, svg image"):
            urls = [tag.get(name) for name in ("data-src", "src", "href", "xlink:href")]
            refs.extend((resource_url(str(url), base_url), "image", "article") for url in dict.fromkeys(urls) if url)
    if wechat:
        js, obj = static_fields(soup, _COVER_FIELDS, "cgiDataNew", _COVER_FIELDS)
        urls = [*js.values(), *obj.values(), metadata_tag(soup, "og:image")]
        refs.extend(
            (resource_url(url, base_url), "cover", "cover")
            for url in dict.fromkeys(value for value in urls if isinstance(value, str) and value)
        )
    return refs


class VerificationRequired(ValueError):
    """验证码为采集的终止状态。"""


def _check_wechat(url: str) -> None:
    if "wappoc_appmsgcaptcha" in unquote(url).lower():
        raise VerificationRequired
    check_web_url(url, WECHAT)


def _page_status(markup: str, soup: BeautifulSoup) -> str:
    if soup.select_one("#js_content") is not None:
        return "ok"
    if "wappoc_appmsgcaptcha" in markup.lower() or "环境异常" in soup.get_text(" ", strip=True):
        return "verification_required"
    if re.search(r"(?:预览|链接).{0,12}(?:过期|失效)", soup.get_text(" ", strip=True)):
        return "expired"
    return "error"


class WeChatMPAdapter(SourceAdapter):
    def can_handle(self, source: str) -> bool:
        parts = urlsplit(source)
        return (
            parts.scheme in {"http", "https"}
            and parts.hostname in WECHAT
            and (parts.path == "/s" or parts.path.startswith("/s/") or "wappoc_appmsgcaptcha" in parts.path)
        )

    def ingest_from_html(
        self,
        html_path: str | Path,
        out_dir: str | Path,
        *,
        source: str | None = None,
        download_assets: bool = True,
        source_kind_hint: str | None = None,
    ) -> SnapshotBundle:
        path = Path(html_path)
        return self.ingest(
            source or str(path),
            out_dir,
            from_html=str(path),
            download_assets=download_assets,
            source_kind_hint=source_kind_hint,
        )

    def ingest(
        self,
        source: str,
        out_dir: str | Path,
        *,
        download_assets: bool = True,
        from_html: str | None = None,
        source_kind_hint: str | None = None,
        **kwargs: Any,
    ) -> SnapshotBundle:
        online = self.can_handle(source)
        secret_values = url_secrets(source) if online else set()
        preview = source_kind_hint == "wechat_mp_preview" or bool(
            re.search(r"(?:[?&]tempkey=|[?&]is_temp_url=1)", source, re.I)
        )
        kind = "wechat_mp_preview" if preview else "wechat_mp_article"
        bundle = new_bundle(source, kind, out_dir)
        try:
            if from_html is not None:
                path = Path(from_html).resolve()
                raw = path.read_bytes()
                final_url = source if online else "https://mp.weixin.qq.com/"
            else:
                path = None
                raw, _, bundle.http_status, final_url = fetch(source, _check_wechat)
            markup = raw.decode("utf-8-sig", errors="replace")
            soup = BeautifulSoup(markup, "html.parser")
            bundle.status = _page_status(markup, soup)
            if bundle.status != "ok":
                return save_bundle(bundle)
            variables, _ = static_fields(soup, {"is_temp_url"}, "cgiDataNew", set())
            if preview or variables.get("is_temp_url") not in (None, "", 0, "0", False):
                bundle.source_kind = "wechat_mp_preview"
                bundle.source_ref = new_bundle(source, bundle.source_kind, out_dir).source_ref
            secrets = secret_values | url_secrets(final_url) | text_secrets(markup)
            sanitized, _ = sanitize_wechat_html(markup)
            sanitized = scrub_text(sanitized, secrets)
            save_payload(bundle, "raw_sanitized.html", raw, sanitized.encode())
            refs = html_references(soup, final_url, wechat=True)
            bundle.extra["base_url"] = scrub_text(final_url.split("?", 1)[0], secrets)
            bundle.assets = AssetStore(bundle.snapshot_dir).collect(
                refs,
                download=download_assets,
                secrets=secrets,
                local_root=path.parent if path else None,
            )
        except VerificationRequired:
            bundle.status = "verification_required"
        except HTTPError as exc:
            bundle.status = "expired" if exc.code == 410 else "error"
            bundle.http_status = exc.code
            try:
                markup = exc.read(HTML_LIMIT).decode("utf-8", errors="replace")
                status = _page_status(markup, BeautifulSoup(markup, "html.parser"))
                if status in {"verification_required", "expired"}:
                    bundle.status = status
            except OSError:
                pass
            finally:
                exc.close()
        except (OSError, ValueError) as exc:
            bundle.status = "error"
            bundle.error_message = type(exc).__name__
        return save_bundle(bundle)
