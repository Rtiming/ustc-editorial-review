"""像真人一样的多源统一检索与入库引擎（可选接入 brain 知识库与公众号归档库 MCP）。

组合顺序（严格免费、零账号风控、尊重校园网 TCaptcha 与 brain-ops 生命周期红线）：
0. L0 已有生产知识库网关（可选 MCP 网关：`lib_search` / `lib_read`）；
1. L1 本地已收藏推文库（saved_articles.sqlite3）+ 本地审稿草稿库（draft_archive.sqlite3）；
2. L1.5 可选公众号归档库只读 MCP（`wechat-mp-research` 类，多词/时间窗/全文检索）；
3. L3 搜狗微信低频兜底（weixin.sogou.com，仅在前序不足或显式要求跨全网时触发，遇验证即停进入冷却）。

入库边界：
- 推文精读/草稿定稿需纳入长期知识库时，经知识库 MCP 网关的 `lib_contribute`（默认 `plan` 预演，
  显式 `--apply` 才 `stage` 进 `brain/_inbox/agent`），绝不绕过网关写 `brain/knowledge/`。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ..ingest import ingest_source
from ..parse import parse_snapshot
from ..report.json_exporter import clean_data, clean_text
from ..storage.archive import DraftArchiveStore, canonical_source_key
from .album import WeChatAlbumFetcher, extract_album_links_from_html, parse_album_url
from .brain_bridge import BrainLibraryBridge
from .browser_fetch import fetch_articles_with_browser
from .local_corpus import LocalArticleStore, search_local_drafts
from .models import ArticleDocument, ChannelReport, SearchHit
from .orangepi_bridge import OrangePiWeMpBridge
from .sogou_weixin import SogouWeixinSearcher


def _dedup_key(hit: SearchHit) -> str:
    if hit.url and hit.url.startswith(("http://", "https://")) and "weixin.sogou.com/link" not in hit.url:
        ck = canonical_source_key(hit.url, "wechat_mp_article", hit.article_id or "")
        if ck.startswith("wechat:") and not ck.startswith("wechat:url:"):
            return ck
    norm_title = re.sub(r"[\s《》“”\"'｜|:：—–\-]+", "", hit.title or "").lower()
    norm_acc = re.sub(r"\s+", "", hit.account or "").lower()
    return f"ta:{norm_acc}:{norm_title[:48]}"


class UnifiedWeChatSearchEngine:
    """对外统一的像真人一样的公众号搜索、钻取、精读与一键收藏入口。"""

    def __init__(
        self,
        archive_dir: str | Path | None = None,
        *,
        brain: BrainLibraryBridge | None = None,
        orangepi: OrangePiWeMpBridge | None = None,
        sogou: SogouWeixinSearcher | None = None,
        album_fetcher: WeChatAlbumFetcher | None = None,
    ) -> None:
        self.archive_dir = archive_dir
        self.saved = LocalArticleStore(archive_dir)
        self.drafts = DraftArchiveStore(archive_dir)
        self.brain = brain or BrainLibraryBridge()
        self.orangepi = orangepi or OrangePiWeMpBridge()
        self.sogou = sogou or SogouWeixinSearcher(archive_dir)
        self.album_fetcher = album_fetcher or WeChatAlbumFetcher()

    def search(
        self,
        query: str = "",
        *,
        queries: list[str] | None = None,
        account: str | None = None,
        year: int | str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        scope: str = "all",  # all | brain | local | orangepi | sogou | drafts
        limit: int = 15,
        include_sogou: bool = True,
    ) -> dict[str, Any]:
        """跨源检索（brain 知识库 + 公众号归档库 + 本地库 + 搜狗低频兜底），
        按实体去重排序并诚实回报各通道状态。"""
        if year is not None and str(year).strip():
            y = str(year).strip()[:4]
            start_date = start_date or f"{y}-01-01"
            end_date = end_date or f"{y}-12-31"
        raw_hits: list[SearchHit] = []
        channels: list[ChannelReport] = []

        # 0. 知识库网关（可选 MCP）
        if scope in ("all", "brain"):
            bq = (queries[0] if queries else query).strip()
            if account and account not in bq:
                bq = f"{account} {bq}".strip()
            br_hits, br_rep = self.brain.search(bq, start_date=start_date, end_date=end_date, limit=min(limit, 10))
            raw_hits.extend(br_hits)
            channels.append(br_rep)

        # 1. 本地已收藏推文库
        if scope in ("all", "local"):
            sv_hits = self.saved.search(
                query, queries=queries, account=account, start_date=start_date, end_date=end_date, limit=limit
            )
            raw_hits.extend(sv_hits)
            channels.append(ChannelReport("local_saved", "ok", len(sv_hits), "本机已收藏推文库"))

        # 2. 本地审稿草稿库
        if scope in ("all", "local", "drafts"):
            dr_hits = search_local_drafts(
                self.archive_dir,
                query,
                queries=queries,
                account=account,
                start_date=start_date,
                end_date=end_date,
                limit=min(limit, 10),
            )
            raw_hits.extend(dr_hits)
            channels.append(ChannelReport("local_drafts", "ok", len(dr_hits), "本机审稿草稿库"))

        # 3. 公众号归档库只读 MCP（可选）
        if scope in ("all", "orangepi"):
            op_hits, op_rep = self.orangepi.search(
                query, queries=queries, account=account, start_date=start_date, end_date=end_date, limit=limit
            )
            raw_hits.extend(op_hits)
            channels.append(op_rep)

        # 4. 搜狗微信低频跨号兜底（仅当明确指定 sogou 或在 all 下结果偏少时触发）
        need_sogou = scope == "sogou" or (
            scope == "all" and include_sogou and (query.strip() or queries) and len(raw_hits) < min(limit, 5)
        )
        if need_sogou:
            sq = (queries[0] if queries else query).strip()
            sg_hits, sg_rep = self.sogou.search(sq, account=account, limit=min(limit, 10))
            raw_hits.extend(sg_hits)
            channels.append(sg_rep)
        elif scope == "all":
            channels.append(
                ChannelReport("sogou_weixin", "skipped", 0, "已有知识库与订阅库已召回充足结果，未触发搜狗兜底")
            )

        # 实体级去重：优先保留生产知识库/已缓存全文版本
        channel_rank = {"brain_library": 0, "local_saved": 1, "orangepi_wemp": 2, "local_drafts": 3, "sogou_weixin": 4}
        deduped: dict[str, SearchHit] = {}
        for hit in raw_hits:
            k = _dedup_key(hit)
            prev = deduped.get(k)
            if prev is None:
                deduped[k] = hit
            else:
                # 合并匹配查询词，优先保留有正文的通道版本
                merged_q = list(dict.fromkeys([*prev.matched_queries, *hit.matched_queries]))
                prefer_new = (hit.has_full_content and not prev.has_full_content) or (
                    hit.has_full_content == prev.has_full_content
                    and channel_rank.get(hit.source_channel, 9) < channel_rank.get(prev.source_channel, 9)
                )
                winner = hit if prefer_new else prev
                winner.matched_queries = merged_q
                winner.score = max(prev.score, hit.score)
                deduped[k] = winner

        # 同分按有全文优先、发布时间倒序
        ranked = sorted(
            deduped.values(),
            key=lambda h: (round(h.score, 2), int(h.has_full_content), h.publish_time or ""),
            reverse=True,
        )
        final_hits = ranked[:limit]

        return {
            "query": query,
            "queries": queries or ([query] if query else []),
            "account": account,
            "scope": scope,
            "total_hits": len(final_hits),
            "channels": [c.to_dict() for c in channels],
            "hits": [h.to_dict() for h in final_hits],
        }

    def search_account(
        self,
        account: str,
        *,
        query: str = "",
        year: int | str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """像真人点进某个公众号主页一样，检索该号的历史文章并报告库内时间覆盖范围。"""
        if year is not None and str(year).strip():
            y = str(year).strip()[:4]
            start_date = start_date or f"{y}-01-01"
            end_date = end_date or f"{y}-12-31"
        res = self.search(
            query,
            account=account,
            start_date=start_date,
            end_date=end_date,
            scope="all",
            limit=limit,
            include_sogou=bool(query.strip()),
        )
        cov, cov_err = self.orangepi.account_coverage(account, start_date=start_date, end_date=end_date)
        res["account_coverage"] = cov if not cov_err else {"error": cov_err}
        # 若该号尚未被公众号归档库订阅，主动用只读 find_official_accounts 核实账号信息供用户决定是否订阅
        if res["total_hits"] == 0 or (cov_err and "未找到" in cov_err):
            discovered, disc_err = self.orangepi.find_official_accounts(account)
            res["discovered_accounts"] = discovered[:5] if not disc_err else []
        return res

    def sync_account_cache(
        self,
        account: str,
        *,
        year: int | str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 200,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """将公众号归档库中某公众号的全部缓存正文（fetch_if_missing=False，零微信风控）批量同步入本机库。"""
        if year is not None and str(year).strip():
            y = str(year).strip()[:4]
            start_date = start_date or f"{y}-01-01"
            end_date = end_date or f"{y}-12-31"
        cov, cov_err = self.orangepi.account_coverage(account, start_date=start_date, end_date=end_date)
        hits, rep = self.orangepi.search(
            "", account=account, start_date=start_date, end_date=end_date, limit=min(max(limit, 1), 200)
        )
        if rep.status != "ok":
            return {"ok": False, "account": account, "channel": rep.to_dict(), "coverage": cov}
        aids = [h.article_id for h in hits if h.article_id]
        docs, batch_err = self.orangepi.fetch_cached_articles_batch(aids)
        if batch_err:
            return {"ok": False, "account": account, "error": batch_err, "listed_count": len(aids), "coverage": cov}
        saved_new = 0
        saved_updated = 0
        skipped_no_content = 0
        all_tags = list(dict.fromkeys(["orangepi-sync", account, *(tags or [])]))
        for doc in docs:
            if doc.status == "ok" and doc.content.strip():
                sv = self.saved.save_article(doc, tags=all_tags, note=f"从公众号归档库缓存批量同步（{account}）")
                if sv["is_new"]:
                    saved_new += 1
                else:
                    saved_updated += 1
            else:
                skipped_no_content += 1
        auth, _ = self.orangepi.authorization_probe()
        return {
            "ok": True,
            "account": account,
            "coverage": cov if not cov_err else {"error": cov_err},
            "listed_count": len(aids),
            "saved_new": saved_new,
            "saved_updated": saved_updated,
            "skipped_no_content": skipped_no_content,
            "orangepi_auth_status": auth.get("status") if isinstance(auth, dict) else None,
            "orangepi_needs_authorization": bool(auth.get("needs_authorization")) if isinstance(auth, dict) else None,
        }

    def read_article(
        self,
        ref: str,
        *,
        save: bool = False,
        allow_public_fetch: bool = False,
        offset: int = 0,
        max_chars: int = 12000,
        tags: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """按需精读单篇推文：L1本地库 → 本机草稿库 → 公众号归档库已归档正文 → 显式公开直取（遇TCaptcha即停）。"""
        key = (ref or "").strip()
        if not key:
            return ArticleDocument(
                status="error", source_channel="none", note="请提供文章 ID、草稿 ID 或链接"
            ).to_dict()

        # 0. brain 知识库相对路径（brain://knowledge/... 或 knowledge/...）直接走知识库 MCP 网关 lib_read
        if key.startswith(("brain://", "knowledge/", "personal-data/", "notes/")):
            return self.brain.read_file(key, offset_line=max(1, offset or 1)).to_dict()

        # 1. 本地已收藏推文库
        cached = self.saved.get_article(key, offset=offset, max_chars=max_chars)
        if cached is not None:
            return cached.to_dict()

        # 2. 本地审稿草稿库（例如 D-20261204-...）
        if key.startswith("D-"):
            draft = self.drafts.get_draft(key)
            if draft and draft.get("latest_output_dir"):
                nd_path = Path(draft["latest_output_dir"]) / "normalized_doc.json"
                if nd_path.is_file():
                    nd = json.loads(nd_path.read_text(encoding="utf-8"))
                    full = "\n".join(str(b.get("text") or "") for b in nd.get("blocks", []) if b.get("text"))
                    chunk = full[offset : offset + max_chars]
                    trunc = offset + max_chars < len(full)
                    doc = ArticleDocument(
                        status="ok",
                        source_channel="local_drafts",
                        article_id=key,
                        title=str(draft.get("title") or ""),
                        account=str(draft.get("account_name") or ""),
                        publish_time=str(draft.get("updated_at") or "")[:16].replace("T", " "),
                        url=str(draft.get("source_ref") or ""),
                        content=chunk,
                        content_sha256=hashlib.sha256(full.encode("utf-8")).hexdigest(),
                        total_chars=len(full),
                        truncated=trunc,
                        next_offset=(offset + max_chars) if trunc else None,
                        note="读取本机审稿草稿正文",
                    )
                    if save:
                        sv = self.saved.save_article(doc, tags=tags, note=note)
                        doc.saved_id = sv["saved_id"]
                    return doc.to_dict()

        # 3. 公众号归档库只读缓存正文（默认 fetch_if_missing=False，绝不隐式撞验证）
        op_doc = self.orangepi.get_article(key, fetch_if_missing=allow_public_fetch, offset=offset, max_chars=max_chars)
        if op_doc.status == "ok":
            if save:
                # 保存完整正文时若当前切片截断，尝试取齐前段（受限 60000 字内）
                save_target = op_doc
                if op_doc.truncated and offset == 0:
                    full_doc = self.orangepi.get_article(key, fetch_if_missing=False, offset=0, max_chars=60000)
                    if full_doc.status == "ok" and len(full_doc.content) >= len(op_doc.content):
                        save_target = full_doc
                sv = self.saved.save_article(save_target, tags=tags, note=note)
                op_doc.saved_id = sv["saved_id"]
            return op_doc.to_dict()
        if op_doc.status == "verification_required":
            op_doc.note = (
                "触发微信人机验证（TCaptcha），已遵守红线立即停止。"
                "请用本人浏览器打开原文过一次验证并另存为 HTML，再用 `editorial_review search import-html` 导入本地库。"
            )
            return op_doc.to_dict()

        # 4. 仅当显式允许公开直取且传入微信 URL 时尝试单次直取（同样遇 TCaptcha 即停）
        if allow_public_fetch and key.startswith(("http://", "https://")):
            import tempfile

            with tempfile.TemporaryDirectory(prefix="wx_read_") as td:
                snap = ingest_source(key, Path(td) / "snap", download_assets=False)
                if snap.status == "verification_required":
                    return ArticleDocument(
                        status="verification_required",
                        source_channel="direct_public",
                        url=snap.source_ref,
                        note=(
                            "公网直取触发微信人机验证（TCaptcha），已立即停止不绕过。"
                            "请在本人浏览器打开原文后保存 HTML，再调用 `search import-html` 入库。"
                        ),
                    ).to_dict()
                if snap.status == "expired":
                    return ArticleDocument(
                        status="expired",
                        source_channel="direct_public",
                        url=snap.source_ref,
                        note="目标链接已过期或失效",
                    ).to_dict()
                if snap.status == "ok":
                    nd = parse_snapshot(snap)
                    full = nd.full_text
                    chunk = full[offset : offset + max_chars]
                    trunc = offset + max_chars < len(full)
                    doc = ArticleDocument(
                        status="ok",
                        source_channel="direct_public",
                        article_id=nd.doc_id,
                        title=nd.metadata.title,
                        account=nd.metadata.account_name,
                        publish_time=nd.metadata.publish_time_iso or nd.metadata.create_time_iso or "",
                        url=snap.source_ref,
                        content=chunk,
                        content_sha256=hashlib.sha256(full.encode("utf-8")).hexdigest(),
                        total_chars=len(full),
                        truncated=trunc,
                        next_offset=(offset + max_chars) if trunc else None,
                        note="公网单篇直取成功",
                    )
                    if save:
                        full_doc = ArticleDocument(**{**doc.to_dict(), "content": full})
                        sv = self.saved.save_article(full_doc, tags=tags, note=note)
                        doc.saved_id = sv["saved_id"]
                    return doc.to_dict()

        return op_doc.to_dict()

    def import_html_article(
        self,
        html_path: str | Path,
        *,
        source_url: str | None = None,
        tags: list[str] | None = None,
        note: str = "从本人浏览器保存页面导入",
    ) -> dict[str, Any]:
        """L4 人机接力闭环：把本人在浏览器过验证后另存的推文 HTML 解析并导入本机已收藏库。"""
        import tempfile

        hp = Path(html_path).expanduser().resolve()
        if not hp.is_file():
            raise ValueError(f"HTML 文件不存在：{hp}")
        with tempfile.TemporaryDirectory(prefix="wx_imp_") as td:
            snap = ingest_source(source_url or str(hp), Path(td) / "snap", from_html=str(hp), download_assets=False)
            if snap.status != "ok":
                raise ValueError(f"HTML 解析失败（status={snap.status}）")
            nd = parse_snapshot(snap)
            full = nd.full_text
            doc = ArticleDocument(
                status="ok",
                source_channel="browser_import",
                article_id=nd.doc_id,
                title=nd.metadata.title or hp.stem,
                account=nd.metadata.account_name,
                publish_time=nd.metadata.publish_time_iso or nd.metadata.create_time_iso or "",
                url=snap.source_ref,
                content=full,
                content_sha256=hashlib.sha256(full.encode("utf-8")).hexdigest(),
                total_chars=len(full),
            )
            saved = self.saved.save_article(doc, tags=tags, note=note)
            return {**saved, "total_chars": len(full), "publish_time": doc.publish_time}

    def list_accounts(self) -> dict[str, Any]:
        subs, err = self.orangepi.list_subscriptions()
        local_accs = self.saved.list_accounts()
        return {
            "orangepi_status": "ok" if not err else "unavailable",
            "orangepi_error": err,
            "orangepi_subscriptions": subs,
            "local_saved_accounts": local_accs,
        }

    def find_accounts(self, keyword: str) -> dict[str, Any]:
        accs, err = self.orangepi.find_official_accounts(keyword)
        return {
            "keyword": keyword,
            "status": "ok" if not err else "unavailable",
            "error": err,
            "accounts": accs,
        }

    def fetch_album(
        self,
        album_url_or_biz: str,
        *,
        album_id: str | None = None,
        max_pages: int = 10,
        account_hint: str = "",
    ) -> dict[str, Any]:
        """拉取微信合集（`mp/appmsgalbum`）免登录跨年目录；若传入本地已存 HTML 路径则先自动提取内嵌合集。"""
        raw = (album_url_or_biz or "").strip()
        if not parse_album_url(raw) and not album_id and Path(raw).expanduser().is_file():
            html_text = Path(raw).expanduser().read_text(encoding="utf-8", errors="replace")
            extracted = extract_album_links_from_html(html_text)
            if not extracted:
                return {"status": "not_found", "error": "该 HTML 中未发现微信合集（appmsgalbum）链接", "hits": []}
            first = extracted[0]
            res = self.album_fetcher.fetch_album(
                first["url"],
                max_pages=max_pages,
                account_hint=account_hint,
            )
            res["all_extracted_albums"] = extracted
            return res
        return self.album_fetcher.fetch_album(
            raw,
            album_id=album_id,
            max_pages=max_pages,
            account_hint=account_hint,
        )

    def fetch_with_browser(
        self,
        urls: list[str],
        *,
        headless: bool = False,
        wait_human: bool = False,
        delay_sec: float = 5.0,
        download_assets: bool = False,
        export_snapshot_root: str | Path | None = None,
        tags: list[str] | None = None,
        note: str = "通过本机可见浏览器采集入库",
        page_opener: Any = None,
    ) -> dict[str, Any]:
        """调用本机真实可见 Chrome 下载单篇或批量推文并入库（遇验证即停或显式 --wait-human 暂停）。"""
        return fetch_articles_with_browser(
            urls,
            archive_dir=self.archive_dir,
            headless=headless,
            wait_human=wait_human,
            delay_sec=delay_sec,
            download_assets=download_assets,
            export_snapshot_root=export_snapshot_root,
            tags=tags,
            note=note,
            page_opener=page_opener,
        )

    def health_status(self, *, probe_timeout_sec: float = 8.0) -> dict[str, Any]:
        """汇总 brain 知识库、公众号归档库订阅与登录授权、本机已收藏/草稿库及搜狗冷却状态。

        外部 SSH/MCP 通道并发快探并限制单次探活超时，避免离线环境阻塞本地状态检查。
        """
        from concurrent.futures import ThreadPoolExecutor

        def _probe_brain():
            prev = getattr(self.brain, "timeout_sec", None)
            if isinstance(prev, (int, float)) and probe_timeout_sec and prev > probe_timeout_sec:
                self.brain.timeout_sec = float(probe_timeout_sec)
            try:
                return self.brain.call_tool("lib_freshness", {})
            finally:
                if prev is not None:
                    self.brain.timeout_sec = prev

        def _probe_orangepi():
            prev = getattr(self.orangepi, "timeout_sec", None)
            if isinstance(prev, (int, float)) and probe_timeout_sec and prev > probe_timeout_sec:
                self.orangepi.timeout_sec = float(probe_timeout_sec)
            try:
                if hasattr(self.orangepi, "call_tools_batch") and type(self.orangepi).__name__ == "OrangePiWeMpBridge":
                    batch, batch_err = self.orangepi.call_tools_batch(
                        [("list_subscriptions", {}), ("authorization_probe", {})]
                    )
                    if batch_err:
                        return ([], batch_err), (None, batch_err)
                    subs_items, subs_e = batch[0] if len(batch) > 0 else ([], None)
                    auth_items, auth_e = batch[1] if len(batch) > 1 else ([], None)
                    auth_obj = auth_items[0] if auth_items and isinstance(auth_items[0], dict) else {}
                    return (subs_items, subs_e), (auth_obj, auth_e)
                return self.orangepi.list_subscriptions(), self.orangepi.authorization_probe()
            finally:
                if prev is not None:
                    self.orangepi.timeout_sec = prev

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_brain = pool.submit(_probe_brain)
            f_op = pool.submit(_probe_orangepi)
            brain_meta, brain_err = f_brain.result()
            (subs, subs_err), (auth, auth_err) = f_op.result()

        local_accs = self.saved.list_accounts()
        drafts = self.drafts.list_drafts(limit=200)
        sg_state = self.sogou._load_state()
        import time as _t

        now = _t.time()
        cool_rem = max(0, int(float(sg_state.get("cooldown_until_ts", 0.0)) - now))
        return {
            "brain_library": {
                "status": "ok" if not brain_err else "unavailable",
                "error": brain_err,
                "freshness": brain_meta,
            },
            "orangepi_wemp": {
                "status": "ok" if not subs_err else "unavailable",
                "error": subs_err,
                "subscription_count": len(subs),
                "authorization": auth if not auth_err else {"error": auth_err},
                "needs_authorization": bool(auth.get("needs_authorization")) if isinstance(auth, dict) else None,
            },
            "local_saved": {
                "accounts": local_accs,
                "total_articles": sum(int(a.get("saved_count") or 0) for a in local_accs),
            },
            "local_drafts": {
                "total_drafts": len(drafts),
            },
            "sogou_weixin": {
                "in_cooldown": cool_rem > 0,
                "cooldown_remaining_sec": cool_rem,
            },
        }

    def stage_article_to_brain(
        self,
        ref: str,
        *,
        apply: bool = False,
        tags: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """将已检索/精读确认的公众号推文以标准 Markdown + Frontmatter 经 lib_contribute 暂存至 brain/_inbox/agent。"""
        doc = self.read_article(ref, save=False, allow_public_fetch=False, offset=0, max_chars=50000)
        if doc.get("status") != "ok" or not str(doc.get("content") or "").strip():
            return {
                "ok": False,
                "status": doc.get("status"),
                "error": f"未能取得可供入库的完整正文：{doc.get('note') or doc.get('status')}",
            }
        title = str(doc.get("title") or ref)
        account = str(doc.get("account") or "")
        pub_time = str(doc.get("publish_time") or "")
        url = str(doc.get("url") or "")
        sha = str(doc.get("content_sha256") or "")
        aid = str(doc.get("article_id") or ref)
        md_body = (
            "---\n"
            f"title: {json.dumps(title, ensure_ascii=False)}\n"
            "doc_type: wechat-article\n"
            f"account: {json.dumps(account, ensure_ascii=False)}\n"
            f"publish_date: {json.dumps(pub_time[:10], ensure_ascii=False)}\n"
            f"publish_time: {json.dumps(pub_time, ensure_ascii=False)}\n"
            f"source_url: {json.dumps(clean_text(url), ensure_ascii=False)}\n"
            f"article_id: {json.dumps(aid, ensure_ascii=False)}\n"
            f"content_sha256: {json.dumps(sha, ensure_ascii=False)}\n"
            "---\n\n"
            f"# {title}\n\n"
            f"- 公众号：{account or '—'}\n"
            f"- 发布时间：{pub_time or '—'}\n"
            f"- 原文链接：{clean_text(url) or '—'}\n"
            f"- 文章ID：`{aid}`\n\n"
            f"{doc['content']}\n"
        )
        all_tags = ["wechat-article", *(t for t in [account] if t), *(tags or [])]
        prov = (
            note
            or f"editorial_review 推文归档（source={doc.get('source_channel')}, article_id={aid}, sha256={sha[:12]}）"
        )
        return self.brain.stage_note_to_inbox(title=title, text=md_body, tags=all_tags, note=prov, apply=apply)

    def stage_draft_to_brain(
        self,
        draft_id: str,
        *,
        apply: bool = False,
        tags: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """将已审校定稿的草稿推文正文与脱敏审稿摘要经 lib_contribute 暂存至 brain/_inbox/agent（绝不含 tempkey）。"""
        draft = self.drafts.get_draft(draft_id)
        if draft is None:
            return {"ok": False, "error": f"未在草稿库找到 {draft_id}"}
        out_dir = Path(draft["latest_output_dir"]) if draft.get("latest_output_dir") else None
        nd_path = (out_dir / "normalized_doc.json") if out_dir else None
        body = ""
        if nd_path and nd_path.is_file():
            nd = json.loads(nd_path.read_text(encoding="utf-8"))
            body = "\n\n".join(str(b.get("text") or "") for b in nd.get("blocks", []) if b.get("text"))
        if not body.strip():
            return {"ok": False, "error": f"草稿 {draft_id} 缺少可读正文快照"}

        title = str(draft.get("title") or draft_id)
        account = str(draft.get("account_name") or draft.get("organization") or "")
        rev_no = draft.get("latest_revision_no", 1)
        sha = str(draft.get("latest_snapshot_sha256") or "")
        md_body = (
            "---\n"
            f"title: {json.dumps(title, ensure_ascii=False)}\n"
            "doc_type: editorial-draft-archive\n"
            f"draft_id: {json.dumps(draft_id, ensure_ascii=False)}\n"
            f"revision_no: {rev_no}\n"
            f"account: {json.dumps(account, ensure_ascii=False)}\n"
            f"organization: {json.dumps(draft.get('organization') or '', ensure_ascii=False)}\n"
            f"content_verdict: {json.dumps(draft.get('latest_content_verdict') or '', ensure_ascii=False)}\n"
            f"snapshot_sha256: {json.dumps(sha, ensure_ascii=False)}\n"
            f"source_ref: {json.dumps(clean_text(str(draft.get('source_ref') or '')), ensure_ascii=False)}\n"
            "---\n\n"
            f"# {title}\n\n"
            f"- 草稿编号：`{draft_id}`（修订 `v{rev_no}`，状态 `{draft.get('status')}`）\n"
            f"- 账号/组织：{account or '—'}\n"
            f"- 审校结论：`{draft.get('latest_content_verdict')}`（P0:{draft.get('p0_count', 0)} / P1:{draft.get('p1_count', 0)} / P2:{draft.get('p2_count', 0)} / P3:{draft.get('p3_count', 0)}）\n"
            f"- 快照SHA-256：`{sha}`\n\n"
            "## 稿件正文\n\n"
            f"{body}\n"
        )
        all_tags = ["editorial-draft", *(t for t in [account, draft.get("organization")] if t), *(tags or [])]
        prov = note or f"editorial_review 草稿归档（draft_id={draft_id}, rev=v{rev_no}, sha256={sha[:12]}）"
        return self.brain.stage_note_to_inbox(
            title=f"审稿归档-{title}", text=md_body, tags=all_tags, note=prov, apply=apply
        )

    def export_wechat_archive(self, article_id_or_url: str, out_dir: str | Path) -> dict[str, Any]:
        """按通用公众号归档包格式导出单篇本地归档包（含 SHA-256 回执）。"""
        doc = self.read_article(article_id_or_url, save=False, allow_public_fetch=False, offset=0, max_chars=80000)
        if doc.get("status") != "ok" or not str(doc.get("content") or "").strip():
            raise ValueError(f"无法归档（status={doc.get('status')}）：{doc.get('note')}")
        aid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(doc.get("article_id") or "article"))[:120]
        content = str(doc["content"])
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        folder = Path(out_dir).resolve() / f"{aid}-{digest[:12]}"
        folder.mkdir(parents=True, exist_ok=True)
        meta_lines = "\n".join(
            [
                f"- account: {doc.get('account', '')}",
                f"- publish_time: {doc.get('publish_time', '')}",
                f"- url: {clean_text(str(doc.get('url') or ''))}",
                f"- source: {doc.get('source_channel', '')}",
            ]
        )
        files = {
            "article.txt": content,
            "article.md": f"# {doc.get('title', '')}\n\n{meta_lines}\n\n{content}\n",
            "evidence.json": json.dumps(clean_data(doc), ensure_ascii=False, indent=2) + "\n",
            "image-references.json": json.dumps({"downloaded": False, "urls": []}, ensure_ascii=False, indent=2) + "\n",
        }
        hashes: dict[str, str] = {}
        for fname, text in files.items():
            raw = text.encode("utf-8")
            (folder / fname).write_bytes(raw)
            hashes[fname] = hashlib.sha256(raw).hexdigest()
        receipt = {
            "schema": 1,
            "complete": not bool(doc.get("truncated")),
            "article_id": aid,
            "title": doc.get("title"),
            "url": clean_text(str(doc.get("url") or "")),
            "content_sha256": digest,
            "characters": len(content),
            "files": hashes,
            "images_downloaded": False,
        }
        (folder / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {**receipt, "path": str(folder)}
