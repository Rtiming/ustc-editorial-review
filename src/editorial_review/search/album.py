"""微信公众号合集/专辑（mp.weixin.qq.com/mp/appmsgalbum）免登录跨年目录解析与分页抓取。

合规与风控原则：
1. 合集目录属于微信公开 H5/JSON 接口（无需登录 Cookie），适合拉取“最美六有大学生”“年度总结”等专题跨年目录；
2. 强制低频串行（默认每页间隔 ≥2.0s）与最大页数上限，避免高频扫描；
3. 一旦遇到腾讯人机验证（wappoc_appmsgcaptcha / 当前环境异常）或 HTTP 429，立即停止并返回 `verification_required`，
   绝不重试、不打码、不切换代理绕过。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from ..ingest.base import is_verification_page, safe_url
from .models import ChannelReport, SearchHit

_ALBUM_ENDPOINT = "https://mp.weixin.qq.com/mp/appmsgalbum"
_ALBUM_URL_RE = re.compile(
    r"https?://mp\.weixin\.qq\.com/mp/appmsgalbum\?[^\s\"'<>\\]+",
    re.IGNORECASE,
)
_BIZ_RE = re.compile(r"""(?:__biz=|var\s+biz\s*=\s*["']|window\.__biz\s*=\s*["'])([A-Za-z0-9+/=_-]{8,})""")
_ALBUM_ID_RE = re.compile(r"""(?:album_id|albumId)\s*[:=]\s*["']?(\d{10,24})["']?""")
_ALBUM_TITLE_RE = re.compile(r"""(?:album_title|title)\s*[:=]\s*["']([^"'<>\n]{1,80})["']""")


def parse_album_url(url: str) -> dict[str, str] | None:
    """从微信合集 URL 解析出 `__biz` 与 `album_id`。"""
    cleaned = html_lib.unescape((url or "").strip())
    parsed = urlsplit(cleaned)
    if "mp.weixin.qq.com" not in parsed.netloc.lower() or "appmsgalbum" not in parsed.path.lower():
        return None
    qs = parse_qs(parsed.query)
    biz = (qs.get("__biz") or [""])[0].strip()
    album_id = (qs.get("album_id") or [""])[0].strip()
    if not (biz and album_id):
        return None
    return {
        "biz": biz,
        "album_id": album_id,
        "url": f"{_ALBUM_ENDPOINT}?{urlencode({'__biz': biz, 'action': 'getalbum', 'album_id': album_id})}",
    }


def extract_album_links_from_html(html_text: str, *, fallback_biz: str = "") -> list[dict[str, str]]:
    """从任意微信文章 HTML 中提取内嵌的合集/专辑链接（`__biz` + `album_id` + 标题）。"""
    if not html_text:
        return []
    found: dict[tuple[str, str], dict[str, str]] = {}

    biz = fallback_biz.strip()
    if not biz:
        mb = _BIZ_RE.search(html_text)
        if mb:
            biz = mb.group(1).strip()

    # 1. 直接匹配完整 appmsgalbum URL
    for raw_url in _ALBUM_URL_RE.findall(html_text):
        info = parse_album_url(raw_url)
        if info:
            found.setdefault((info["biz"], info["album_id"]), {**info, "title": ""})

    # 2. 解析 DOM 中合集标签（#js_tags / .album__label-item / data-album-id）
    soup = BeautifulSoup(html_text, "html.parser")
    for el in soup.select("[data-album-id], .album__label-item, #js_tags a, a[href*='appmsgalbum']"):
        href = str(el.get("href") or "")
        info = parse_album_url(href) if href else None
        aid = str(el.get("data-album-id") or (info["album_id"] if info else "")).strip()
        ebiz = (info["biz"] if info else "") or str(el.get("data-biz") or biz).strip()
        title = el.get_text(" ", strip=True).lstrip("#").strip()
        if ebiz and aid:
            key = (ebiz, aid)
            prev = found.get(key)
            canonical = f"{_ALBUM_ENDPOINT}?{urlencode({'__biz': ebiz, 'action': 'getalbum', 'album_id': aid})}"
            if prev is None:
                found[key] = {"biz": ebiz, "album_id": aid, "title": title, "url": canonical}
            elif title and not prev.get("title"):
                prev["title"] = title

    # 3. 回退匹配内联脚本中的 album_id
    if biz:
        for m in _ALBUM_ID_RE.finditer(html_text):
            aid = m.group(1)
            key = (biz, aid)
            if key not in found:
                window = html_text[max(0, m.start() - 120) : m.end() + 180]
                tm = _ALBUM_TITLE_RE.search(window)
                title = html_lib.unescape(tm.group(1)).strip() if tm else ""
                canonical = f"{_ALBUM_ENDPOINT}?{urlencode({'__biz': biz, 'action': 'getalbum', 'album_id': aid})}"
                found[key] = {"biz": biz, "album_id": aid, "title": title, "url": canonical}

    return list(found.values())


def _fmt_ts(ts: Any) -> str:
    try:
        val = int(str(ts).strip())
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val, tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


class WeChatAlbumFetcher:
    """低频合规的微信合集分页目录抓取器（零 Cookie，遇验证即停）。"""

    def __init__(self, *, delay_sec: float = 2.0, timeout_sec: float = 15.0) -> None:
        self.delay_sec = max(0.0, delay_sec)
        self.timeout_sec = timeout_sec

    def _fetch_json(self, url: str) -> tuple[dict[str, Any] | None, str]:
        req = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": "https://mp.weixin.qq.com/",
            },
        )
        try:
            with urlopen(req, timeout=self.timeout_sec) as resp:
                final_url = resp.geturl()
                body = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            if exc.code == 429:
                return None, "cooldown"
            return None, f"http_{exc.code}"
        except (URLError, TimeoutError, OSError):
            return None, "unavailable"

        if is_verification_page(body, final_url):
            return None, "verification_required"
        try:
            data = json.loads(body)
        except ValueError:
            return None, "invalid_payload"
        if not isinstance(data, dict):
            return None, "invalid_payload"
        base_resp = data.get("base_resp") or {}
        if isinstance(base_resp, dict) and base_resp.get("ret") not in (None, 0):
            ret = base_resp.get("ret")
            if ret in (200013, -6):
                return None, "verification_required"
            return None, f"wx_ret_{ret}"
        return data, "ok"

    def fetch_album(
        self,
        album_url_or_biz: str,
        *,
        album_id: str | None = None,
        max_pages: int = 10,
        per_page: int = 10,
        account_hint: str = "",
    ) -> dict[str, Any]:
        """分页拉取指定微信合集的公开文章目录，返回标准化 `SearchHit` 列表与覆盖元数据。"""
        parsed = parse_album_url(album_url_or_biz)
        if parsed:
            biz = parsed["biz"]
            aid = parsed["album_id"]
        else:
            biz = (album_url_or_biz or "").strip()
            aid = (album_id or "").strip()
        if not (biz and aid):
            raise ValueError(
                "请提供合法的微信合集链接（mp.weixin.qq.com/mp/appmsgalbum?...）或同时传入 __biz 与 album_id"
            )

        pages = max(1, min(int(max_pages), 30))
        count = max(1, min(int(per_page), 20))
        begin_msgid: str | None = None
        begin_itemidx: str | None = None

        album_title = ""
        account_name = account_hint
        hits: list[SearchHit] = []
        seen_urls: set[str] = set()
        pages_fetched = 0
        exhausted = False
        final_status = "ok"
        note = "微信合集目录抓取完成"

        for page_no in range(pages):
            if page_no > 0 and self.delay_sec > 0:
                time.sleep(self.delay_sec)
            params: dict[str, Any] = {
                "action": "getalbum",
                "__biz": biz,
                "album_id": aid,
                "count": count,
                "f": "json",
            }
            if begin_msgid:
                params["begin_msgid"] = begin_msgid
                params["begin_itemidx"] = begin_itemidx or "1"
            req_url = f"{_ALBUM_ENDPOINT}?{urlencode(params)}"
            data, status = self._fetch_json(req_url)
            if status != "ok" or data is None:
                final_status = status
                if status == "verification_required":
                    note = "合集接口触发微信人机验证，已立即停止（不重试、不绕过）"
                elif status == "cooldown":
                    note = "合集接口触发频控（HTTP 429），已立即停止"
                else:
                    note = f"合集接口读取失败（{status}）"
                break

            pages_fetched += 1
            resp_obj = data.get("getalbum_resp") or {}
            if not isinstance(resp_obj, dict):
                break
            base_info = resp_obj.get("base_info") or {}
            if isinstance(base_info, dict):
                album_title = album_title or str(base_info.get("title") or "")
                account_name = account_name or str(base_info.get("nickname") or "")

            raw_list = resp_obj.get("article_list") or []
            if isinstance(raw_list, dict):
                raw_list = [raw_list]
            if not isinstance(raw_list, list) or not raw_list:
                exhausted = True
                break

            last_msgid = None
            last_itemidx = None
            new_in_page = 0
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                msgid = str(item.get("msgid") or "").strip()
                itemidx = str(item.get("itemidx") or "1").strip()
                last_msgid, last_itemidx = msgid or last_msgid, itemidx or last_itemidx
                raw_link = html_lib.unescape(str(item.get("url") or "").strip())
                clean_link = safe_url(raw_link) if raw_link.startswith(("http://", "https://")) else raw_link
                if not clean_link or clean_link in seen_urls:
                    continue
                seen_urls.add(clean_link)
                new_in_page += 1
                title = html_lib.unescape(str(item.get("title") or "").strip())
                pub = _fmt_ts(item.get("create_time"))
                art_id = (
                    f"{msgid}_{itemidx}"
                    if msgid
                    else ("alb-" + hashlib.sha256(clean_link.encode("utf-8")).hexdigest()[:10])
                )
                hits.append(
                    SearchHit(
                        hit_id=art_id,
                        source_channel="wechat_album",
                        title=title,
                        account=account_name,
                        publish_time=pub,
                        url=clean_link,
                        article_id=art_id,
                        snippet=f"合集《{album_title or aid}》第{len(hits) + 1}篇",
                        has_full_content=False,
                        matched_queries=[album_title] if album_title else [],
                        score=2.8,
                        extra={
                            "album_id": aid,
                            "album_title": album_title,
                            "biz": biz,
                            "msgid": msgid,
                            "itemidx": itemidx,
                        },
                    )
                )

            continue_flag = str(resp_obj.get("continue_flag") or "0")
            if continue_flag != "1" or not last_msgid or new_in_page == 0:
                exhausted = True
                break
            begin_msgid = last_msgid
            begin_itemidx = last_itemidx

        pub_times = sorted(h.publish_time for h in hits if h.publish_time)
        return {
            "status": final_status,
            "album_id": aid,
            "biz": biz,
            "album_title": album_title,
            "account": account_name,
            "album_url": f"{_ALBUM_ENDPOINT}?{urlencode({'__biz': biz, 'action': 'getalbum', 'album_id': aid})}",
            "pages_fetched": pages_fetched,
            "exhausted": exhausted,
            "total_hits": len(hits),
            "earliest_publish_time": pub_times[0] if pub_times else None,
            "latest_publish_time": pub_times[-1] if pub_times else None,
            "channel": ChannelReport(
                "wechat_album",
                final_status if final_status in ("ok", "verification_required", "cooldown", "unavailable") else "error",
                len(hits),
                note,
            ).to_dict(),
            "hits": [h.to_dict() for h in hits],
        }
