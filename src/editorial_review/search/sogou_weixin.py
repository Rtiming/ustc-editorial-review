"""搜狗微信搜索（weixin.sogou.com）低频合规兜底适配器。

严格红线：
1. 本地持久状态锁 + 最小请求间隔（默认 15s）+ 10 分钟结果缓存；
2. 命中反爬验证码页（antispider / seccode / 验证码）时立即停止，绝不重试、绝不打码、绝不切代理绕过，
   自动写入 15 分钟冷却期并明确回报 `verification_required`。
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urljoin
from urllib.request import HTTPCookieProcessor, Request, build_opener

from bs4 import BeautifulSoup

from ..ingest.base import write_private
from ..paths import resolve_state_dir
from .models import ChannelReport, SearchHit

_SOGOU_BASE = "https://weixin.sogou.com"
_TIME_RE = re.compile(r"timeConvert\(\s*['\"]?(\d{9,11})['\"]?\s*\)")
_MIN_INTERVAL_SEC = 15.0
_CACHE_TTL_SEC = 600.0
_COOLDOWN_SEC = 900.0


def parse_sogou_results_html(html: str, *, final_url: str = "", query: str = "") -> tuple[list[SearchHit], str]:
    """解析搜狗微信文章搜索页 HTML；若为反爬/验证页则明确返回 status='verification_required'。"""
    low_url = (final_url or "").lower()
    if "antispider" in low_url or "seccode" in html.lower() or ("验证码" in html and "news-list" not in html):
        return [], "verification_required"
    if not html.strip():
        return [], "verification_required"

    soup = BeautifulSoup(html, "html.parser")
    items = soup.select("ul.news-list > li")
    if not items:
        if "没有找到" in html or "未找到" in html or "no-sosuo" in html:
            return [], "ok"
        if "请输入验证码" in html or "访问过于频繁" in html:
            return [], "verification_required"
        return [], "ok"

    hits: list[SearchHit] = []
    for idx, li in enumerate(items):
        link_el = li.select_one("h3 a, .txt-box h3 a")
        if link_el is None:
            continue
        title = link_el.get_text(" ", strip=True)
        href = str(link_el.get("href") or "").strip()
        if href and not href.startswith(("http://", "https://")):
            href = urljoin(_SOGOU_BASE, href)

        snippet_el = li.select_one("p.txt-info")
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""

        acc_el = li.select_one(".s-p a.account, .s-p .all-time-y2, span.all-time-y2")
        account = acc_el.get_text(" ", strip=True) if acc_el else ""

        pub_time = ""
        sp_el = li.select_one(".s-p")
        if sp_el:
            t_attr = sp_el.get("t")
            m = _TIME_RE.search(str(sp_el))
            ts_str = str(t_attr or (m.group(1) if m else "")).strip()
            if ts_str.isdigit():
                dt = datetime.fromtimestamp(int(ts_str), tz=timezone(timedelta(hours=8)))
                pub_time = dt.strftime("%Y-%m-%d %H:%M")

        hid = "sg-" + hashlib.sha256(f"{account}:{title}:{pub_time}:{idx}".encode("utf-8")).hexdigest()[:10]
        hits.append(
            SearchHit(
                hit_id=hid,
                source_channel="sogou_weixin",
                title=title,
                account=account,
                publish_time=pub_time,
                url=href,
                snippet=snippet[:200],
                has_full_content=False,
                matched_queries=[query] if query else [],
                score=1.8,
                extra={"is_sogou_redirect": "weixin.sogou.com/link" in href},
            )
        )
    return hits, "ok"


class SogouWeixinSearcher:
    """带本地节流、10分钟缓存与遇验证即停冷却的搜狗微信低频兜底检索器。"""

    def __init__(
        self,
        archive_dir: str | Path | None = None,
        *,
        min_interval_sec: float = _MIN_INTERVAL_SEC,
        cache_ttl_sec: float = _CACHE_TTL_SEC,
        cooldown_sec: float = _COOLDOWN_SEC,
        timeout_sec: float = 10.0,
    ) -> None:
        self.state_path = resolve_state_dir(archive_dir) / "sogou_search_state.json"
        self.min_interval_sec = min_interval_sec
        self.cache_ttl_sec = cache_ttl_sec
        self.cooldown_sec = cooldown_sec
        self.timeout_sec = timeout_sec

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"last_request_ts": 0.0, "cooldown_until_ts": 0.0, "cache": {}}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"last_request_ts": 0.0, "cooldown_until_ts": 0.0, "cache": {}}

    def _save_state(self, state: dict[str, Any]) -> None:
        # 裁剪过期缓存，防止状态文件无限增长
        now = time.time()
        cache = state.get("cache") or {}
        state["cache"] = {
            k: v for k, v in cache.items() if isinstance(v, dict) and now - float(v.get("ts", 0)) < self.cache_ttl_sec
        }
        write_private(self.state_path, (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def _fetch_html(self, query: str) -> tuple[str, str]:
        url = f"{_SOGOU_BASE}/weixin?type=2&s_from=input&query={quote_plus(query)}"
        cj = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(cj))
        req = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": f"{_SOGOU_BASE}/",
            },
        )
        with opener.open(req, timeout=self.timeout_sec) as resp:
            return resp.read().decode("utf-8", errors="replace"), resp.geturl()

    def search(
        self, query: str, *, account: str | None = None, limit: int = 10
    ) -> tuple[list[SearchHit], ChannelReport]:
        q = f"{account} {query}".strip() if account else query.strip()
        if not q:
            return [], ChannelReport("sogou_weixin", "skipped", 0, "空查询词跳过搜狗微信")
        if os.environ.get("EDITORIAL_DISABLE_SOGOU", "").strip() in ("1", "true", "yes"):
            return [], ChannelReport("sogou_weixin", "skipped", 0, "已禁用搜狗微信通道")

        state = self._load_state()
        now = time.time()
        cache_key = hashlib.sha256(q.encode("utf-8")).hexdigest()[:16]
        cached = (state.get("cache") or {}).get(cache_key)
        if isinstance(cached, dict) and now - float(cached.get("ts", 0)) < self.cache_ttl_sec:
            hits = [SearchHit(**row) for row in cached.get("hits", [])]
            return hits[:limit], ChannelReport("sogou_weixin", "ok", len(hits[:limit]), "命中搜狗微信10分钟本地缓存")

        cooldown_until = float(state.get("cooldown_until_ts", 0.0))
        if now < cooldown_until:
            retry_iso = datetime.fromtimestamp(cooldown_until, tz=timezone.utc).isoformat()
            return [], ChannelReport(
                "sogou_weixin",
                "cooldown",
                0,
                "搜狗微信此前触发反爬验证，当前处于冷却期内（不绕过、不重试）",
                retry_at=retry_iso,
            )

        elapsed = now - float(state.get("last_request_ts", 0.0))
        if elapsed < self.min_interval_sec:
            retry_iso = datetime.fromtimestamp(
                float(state["last_request_ts"]) + self.min_interval_sec, tz=timezone.utc
            ).isoformat()
            return [], ChannelReport(
                "sogou_weixin",
                "cooldown",
                0,
                f"距上次搜狗请求不足 {self.min_interval_sec:g}s，已按低频保护跳过",
                retry_at=retry_iso,
            )

        state["last_request_ts"] = now
        try:
            html, final_url = self._fetch_html(q)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            self._save_state(state)
            return [], ChannelReport("sogou_weixin", "unavailable", 0, f"搜狗微信网络不可达：{exc}")

        hits, status = parse_sogou_results_html(html, final_url=final_url, query=q)
        if status == "verification_required":
            until = now + self.cooldown_sec
            state["cooldown_until_ts"] = until
            self._save_state(state)
            return [], ChannelReport(
                "sogou_weixin",
                "verification_required",
                0,
                "搜狗微信返回反爬人机验证页，已立即停止并进入15分钟冷却（不打码、不绕过）",
                retry_at=datetime.fromtimestamp(until, tz=timezone.utc).isoformat(),
            )

        state.setdefault("cache", {})[cache_key] = {"ts": now, "hits": [h.to_dict() for h in hits]}
        self._save_state(state)
        return hits[:limit], ChannelReport("sogou_weixin", "ok", len(hits[:limit]), "搜狗微信低频直查成功")
