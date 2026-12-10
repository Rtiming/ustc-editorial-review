"""真实可见浏览器（Playwright 持久 Chrome Profile）推文下载器。

设计目标：
- 解决“公网裸抓被拦或后端正文缺失，但在本人可见浏览器里打开链接可以完整下载正文与配图”的真实需求；
- 自动平滑滚屏触发 `data-src` 懒加载图片、完整采集渲染后 DOM、提取文章内嵌的微信合集（`appmsgalbum`）线索，
  经统一 `ingest_source(..., from_html=...)` + `parse_snapshot()` 规范化并写入本机 `saved_articles.sqlite3`。

严格合规红线：
1. 绝不自动点击、计算、轮询等待或绕过任何微信人机验证（TCaptcha / `wappoc_appmsgcaptcha`）；
2. 非交互调用（`wait_human=False`，默认，供脚本/Agent/MCP 使用）一旦检测到验证页立即停止并返回 `verification_required`；
3. 仅当用户在终端显式开启 `--wait-human` 且处于可见浏览器窗口（`headless=False`）时，暂停等待用户本人手动在浏览器窗口完成验证后按回车继续，输入 `q` 立即终止。
"""

from __future__ import annotations

import hashlib
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from ..ingest import ingest_source
from ..ingest.base import is_verification_page, safe_url
from ..parse import parse_snapshot
from ..paths import resolve_state_dir
from .album import extract_album_links_from_html
from .local_corpus import LocalArticleStore
from .models import ArticleDocument

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _ensure_private_profile_dir(archive_dir: str | Path | None) -> Path:
    profile = resolve_state_dir(archive_dir) / "browser_profile"
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(profile, 0o700)
    except OSError:
        pass
    return profile


def _default_human_prompt(url: str) -> bool:
    print(f"\n[需人工验证] 浏览器打开 {safe_url(url)} 触发微信人机验证。")
    print(
        "请在弹出的可见浏览器窗口中手动完成验证并等待文章正文加载完成后，按 Enter 继续（输入 q 停止）：",
        end="",
        flush=True,
    )
    try:
        ans = input().strip().lower()
    except EOFError:
        return False
    return ans not in ("q", "quit", "exit", "n", "no")


def _open_with_playwright(
    urls: list[str],
    *,
    profile_dir: Path,
    headless: bool = False,
    wait_human: bool = False,
    delay_sec: float = 5.0,
    timeout_ms: int = 35000,
    human_prompt_fn: Callable[[str], bool] = _default_human_prompt,
) -> list[dict[str, Any]]:
    """使用本机真实 Chrome 持久 Profile 顺序打开链接并抓回渲染后 HTML。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("未安装 playwright，请先执行 pip install playwright") from exc

    results: list[dict[str, Any]] = []
    with sync_playwright() as p:
        ctx = None
        for channel in ("chrome", "msedge", None):
            try:
                kwargs: dict[str, Any] = {
                    "user_data_dir": str(profile_dir),
                    "headless": headless,
                    "viewport": {"width": 1200, "height": 900},
                    "locale": "zh-CN",
                    "user_agent": _DEFAULT_USER_AGENT,
                }
                if channel:
                    kwargs["channel"] = channel
                ctx = p.chromium.launch_persistent_context(**kwargs)
                break
            except Exception:
                continue
        if ctx is None:
            raise RuntimeError("无法启动本机 Chrome/Chromium 浏览器")

        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for idx, url in enumerate(urls):
                if idx > 0 and delay_sec > 0:
                    jitter = random.uniform(0.0, min(2.0, delay_sec * 0.3))
                    time.sleep(delay_sec + jitter)
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(1200)
                except Exception as exc:
                    results.append({"url": url, "status": "error", "error": str(exc), "html": "", "final_url": url})
                    continue

                final_url = page.url
                html_text = page.content()
                if is_verification_page(html_text, final_url):
                    if wait_human and not headless and human_prompt_fn(url):
                        final_url = page.url
                        html_text = page.content()
                        if is_verification_page(html_text, final_url):
                            results.append(
                                {
                                    "url": url,
                                    "status": "verification_required",
                                    "final_url": final_url,
                                    "html": "",
                                    "error": "页面仍处于微信人机验证状态，已停止后续抓取",
                                }
                            )
                            break
                    else:
                        results.append(
                            {
                                "url": url,
                                "status": "verification_required",
                                "final_url": final_url,
                                "html": "",
                                "error": "命中微信人机验证（TCaptcha），已立即停止（如需在可见窗口手动确认请加 --wait-human）",
                            }
                        )
                        break

                # 平滑滚动整页触发微信公众号 data-src 懒加载图片与动态段落
                try:
                    page.evaluate(
                        """async () => {
                            const step = 700;
                            const maxH = Math.min(document.body.scrollHeight || 0, 45000);
                            for (let y = 0; y < maxH; y += step) {
                                window.scrollTo(0, y);
                                await new Promise(r => setTimeout(r, 120));
                            }
                            window.scrollTo(0, 0);
                        }"""
                    )
                    page.wait_for_timeout(600)
                except Exception:
                    pass

                results.append(
                    {
                        "url": url,
                        "status": "ok",
                        "final_url": page.url,
                        "html": page.content(),
                    }
                )
        finally:
            ctx.close()
    return results


def fetch_articles_with_browser(
    urls: list[str],
    *,
    archive_dir: str | Path | None = None,
    headless: bool = False,
    wait_human: bool = False,
    delay_sec: float = 5.0,
    download_assets: bool = False,
    export_snapshot_root: str | Path | None = None,
    tags: list[str] | None = None,
    note: str = "通过本机可见浏览器采集入库",
    page_opener: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """用真实浏览器顺序下载一篇或多篇微信推文，解析正文与合集线索并入本机 `saved_articles.sqlite3`。"""
    clean_urls = [u.strip() for u in urls if u and u.strip()]
    if not clean_urls:
        raise ValueError("请至少提供一个推文 URL")

    profile_dir = _ensure_private_profile_dir(archive_dir)
    store = LocalArticleStore(archive_dir)
    opener = page_opener or _open_with_playwright

    raw_pages = opener(
        clean_urls,
        profile_dir=profile_dir,
        headless=headless,
        wait_human=wait_human,
        delay_sec=delay_sec,
    )

    items: list[dict[str, Any]] = []
    discovered_albums: dict[tuple[str, str], dict[str, str]] = {}
    saved_count = 0
    stopped_reason: str | None = None

    for page_res in raw_pages:
        raw_url = str(page_res.get("url") or "")
        st = str(page_res.get("status") or "error")
        if st != "ok":
            if st == "verification_required":
                stopped_reason = str(page_res.get("error") or "verification_required")
            items.append(
                {
                    "url": safe_url(raw_url) if raw_url.startswith(("http://", "https://")) else raw_url,
                    "status": st,
                    "error": page_res.get("error") or st,
                }
            )
            continue

        html_text = str(page_res.get("html") or "")
        final_url = str(page_res.get("final_url") or raw_url)
        albums = extract_album_links_from_html(html_text)
        for alb in albums:
            discovered_albums.setdefault((alb["biz"], alb["album_id"]), alb)

        with tempfile.TemporaryDirectory(prefix="wx_browser_") as td:
            tmp_html = Path(td) / "page.html"
            tmp_html.write_text(html_text, encoding="utf-8")
            snap_out = (
                Path(export_snapshot_root).resolve() / hashlib.sha256(final_url.encode("utf-8")).hexdigest()[:12]
                if export_snapshot_root is not None
                else (Path(td) / "snap")
            )
            snap = ingest_source(final_url, snap_out, from_html=str(tmp_html), download_assets=download_assets)
            if snap.status != "ok":
                items.append(
                    {
                        "url": safe_url(final_url),
                        "status": snap.status,
                        "error": snap.error_message or snap.status,
                    }
                )
                continue
            nd = parse_snapshot(snap)
            full = nd.full_text
            doc = ArticleDocument(
                status="ok",
                source_channel="browser_fetch",
                article_id=nd.doc_id,
                title=nd.metadata.title or "未命名推文",
                account=nd.metadata.account_name,
                publish_time=nd.metadata.publish_time_iso or nd.metadata.create_time_iso or "",
                url=snap.source_ref,
                content=full,
                content_sha256=hashlib.sha256(full.encode("utf-8")).hexdigest(),
                total_chars=len(full),
                extra={"albums": albums},
            )
            all_tags = list(dict.fromkeys(["browser-fetch", *(t for t in [doc.account] if t), *(tags or [])]))
            sv = store.save_article(doc, tags=all_tags, note=note)
            saved_count += 1
            items.append(
                {
                    "status": "ok",
                    "saved_id": sv["saved_id"],
                    "is_new": sv["is_new"],
                    "title": doc.title,
                    "account": doc.account,
                    "publish_time": doc.publish_time,
                    "url": doc.url,
                    "total_chars": len(full),
                    "albums_found": albums,
                    "snapshot_dir": str(snap_out) if export_snapshot_root is not None else None,
                }
            )

    return {
        "requested_count": len(clean_urls),
        "processed_count": len(items),
        "saved_count": saved_count,
        "stopped_reason": stopped_reason,
        "discovered_albums": list(discovered_albums.values()),
        "items": items,
    }
