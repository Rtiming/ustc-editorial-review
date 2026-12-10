"""微信静态资源 CDN（mmbiz.qpic.cn / res.wx.qq.com 等）可达 IPv4 解析与直连拉取。

在校园网等出口环境下，本地默认 DNS 常将 mmbiz.qpic.cn、res.wx.qq.com 调度至不可达的
43.171.0.0/16 网段，或经本机代理并发回源时触发 TLS 断连，导致正文图片与官方样式表
无法落盘。本模块采用 CDN 图片固定（pin）思路：
1. 仅限白名单静态资源域名（绝不用于文章 HTML 抓取或绕过人机验证）；
2. 通过系统解析器与公开 DoH（带国内运营商 ECS）收集候选公网 IPv4；
3. 对每个候选地址执行严格 TLS 证书与主机名校验（ssl.create_default_context）；
4. 选中最低延迟的已验 IPv4，通过标准库 http.client 直连拉取静态资产，不修改系统 hosts。
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

WECHAT_STATIC_CDN_HOSTS = frozenset(
    {
        "mmbiz.qpic.cn",
        "mmecoa.qpic.cn",
        "res.wx.qq.com",
        "wx.qlogo.cn",
        "mmbiz.qlogo.cn",
    }
)

# 校园网实测已知黑洞网段，优先排后/过滤（仍以实际 TLS 握手结果为准）
_KNOWN_BAD_NETWORKS = (ipaddress.IPv4Network("43.171.0.0/16"),)

# 公开 DoH + 代表性国内运营商 ECS 子网，用于绕开单点错误调度取得就近官方 CDN 节点
_DOH_ENDPOINTS = (
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=101.80.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=114.96.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=123.125.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=223.104.1.0/24",
    "https://doh.pub/resolve?name={host}&type=1&edns_client_subnet=114.96.1.0/24",
)

_CACHE_LOCK = threading.Lock()
_VERIFIED_IP_CACHE: dict[str, tuple[float, list[str]]] = {}
_CACHE_TTL_SECONDS = 900.0


def is_wechat_static_cdn_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and (parts.hostname or "").lower() in WECHAT_STATIC_CDN_HOSTS


def _is_usable_public_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    if not addr.is_global:
        return False
    return not any(addr in net for net in _KNOWN_BAD_NETWORKS)


def _query_doh_ips(url: str, timeout: float = 4.0) -> list[str]:
    try:
        req = Request(url, headers={"Accept": "application/dns-json", "User-Agent": "EditorialReview/2.0"})
        with urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
        return [
            str(ans["data"])
            for ans in payload.get("Answer", [])
            if ans.get("type") == 1 and isinstance(ans.get("data"), str)
        ]
    except Exception:
        return []


def _probe_tls_ip(host: str, ip: str, timeout: float = 3.5) -> tuple[float, str] | None:
    """对候选 IPv4 做严格 SNI 与证书主机名校验，确保确实是官方 CDN 节点。"""
    ctx = ssl.create_default_context()
    t0 = time.monotonic()
    try:
        with socket.create_connection((ip, 443), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host):
                return (time.monotonic() - t0, ip)
    except Exception:
        return None


def resolve_verified_cdn_ips(host: str, *, force_refresh: bool = False) -> list[str]:
    """返回针对指定微信静态 CDN 域名经过严格 TLS 验证的可达公网 IPv4 列表（按延迟升序）。"""
    host = host.lower().strip()
    if host not in WECHAT_STATIC_CDN_HOSTS:
        return []

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _VERIFIED_IP_CACHE.get(host)
        if not force_refresh and cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
            return list(cached[1])

    candidates: set[str] = set()
    try:
        for info in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM):
            ip = info[4][0]
            if _is_usable_public_ipv4(ip):
                candidates.add(ip)
    except OSError:
        pass

    # 若系统解析结果少于 2 个（例如只返回了被过滤的 43.171.*），并行向 DoH 收集国内官方节点
    if len(candidates) < 2:
        doh_urls = [tpl.format(host=host) for tpl in _DOH_ENDPOINTS]
        with ThreadPoolExecutor(max_workers=len(doh_urls)) as pool:
            for ips in pool.map(_query_doh_ips, doh_urls):
                for ip in ips:
                    if _is_usable_public_ipv4(ip):
                        candidates.add(ip)

    verified: list[tuple[float, str]] = []
    if candidates:
        # 限制并发探测数量，控制单次开销在 1–3 秒内
        probe_list = sorted(candidates)[:12]
        with ThreadPoolExecutor(max_workers=min(6, len(probe_list))) as pool:
            futures = [pool.submit(_probe_tls_ip, host, ip) for ip in probe_list]
            for fut in futures:
                res = fut.result()
                if res is not None:
                    verified.append(res)

    verified.sort(key=lambda item: item[0])
    result = [ip for _, ip in verified[:4]]
    with _CACHE_LOCK:
        _VERIFIED_IP_CACHE[host] = (time.monotonic(), result)
    return list(result)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连向已验 IPv4，但 TLS SNI 与证书校验严格绑定原始 CDN 域名。"""

    def __init__(self, target_ip: str, sni_host: str, *, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(sni_host, port=443, timeout=timeout, context=context)
        self._target_ip = target_ip
        self._sni_host = sni_host

    def connect(self) -> None:
        raw = socket.create_connection((self._target_ip, 443), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self._sni_host)


def fetch_wechat_cdn_direct(
    url: str,
    *,
    limit: int,
    timeout: float = 10.0,
) -> tuple[bytes, str, int, str]:
    """直连经过 TLS 验证的官方微信静态 CDN IPv4 拉取图片或样式表。"""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host not in WECHAT_STATIC_CDN_HOSTS:
        raise ValueError("非微信静态 CDN 域名")

    ips = resolve_verified_cdn_ips(host)
    if not ips:
        raise OSError(f"未找到可达的 {host} CDN IPv4 节点")

    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"

    headers = {
        "Host": host,
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.50"
        ),
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Referer": "https://mp.weixin.qq.com/",
        "Connection": "close",
    }

    ctx = ssl.create_default_context()
    last_exc: Exception | None = None
    for ip in ips:
        conn: _PinnedHTTPSConnection | None = None
        try:
            conn = _PinnedHTTPSConnection(ip, host, timeout=timeout, context=ctx)
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            if status >= 400:
                resp.read(4096)
                raise OSError(f"HTTP {status} from {host}")
            content_length = resp.getheader("Content-Length")
            if content_length is not None and not 0 <= int(content_length) <= limit:
                raise ValueError("资源字节长度超限")
            data = resp.read(limit + 1)
            if len(data) > limit or (content_length is not None and len(data) != int(content_length)):
                raise ValueError("资源字节长度不符")
            content_type = (
                (resp.getheader("Content-Type") or "application/octet-stream").split(";", 1)[0].strip().lower()
            )
            final_url = f"https://{host}{path}"
            return data, content_type, status, final_url
        except Exception as exc:
            last_exc = exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    raise last_exc or OSError(f"拉取 {host} 静态资源失败")
