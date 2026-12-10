"""可选的公众号归档库（`wechat-mp-research` 类）只读 MCP 的零依赖 JSON-RPC 2.0 桥接客户端。

默认不启用。使用者在本机配置 `wemp_mcp_cmd`（或环境变量 `EDITORIAL_WEMP_MCP_CMD`）指向自建的
公众号归档 MCP 服务端后才会调用（历史上该服务部署在一台 Orange Pi 上，故类名保留 OrangePi 前缀）：
- 绝不复制服务端的密码、Cookie 或数据库；
- 绝不触发订阅、刷新或写回操作，仅调用只读检索、目录、账号发现与正文读取工具；
- 命令未配置、不可达或超时时优雅降级返回 `unavailable`，不阻塞本地库与兜底通道。
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from typing import Any

from ..paths import resolve_bridge_command
from .models import ArticleDocument, ChannelReport, SearchHit, normalize_date_bound

WEMP_CMD_ENV_KEYS = ("EDITORIAL_WEMP_MCP_CMD",)
WEMP_CMD_CONFIG_KEY = "wemp_mcp_cmd"

_ALLOWED_READONLY_TOOLS = frozenset(
    {
        "search_articles",
        "search_articles_multi",
        "articles_in_range",
        "latest_articles",
        "resolve_article_references",
        "get_article",
        "article_citation",
        "list_subscriptions",
        "account_coverage",
        "find_official_accounts",
        "authorization_probe",
    }
)


def result_blocks(result: dict[str, Any]) -> list[dict[str, Any]]:
    return result.get("content") or []


def _parse_mcp_items(content_blocks: list[dict[str, Any]]) -> list[Any]:
    """解析 MCP tools/call 返回的 text content 列表（支持单 JSON 数组、多块 JSON 或纯文本）。"""
    items: list[Any] = []
    for blk in content_blocks or []:
        if blk.get("type") != "text":
            continue
        raw = str(blk.get("text") or "").strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                items.extend(parsed)
            else:
                items.append(parsed)
        except ValueError:
            items.append({"raw_text": raw})
    return items


class OrangePiWeMpBridge:
    """自建公众号归档 MCP 的轻量只读客户端（未配置命令时不启用）。"""

    def __init__(self, command: list[str] | None = None, *, timeout_sec: float = 25.0) -> None:
        if command is not None:
            self.command: list[str] | None = list(command)
        else:
            self.command = resolve_bridge_command(WEMP_CMD_ENV_KEYS, WEMP_CMD_CONFIG_KEY)
        self.timeout_sec = timeout_sec

    def call_tools_batch(
        self, calls: list[tuple[str, dict[str, Any]]]
    ) -> tuple[list[tuple[list[Any], str | None]], str | None]:
        """在单条 SSH-stdio 会话内批量执行多条只读 MCP 调用，避免高频重连触发 SSH 限流。"""
        if not calls:
            return [], None
        for name, _ in calls:
            if name not in _ALLOWED_READONLY_TOOLS:
                return [], f"拒绝调用非只读工具：{name}"
        if os.environ.get("EDITORIAL_DISABLE_ORANGEPI", "").strip() in ("1", "true", "yes"):
            return [], "已通过环境变量禁用公众号归档库桥接"
        if not self.command:
            return [], "未配置公众号归档 MCP 命令（本机配置 wemp_mcp_cmd 或环境变量 EDITORIAL_WEMP_MCP_CMD）"

        try:
            proc = subprocess.Popen(
                self.command,
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUTF8": "1",
                },  # 本地 Python MCP 子进程在 Windows 上也用 UTF-8
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            return [], f"无法启动公众号归档库桥接命令：{exc}"

        by_id: dict[int, dict[str, Any]] = {}
        deadline = time.monotonic() + max(self.timeout_sec, min(180.0, 15.0 + len(calls) * 1.5))
        # 用读线程代替 selectors：Windows 的 select 只支持 socket，不支持子进程管道
        lines: queue.Queue[str | None] = queue.Queue()
        stderr_chunks: list[str] = []

        def _pump_stdout() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        def _pump_stderr() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                stderr_chunks.append(raw)

        readers = [
            threading.Thread(target=_pump_stdout, daemon=True),
            threading.Thread(target=_pump_stderr, daemon=True),
        ]
        for reader in readers:
            reader.start()

        def _stderr_text() -> str:
            for reader in readers[1:]:
                reader.join(timeout=1.0)
            return "".join(stderr_chunks)

        try:
            assert proc.stdin is not None and proc.stdout is not None

            def _send(obj: dict[str, Any]) -> None:
                proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            def _wait_id(target_id: int) -> dict[str, Any] | None:
                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise subprocess.TimeoutExpired(self.command, self.timeout_sec)
                    try:
                        line = lines.get(timeout=min(rem, 1.0))
                    except queue.Empty:
                        continue
                    if line is None:
                        return None
                    s = line.strip()
                    if not s.startswith("{"):
                        continue
                    try:
                        msg = json.loads(s)
                    except ValueError:
                        continue
                    rid = msg.get("id")
                    if isinstance(rid, int):
                        by_id[rid] = msg
                        if rid == target_id:
                            return msg

            # 逐条同步收发并在全部回包到齐后再关 stdin，避免 FastMCP 提前遇 EOF 丢弃队列尾部请求
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "editorial-review-search", "version": "2.1"},
                    },
                }
            )
            if _wait_id(1) is None:
                proc.wait(timeout=5.0)
                stderr = _stderr_text()
                err_tail = (stderr or "").strip().splitlines()[-1:] or ["初始化无响应"]
                return [], f"公众号归档库桥接初始化失败（{err_tail[0][:120]}）"
            _send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

            for idx, (name, args) in enumerate(calls, start=2):
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args or {}},
                    }
                )
                if _wait_id(idx) is None:
                    break

            proc.stdin.close()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            stderr = _stderr_text()
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return [], f"公众号归档库批量桥接调用超时（>{self.timeout_sec:g}s）"
        except OSError as exc:
            proc.kill()
            return [], f"公众号归档库批量桥接通信异常：{exc}"

        if not any(k >= 2 for k in by_id):
            err_tail = (stderr or "").strip().splitlines()[-1:] or ["无响应输出"]
            return [], f"公众号归档库桥接未返回工具结果（{err_tail[0][:120]}）"

        results: list[tuple[list[Any], str | None]] = []
        for idx in range(2, 2 + len(calls)):
            resp = by_id.get(idx)
            if resp is None:
                results.append(([], "未收到对应批量调用响应"))
            elif "error" in resp:
                results.append(([], f"MCP 错误：{resp['error']}"))
            else:
                res = resp.get("result") or {}
                if res.get("isError"):
                    txt = " ".join(str(b.get("text") or "") for b in result_blocks(res))
                    results.append(([], txt[:200] or "工具返回错误"))
                else:
                    results.append((_parse_mcp_items(result_blocks(res)), None))
        return results, None

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[list[Any], str | None]:
        """执行单次只读 MCP 工具调用，返回 `(parsed_items, error_message)`。"""
        batch, err = self.call_tools_batch([(name, arguments or {})])
        if err:
            return [], err
        return batch[0] if batch else ([], "未收到响应")

    def _rows_to_hits(self, items: list[Any], fallback_query: str = "") -> list[SearchHit]:
        hits: list[SearchHit] = []
        for idx, raw in enumerate(items):
            if not isinstance(raw, dict):
                continue
            # search_articles_multi 可能包在 {"articles": [...]} 或直接为文章 dict
            if "articles" in raw and isinstance(raw["articles"], list):
                hits.extend(self._rows_to_hits(raw["articles"], fallback_query))
                continue
            if not raw.get("title") and not raw.get("article_id"):
                continue
            aid = str(raw.get("article_id") or raw.get("id") or f"wemp-{idx}")
            title = str(raw.get("title") or "")
            matched_q = list(raw.get("matched_queries") or ([fallback_query] if fallback_query else []))
            title_bonus = 0.25 if (fallback_query and fallback_query.lower() in title.lower()) else 0.0
            rank_decay = min(idx, 10) * 0.10
            hits.append(
                SearchHit(
                    hit_id=aid,
                    source_channel="orangepi_wemp",
                    title=title,
                    account=str(raw.get("account") or raw.get("mp_name") or ""),
                    publish_time=str(raw.get("publish_time") or ""),
                    url=str(raw.get("url") or ""),
                    article_id=aid,
                    snippet=str(raw.get("summary") or raw.get("description") or "")[:200],
                    has_full_content=bool(raw.get("has_content")),
                    matched_queries=matched_q,
                    score=max(
                        1.5,
                        2.75
                        + (0.35 if raw.get("has_content") else 0.0)
                        + 0.15 * len(matched_q)
                        + title_bonus
                        - rank_decay,
                    ),
                )
            )
        return hits

    def search(
        self,
        query: str,
        *,
        queries: list[str] | None = None,
        account: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 15,
    ) -> tuple[list[SearchHit], ChannelReport]:
        clean_queries = [q.strip() for q in (queries or []) if q and q.strip()]
        norm_start = normalize_date_bound(start_date, is_end=False)
        norm_end = normalize_date_bound(end_date, is_end=True)
        # 单查询字符串含多个空格分词（如 "六有大学生 投票"）时走 match="all"，避免单字噪声冲刷结果
        single_tokens = [tok for tok in re.split(r"[\s,，、]+", (query or "").strip()) if tok]

        if len(clean_queries) > 1:
            args: dict[str, Any] = {
                "queries": clean_queries[:8],
                "limit": min(max(limit, 1), 30),
                "match": "any",
            }
            if account:
                args["account"] = account
            if norm_start:
                args["start_date"] = norm_start
            if norm_end:
                args["end_date"] = norm_end
            items, err = self.call_tool("search_articles_multi", args)
        elif not clean_queries and len(single_tokens) > 1:
            args = {
                "queries": single_tokens[:6],
                "limit": min(max(limit, 1), 30),
                "match": "all",
            }
            if account:
                args["account"] = account
            if norm_start:
                args["start_date"] = norm_start
            if norm_end:
                args["end_date"] = norm_end
            items, err = self.call_tool("search_articles_multi", args)
        elif (norm_start or norm_end) and not query.strip():
            args = {"limit": min(max(limit, 1), 200)}
            if norm_start:
                args["start_date"] = norm_start
            if norm_end:
                args["end_date"] = norm_end
            if account:
                args["account"] = account
            items, err = self.call_tool("articles_in_range", args)
        elif account and not query.strip():
            items, err = self.call_tool("latest_articles", {"account": account, "limit": min(max(limit, 1), 200)})
        else:
            args = {"keyword": (clean_queries[0] if clean_queries else query).strip(), "limit": min(max(limit, 1), 30)}
            if account:
                args["account"] = account
            if norm_start:
                args["start_date"] = norm_start
            if norm_end:
                args["end_date"] = norm_end
            items, err = self.call_tool("search_articles", args)

        if err:
            return [], ChannelReport("orangepi_wemp", "unavailable", 0, err)
        hits = self._rows_to_hits(items, query)
        if account:
            exact = [h for h in hits if h.account == account]
            if exact:
                hits = exact
        return hits[:limit], ChannelReport(
            "orangepi_wemp",
            "ok",
            len(hits[:limit]),
            "已检索公众号归档库",
        )

    def fetch_cached_articles_batch(
        self,
        article_ids: list[str],
        *,
        max_chars: int = 60000,
    ) -> tuple[list[ArticleDocument], str | None]:
        """在单次 stdio 会话内批量拉取公众号归档库已归档正文（强制 fetch_if_missing=False，零微信风控）。"""
        calls = [
            (
                "get_article",
                {
                    "article_id": aid,
                    "fetch_if_missing": False,
                    "offset": 0,
                    "max_chars": max_chars,
                    "refresh_backend": False,
                },
            )
            for aid in article_ids
        ]
        results, err = self.call_tools_batch(calls)
        if err:
            return [], err
        docs: list[ArticleDocument] = []
        for aid, (items, ierr) in zip(article_ids, results):
            if ierr:
                docs.append(ArticleDocument(status="error", source_channel="orangepi_wemp", article_id=aid, note=ierr))
                continue
            data = next((x for x in items if isinstance(x, dict)), None)
            if not data:
                docs.append(
                    ArticleDocument(
                        status="not_found", source_channel="orangepi_wemp", article_id=aid, note="未找到缓存"
                    )
                )
                continue
            st = str(data.get("status") or ("ok" if data.get("content") else "not_found"))
            if st not in ("ok", "verification_required", "expired", "not_found", "content_unavailable"):
                st = "error"
            docs.append(
                ArticleDocument(
                    status=st,
                    source_channel="orangepi_wemp",
                    article_id=str(data.get("article_id") or aid),
                    title=str(data.get("title") or ""),
                    account=str(data.get("account") or ""),
                    publish_time=str(data.get("publish_time") or ""),
                    url=str(data.get("url") or ""),
                    content=str(data.get("content") or ""),
                    content_sha256=str(data.get("content_sha256") or ""),
                    total_chars=int(data.get("total_chars") or len(str(data.get("content") or ""))),
                    truncated=bool(data.get("content_truncated")),
                    next_offset=data.get("next_offset"),
                    note="批量命中公众号归档库已归档正文" if st == "ok" else st,
                )
            )
        return docs, None

    def authorization_probe(self) -> tuple[dict[str, Any], str | None]:
        items, err = self.call_tool("authorization_probe", {})
        if err:
            return {}, err
        return next((x for x in items if isinstance(x, dict)), {}), None

    def get_article(
        self,
        article_id_or_url: str,
        *,
        fetch_if_missing: bool = False,
        offset: int = 0,
        max_chars: int = 12000,
    ) -> ArticleDocument:
        items, err = self.call_tool(
            "get_article",
            {
                "article_id": article_id_or_url,
                "fetch_if_missing": fetch_if_missing,
                "offset": offset,
                "max_chars": max_chars,
                "refresh_backend": False,
            },
        )
        if err:
            return ArticleDocument(status="error", source_channel="orangepi_wemp", note=err)
        data = next((x for x in items if isinstance(x, dict)), None)
        if not data:
            return ArticleDocument(
                status="not_found", source_channel="orangepi_wemp", note="公众号归档库中未找到该文章"
            )
        st = str(data.get("status") or ("ok" if data.get("content") else "not_found"))
        if st not in ("ok", "verification_required", "expired", "not_found", "content_unavailable"):
            st = "error"
        return ArticleDocument(
            status=st,
            source_channel="orangepi_wemp",
            article_id=str(data.get("article_id") or article_id_or_url),
            title=str(data.get("title") or ""),
            account=str(data.get("account") or ""),
            publish_time=str(data.get("publish_time") or ""),
            url=str(data.get("url") or ""),
            content=str(data.get("content") or ""),
            content_sha256=str(data.get("content_sha256") or ""),
            total_chars=int(data.get("total_chars") or len(str(data.get("content") or ""))),
            truncated=bool(data.get("content_truncated")),
            next_offset=data.get("next_offset"),
            note=str(data.get("message") or data.get("note") or ("命中公众号归档库已归档正文" if st == "ok" else st)),
        )

    def list_subscriptions(self) -> tuple[list[dict[str, Any]], str | None]:
        items, err = self.call_tool("list_subscriptions", {})
        if err:
            return [], err
        return [x for x in items if isinstance(x, dict) and x.get("name")], None

    def account_coverage(
        self, account: str, *, start_date: str | None = None, end_date: str | None = None
    ) -> tuple[dict[str, Any], str | None]:
        args: dict[str, Any] = {"account": account}
        if start_date:
            args["start_date"] = start_date
        if end_date:
            args["end_date"] = end_date
        items, err = self.call_tool("account_coverage", args)
        if err:
            return {}, err
        return next((x for x in items if isinstance(x, dict)), {}), None

    def find_official_accounts(self, keyword: str) -> tuple[list[dict[str, Any]], str | None]:
        items, err = self.call_tool("find_official_accounts", {"keyword": keyword})
        if err:
            return [], err
        out: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item, dict):
                if isinstance(item.get("accounts"), list):
                    out.extend(a for a in item["accounts"] if isinstance(a, dict))
                else:
                    out.append(item)
        return out, None
