"""微信静态资源 CDN（mmbiz.qpic.cn / res.wx.qq.com 等）可达 IPv4 解析与直连拉取。

在校园网等出口环境下，本地默认 DNS 常将 mmbiz.qpic.cn、res.wx.qq.com 调度至不可达的
43.171.0.0/16 网段；同时本机透明代理（TUN）若开启 TLS SNI 嗅探并覆写目标地址，会把
已固定好的直连 IPv4 再次改写回域名并用失效 DNS 重解析，导致所有正文图片与官方样式表
无法落盘。本模块采用两阶段严格验真的 CDN 固定（pin）拉取：
1. 仅限白名单静态资源域名（绝不用于文章 HTML 抓取或绕过人机验证）；
2. 通过系统解析器与公开 DoH（带国内运营商 ECS）按来源轮询收集多样化公网 IPv4；
3. 第一阶段按标准 TLS SNI + 系统 CA 链 + 主机名校验探测；若全部超时（典型于 TUN SNI
   覆写），第二阶段在保留严格系统 CA 信任链与显式 RFC 6125 SAN 主机名核验的前提下，
   以无 SNI 方式连接已验 IPv4，避免透明代理把目标地址改写回黑洞网段；
4. 选中最低延迟的已验节点，通过标准库 http.client 直连拉取静态资产，不修改系统 hosts。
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
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit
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

# 仅限白名单内官方 CNAME 到 *.qpic.cn 集群的 qlogo 域名，在无 SNI 回退时允许匹配其默认官方证书 SAN
_NO_SNI_EQUIVALENT_CERT_HOSTS: dict[str, tuple[str, ...]] = {
    "mmbiz.qlogo.cn": ("mmbiz.qlogo.cn", "mmbiz.qpic.cn"),
    "wx.qlogo.cn": ("wx.qlogo.cn", "mmbiz.qpic.cn"),
}

# 校园网实测已知黑洞网段，优先排后/过滤（仍以实际 TLS 握手结果为准）
_KNOWN_BAD_NETWORKS = (ipaddress.IPv4Network("43.171.0.0/16"),)

# 公开 DoH + 代表性国内运营商 ECS 子网，用于绕开单点错误调度取得就近官方 CDN 节点
_DOH_ENDPOINTS = (
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=114.96.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=101.80.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=123.125.1.0/24",
    "https://dns.alidns.com/resolve?name={host}&type=1&edns_client_subnet=223.104.1.0/24",
    "https://doh.pub/resolve?name={host}&type=1&edns_client_subnet=114.96.1.0/24",
)


@dataclass(frozen=True)
class _VerifiedEndpoint:
    ip: str
    use_sni: bool = True


_CACHE_LOCK = threading.Lock()
_HOST_LOCKS: dict[str, threading.Lock] = {}
_VERIFIED_ENDPOINT_CACHE: dict[str, tuple[float, list[_VerifiedEndpoint]]] = {}
_CACHE_TTL_SECONDS = 900.0
# 探测全部失败时仅短缓存，避免离线时重复探测拖慢单次审稿，也不在常驻 MCP 里长期毒化缓存
_EMPTY_CACHE_TTL_SECONDS = 15.0
_MAX_REDIRECTS = 3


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


def _dnsname_matches(pattern: str, hostname: str) -> bool:
    """按 RFC 6125 规则校验单标签最左通配符或精确 DNS 匹配。"""
    pat = pattern.strip().rstrip(".").lower()
    host = hostname.strip().rstrip(".").lower()
    if not pat or not host:
        return False
    if pat == host:
        return True
    if pat.startswith("*.") and pat.count("*") == 1:
        suffix = pat[2:]
        # 通配符只允许匹配单个左侧标签，且后缀至少含两段（防止 *.cn 等过宽匹配）
        if "." not in suffix or not host.endswith("." + suffix):
            return False
        prefix = host[: -(len(suffix) + 1)]
        return bool(prefix) and "." not in prefix
    return False


def _cert_matches_hostname(cert: dict[str, Any] | None, hostname: str) -> bool:
    """校验系统 CA 已验真证书的 SAN（无 SAN 时回退 CN）是否覆盖目标主机名。"""
    if not cert:
        return False
    san_dns = [value for kind, value in cert.get("subjectAltName", ()) if kind == "DNS" and isinstance(value, str)]
    if san_dns:
        return any(_dnsname_matches(pattern, hostname) for pattern in san_dns)
    for rdn in cert.get("subject", ()):
        for key, value in rdn:
            if key == "commonName" and isinstance(value, str) and _dnsname_matches(value, hostname):
                return True
    return False


def _verify_no_sni_cert(cert: dict[str, Any] | None, host: str) -> None:
    allowed_hosts = _NO_SNI_EQUIVALENT_CERT_HOSTS.get(host, (host,))
    if not any(_cert_matches_hostname(cert, expected) for expected in allowed_hosts):
        raise ssl.SSLCertVerificationError(f"证书 SAN 未覆盖目标微信 CDN 域名 {host}")


def _make_ssl_context(*, use_sni: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.verify_mode = ssl.CERT_REQUIRED
    # OpenSSL 要求 server_hostname=None 时关闭内置 check_hostname，主机名校验由 _verify_no_sni_cert 显式执行
    ctx.check_hostname = use_sni
    return ctx


def _select_diverse_candidates(buckets: list[list[str]], *, limit: int = 12) -> list[str]:
    """按来源桶轮询挑选候选 IPv4，避免按字符串排序把某一家运营商节点全部挤出探测窗口。"""
    selected: list[str] = []
    seen: set[str] = set()
    indices = [0] * len(buckets)
    while len(selected) < limit:
        progressed = False
        for idx, bucket in enumerate(buckets):
            while indices[idx] < len(bucket):
                ip = bucket[indices[idx]]
                indices[idx] += 1
                if ip not in seen:
                    seen.add(ip)
                    selected.append(ip)
                    progressed = True
                    break
            if len(selected) >= limit:
                break
        if not progressed:
            break
    return selected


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


def _collect_system_ips(host: str) -> list[str]:
    ips: list[str] = []
    seen: set[str] = set()
    try:
        for info in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM):
            ip = info[4][0]
            if ip not in seen and _is_usable_public_ipv4(ip):
                seen.add(ip)
                ips.append(ip)
    except OSError:
        pass
    return ips


def _collect_doh_ip_buckets(host: str) -> list[list[str]]:
    doh_urls = [tpl.format(host=host) for tpl in _DOH_ENDPOINTS]
    buckets: list[list[str]] = []
    with ThreadPoolExecutor(max_workers=len(doh_urls)) as pool:
        for ips in pool.map(_query_doh_ips, doh_urls):
            usable = [ip for ip in ips if _is_usable_public_ipv4(ip)]
            if usable:
                buckets.append(usable)
    return buckets


def _probe_tls_ip(
    host: str, ip: str, timeout: float = 2.5, *, use_sni: bool = True
) -> tuple[float, _VerifiedEndpoint] | None:
    """对候选 IPv4 做严格 CA 信任链与主机名校验，确保确实是官方 CDN 节点。"""
    ctx = _make_ssl_context(use_sni=use_sni)
    t0 = time.monotonic()
    try:
        with socket.create_connection((ip, 443), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host if use_sni else None) as tls:
                if not use_sni:
                    _verify_no_sni_cert(tls.getpeercert(), host)
                return (time.monotonic() - t0, _VerifiedEndpoint(ip=ip, use_sni=use_sni))
    except Exception:
        return None


def _probe_candidates(
    host: str, candidates: list[str], *, use_sni: bool, timeout: float = 2.5
) -> list[_VerifiedEndpoint]:
    if not candidates:
        return []
    verified: list[tuple[float, _VerifiedEndpoint]] = []
    # 单批并发探测，确保 SNI 全部超时时单轮回退控制在 2.5 秒以内
    with ThreadPoolExecutor(max_workers=min(12, len(candidates))) as pool:
        futures = [pool.submit(_probe_tls_ip, host, ip, timeout, use_sni=use_sni) for ip in candidates]
        for fut in futures:
            res = fut.result()
            if res is not None:
                verified.append(res)
    verified.sort(key=lambda item: item[0])
    return [ep for _, ep in verified[:4]]


def _get_host_lock(host: str) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _HOST_LOCKS.get(host)
        if lock is None:
            lock = threading.Lock()
            _HOST_LOCKS[host] = lock
        return lock


def _resolve_verified_cdn_endpoints(host: str, *, force_refresh: bool = False) -> list[_VerifiedEndpoint]:
    """返回针对指定微信静态 CDN 域名经过严格 TLS 验证的可达节点（按延迟升序）。"""
    host = host.lower().strip()
    if host not in WECHAT_STATIC_CDN_HOSTS:
        return []

    def _read_cache() -> list[_VerifiedEndpoint] | None:
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _VERIFIED_ENDPOINT_CACHE.get(host)
            if not cached:
                return None
            ttl = _CACHE_TTL_SECONDS if cached[1] else _EMPTY_CACHE_TTL_SECONDS
            if (now - cached[0]) < ttl:
                return list(cached[1])
        return None

    if not force_refresh:
        cached_val = _read_cache()
        if cached_val is not None:
            return cached_val

    # 按域名串行化冷启动解析，防止 AssetStore 多线程并发同时触发数十路 DoH + TLS 探测风暴
    with _get_host_lock(host):
        if not force_refresh:
            cached_val = _read_cache()
            if cached_val is not None:
                return cached_val

        system_ips = _collect_system_ips(host)
        result: list[_VerifiedEndpoint] = []

        # 快速路径：系统 DNS 给出了多个非黑洞公网地址时先直接用标准 SNI 验真，命中则免去外部 DoH 请求
        if len(system_ips) >= 2:
            result = _probe_candidates(host, system_ips[:6], use_sni=True)

        if not result:
            doh_buckets = _collect_doh_ip_buckets(host)
            buckets = ([system_ips] if system_ips else []) + doh_buckets
            probe_list = _select_diverse_candidates(buckets, limit=12)

            # 第一阶段：标准 SNI 探测（如果刚才已测过全部系统 IP 且未再发现新候选，避免重复等超时）
            sni_targets = [ip for ip in probe_list if not (len(system_ips) >= 2 and ip in system_ips[:6])]
            result = _probe_candidates(host, sni_targets, use_sni=True)

            # 第二阶段：标准 SNI 全部超时时（如本机 TUN 代理嗅探 SNI 覆写回黑洞 DNS），
            # 用严格 CA + SAN 主机名核验的无 SNI 方式连接 DoH 已解析的官方公网 IPv4
            if not result and probe_list:
                result = _probe_candidates(host, probe_list, use_sni=False)

        with _CACHE_LOCK:
            _VERIFIED_ENDPOINT_CACHE[host] = (time.monotonic(), list(result))
        return list(result)


def resolve_verified_cdn_ips(host: str, *, force_refresh: bool = False) -> list[str]:
    """返回针对指定微信静态 CDN 域名经过严格 TLS 验证的可达公网 IPv4 列表（按延迟升序）。"""
    return [ep.ip for ep in _resolve_verified_cdn_endpoints(host, force_refresh=force_refresh)]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连向已验 IPv4，并执行严格 CA 信任链与目标 CDN 域名证书校验。"""

    def __init__(
        self,
        target_ip: str,
        sni_host: str,
        *,
        use_sni: bool = True,
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        super().__init__(sni_host, port=443, timeout=timeout, context=context)
        self._target_ip = target_ip
        self._sni_host = sni_host
        self._use_sni = use_sni

    def connect(self) -> None:
        raw = socket.create_connection((self._target_ip, 443), self.timeout, self.source_address)
        try:
            tls = self._context.wrap_socket(raw, server_hostname=self._sni_host if self._use_sni else None)
            if not self._use_sni:
                _verify_no_sni_cert(tls.getpeercert(), self._sni_host)
            self.sock = tls
        except Exception:
            try:
                raw.close()
            except Exception:
                pass
            raise


def _fetch_once_pinned(
    url: str,
    *,
    limit: int,
    timeout: float,
    force_refresh: bool = False,
) -> tuple[bytes, str, int, str]:
    current_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        parts = urlsplit(current_url)
        host = (parts.hostname or "").lower()
        if host not in WECHAT_STATIC_CDN_HOSTS:
            raise ValueError("非微信静态 CDN 域名")

        endpoints = _resolve_verified_cdn_endpoints(host, force_refresh=force_refresh)
        if not endpoints:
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

        last_exc: Exception | None = None
        redirect_url: str | None = None
        for ep in endpoints:
            conn: _PinnedHTTPSConnection | None = None
            try:
                ctx = _make_ssl_context(use_sni=ep.use_sni)
                conn = _PinnedHTTPSConnection(ep.ip, host, use_sni=ep.use_sni, timeout=timeout, context=ctx)
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                status = resp.status
                if status in {301, 302, 303, 307, 308}:
                    location = resp.getheader("Location")
                    resp.read(4096)
                    if not location:
                        raise OSError(f"HTTP {status} 缺少跳转地址")
                    next_url = urljoin(f"https://{host}{path}", location.strip())
                    if not is_wechat_static_cdn_url(next_url):
                        raise OSError(f"跳转超出微信静态 CDN 白名单: {urlsplit(next_url).hostname}")
                    redirect_url = next_url
                    break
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

        if redirect_url is not None:
            current_url = redirect_url
            force_refresh = False
            continue
        raise last_exc or OSError(f"拉取 {host} 静态资源失败")

    raise OSError("微信静态资源重定向次数过多")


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

    with _CACHE_LOCK:
        had_cached = bool(_VERIFIED_ENDPOINT_CACHE.get(host, (0.0, []))[1])

    try:
        return _fetch_once_pinned(url, limit=limit, timeout=timeout, force_refresh=False)
    except OSError:
        # 网络环境切换（如开启/关闭代理或校园网出口波动）导致缓存节点失效时，自动刷新探测重试一次
        if had_cached:
            return _fetch_once_pinned(url, limit=limit, timeout=timeout, force_refresh=True)
        raise
