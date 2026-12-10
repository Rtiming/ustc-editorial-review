"""敏感参数与临时预览凭据全链路脱敏工具。

微信临时预览链接中的 tempkey、pass_ticket、sharer_shareinfo、uin 等短期凭据
既会出现在请求 URL，也会被微信服务端内嵌到页面 HTML 的 og:url、msg_link 与
var is_temp_url 中。所有落盘文件、日志、异常与报告输出前必须经过本模块处理。
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE_QUERY_KEYS = frozenset(
    {
        "tempkey",
        "pass_ticket",
        "key",
        "uin",
        "wxtoken",
        "appmsg_token",
        "sharer_shareinfo",
        "sharer_shareinfo_first",
        "exportkey",
        "sessionid",
        "token",
        "access_token",
    }
)

_QUERY_PARAM_RE = re.compile(
    r"(?i)((?:[?&]|&amp;|\\x26|\\u0026)(?:tempkey|pass_ticket|sharer_shareinfo_first|sharer_shareinfo|appmsg_token|exportkey|wxtoken|access_token|uin)\s*(?:=|%3D|\\x3d|\\u003d)\s*)([^&#\s\"'<>\\]+)"
)

_JS_TEMP_URL_RE = re.compile(r"""(\b(?:var\s+|window\.)?is_temp_url\s*=\s*)(["'])(?!\[REDACTED\])([^"']{8,})(\2)""")

_JS_SECRET_VAR_RE = re.compile(
    r"""(\b(?:var\s+|window\.)?(?:pass_ticket|appmsg_token|tempkey|exportkey)\s*[:=]\s*)(["'])(?!\[REDACTED\])([^"']{6,})(\2)"""
)

_REDACTED_MARKER = "[REDACTED]"


def redact_url(url: str) -> str:
    """对 URL 查询串中的敏感参数脱敏，保留域名、路径与非敏感结构键。"""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return redact_text(url)

    if not parts.query:
        return redact_text(url)

    redacted_pairs: list[tuple[str, str]] = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k.lower() in SENSITIVE_QUERY_KEYS and v:
            redacted_pairs.append((k, _REDACTED_MARKER))
        else:
            redacted_pairs.append((k, v))

    new_query = urlencode(redacted_pairs, safe="[]")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def redact_text(text: str) -> str:
    """对日志、错误文本或序列化报告中可能出现的敏感参数做兜底脱敏。"""
    if not text:
        return ""
    out = _QUERY_PARAM_RE.sub(rf"\1{_REDACTED_MARKER}", text)
    out = _JS_TEMP_URL_RE.sub(rf"\1\2{_REDACTED_MARKER}\4", out)
    out = _JS_SECRET_VAR_RE.sub(rf"\1\2{_REDACTED_MARKER}\4", out)
    return out


def sanitize_wechat_html(html: str) -> tuple[str, bool]:
    """脱敏微信页面 HTML 中的内嵌临时凭据，同时保持页面渲染和脚本结构可运行。

    之所以将 var is_temp_url 的值替换为 "[REDACTED]" 而不是空串，
    是为了让页面内判断 `Boolean(is_temp_url)` 仍识别其为临时预览页，
    同时彻底擦除真实的 tempkey 令牌。
    """
    if not html:
        return "", False

    # 处理 HTML 实体编码后的 &amp;tempkey=...
    entity_re = re.compile(
        r"(?i)((?:[?&]|&amp;)(?:tempkey|pass_ticket|sharer_shareinfo_first|sharer_shareinfo|appmsg_token|exportkey)=)([^&#\s\"'<>\\]+)"
    )
    sanitized, n1 = entity_re.subn(rf"\1{_REDACTED_MARKER}", html)
    sanitized, n2 = _JS_TEMP_URL_RE.subn(rf"\1\2{_REDACTED_MARKER}\4", sanitized)
    sanitized, n3 = _JS_SECRET_VAR_RE.subn(rf"\1\2{_REDACTED_MARKER}\4", sanitized)
    return sanitized, (n1 + n2 + n3) > 0


def build_source_ref(url_or_path: str, source_kind: str) -> str:
    """构造可写入台账与报告的稳定脱敏来源标识。"""
    if url_or_path.startswith(("http://", "https://")):
        redacted = redact_url(url_or_path)
        parts = urlsplit(redacted)
        biz = ""
        for k, v in parse_qsl(parts.query):
            if k == "__biz":
                biz = v
                break
        if "mp.weixin.qq.com" in parts.netloc and biz:
            short_hash = hashlib.sha256(url_or_path.encode("utf-8")).hexdigest()[:10]
            return f"wechat_mp://{biz}/{source_kind}#{short_hash}"
        return redacted
    return url_or_path


def find_secret_leaks(text: str, raw_secrets: list[str] | None = None) -> list[str]:
    """检测输出文本中是否残留真实敏感参数值，用于单测与发布前自检。"""
    leaks: list[str] = []
    if not text:
        return leaks

    for m in _QUERY_PARAM_RE.finditer(text):
        val = m.group(2)
        if val != _REDACTED_MARKER and not val.startswith("%5BREDACTED%5D"):
            leaks.append(f"query_param:{m.group(1)}{val[:8]}...")

    for m in _JS_TEMP_URL_RE.finditer(text):
        val = m.group(3)
        if val != _REDACTED_MARKER:
            leaks.append(f"js_is_temp_url:{val[:8]}...")

    for secret in raw_secrets or []:
        if secret and len(secret) >= 8 and secret in text:
            leaks.append(f"raw_secret_match:{secret[:6]}...")

    return leaks
