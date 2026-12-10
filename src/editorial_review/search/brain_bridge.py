"""可选的外部知识库（brain）MCP 网关桥接：只读检索与 `_inbox` 合规暂存。

默认不启用。使用者在本机配置 `brain_mcp_cmd`（或环境变量 `EDITORIAL_BRAIN_MCP_CMD`）指向一个
提供 `lib_search` / `lib_read` / `lib_contribute` 工具的 stdio MCP 服务端后才会调用：
1. 只经该命令的 stdio 通道通信，不复制任何密钥或远端索引；
2. 查询仅调用 `lib_search` / `lib_read`，将知识库中的官文、通知与制度纳入统一检索面；
3. 入库仅调用 `lib_contribute`（默认 `op="plan"` 预演；显式 `--apply` 才 `op="stage"` 暂存进 `_inbox`），
   不调用 `lib_finalize`，正式归位须由知识库维护者审阅。
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

from ..paths import resolve_bridge_command
from ..report.json_exporter import clean_text
from .models import ArticleDocument, ChannelReport, SearchHit, normalize_date_bound

BRAIN_CMD_ENV_KEYS = ("EDITORIAL_BRAIN_MCP_CMD",)
BRAIN_CMD_CONFIG_KEY = "brain_mcp_cmd"

_ALLOWED_BRAIN_TOOLS = frozenset({"lib_search", "lib_read", "lib_contribute", "lib_freshness", "lib_meta"})


class BrainLibraryBridge:
    """外部知识库 MCP 网关的零依赖 JSON-RPC 2.0 客户端（未配置命令时不启用）。"""

    def __init__(self, command: list[str] | None = None, *, timeout_sec: float = 30.0) -> None:
        if command is not None:
            self.command: list[str] | None = list(command)
        else:
            self.command = resolve_bridge_command(BRAIN_CMD_ENV_KEYS, BRAIN_CMD_CONFIG_KEY)
        self.timeout_sec = timeout_sec

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str | None]:
        if name not in _ALLOWED_BRAIN_TOOLS:
            return None, f"拒绝调用未授权网关工具：{name}"
        if os.environ.get("EDITORIAL_DISABLE_BRAIN", "").strip() in ("1", "true", "yes"):
            return None, "已通过环境变量禁用 brain 知识库桥接"
        if not self.command:
            return None, "未配置 brain 知识库 MCP 命令（本机配置 brain_mcp_cmd 或环境变量 EDITORIAL_BRAIN_MCP_CMD）"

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
            return None, f"无法启动 brain 知识库 MCP 桥接：{exc}"

        try:
            assert proc.stdin is not None and proc.stdout is not None
            payload = (
                "\n".join(
                    [
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "initialize",
                                "params": {
                                    "protocolVersion": "2024-11-05",
                                    "capabilities": {},
                                    "clientInfo": {"name": "editorial-brain-bridge", "version": "2.0"},
                                },
                            },
                            ensure_ascii=False,
                        ),
                        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": name, "arguments": arguments or {}},
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n"
            )
            stdout, stderr = proc.communicate(payload, timeout=self.timeout_sec)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None, f"知识库 MCP 网关调用超时（>{self.timeout_sec:g}s）"
        except OSError as exc:
            proc.kill()
            return None, f"知识库 MCP 网关通信异常：{exc}"

        call_resp = None
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == 2:
                call_resp = msg
                break

        if call_resp is None:
            tail = (stderr or "").strip().splitlines()[-1:] or ["无输出"]
            return None, f"知识库 MCP 网关未返回结果（{tail[0][:120]}）"
        if "error" in call_resp:
            return None, f"MCP 错误：{call_resp['error']}"
        res = call_resp.get("result") or {}
        text = "".join(str(b.get("text") or "") for b in (res.get("content") or []) if b.get("type") == "text").strip()
        if res.get("isError"):
            return None, text[:240] or "网关工具返回错误"
        if not text:
            return {}, None
        try:
            parsed = json.loads(text)
            return (parsed if isinstance(parsed, dict) else {"data": parsed}), None
        except ValueError:
            return {"text": text}, None

    def search(
        self,
        query: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        category: str | None = None,
        dept: str | None = None,
        path_prefix: str | None = None,
        mode: str | None = None,
        limit: int = 10,
    ) -> tuple[list[SearchHit], ChannelReport]:
        q = (query or "").strip()
        if not q:
            return [], ChannelReport("brain_library", "skipped", 0, "空查询词跳过 brain 知识库检索")
        args: dict[str, Any] = {"query": q, "limit": min(max(limit, 1), 30)}
        norm_start = normalize_date_bound(start_date, is_end=False)
        norm_end = normalize_date_bound(end_date, is_end=True)
        if norm_start:
            args["date_from"] = norm_start
        if norm_end:
            args["date_to"] = norm_end
        if category:
            args["category"] = category
        if dept:
            args["dept"] = dept
        if path_prefix:
            args["path_prefix"] = path_prefix
        if mode in ("bm25", "vector", "hybrid"):
            args["mode"] = mode

        data, err = self.call_tool("lib_search", args)
        if err or data is None:
            return [], ChannelReport("brain_library", "unavailable", 0, err or "brain 网关不可达")
        rows = data.get("results") or []
        hits: list[SearchHit] = []
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            bpath = str(row.get("path") or "")
            if not bpath:
                continue
            ref = f"brain://{bpath}"
            title = str(row.get("title") or bpath.rsplit("/", 1)[-1])
            dept_or_cat = str(row.get("dept") or row.get("category") or "brain知识库")
            snippet = str(row.get("snippet") or "").replace("[", "").replace("]", "")[:200]
            # 将网关混合排序位置映射到与公众号归档库 / 本地库同量纲的跨源可比分，避免单一通道垄断前列
            title_bonus = 0.25 if q.lower() in title.lower() else 0.0
            tier_bonus = 0.10 if bpath.startswith("knowledge/") else 0.0
            rank_decay = min(idx, 10) * 0.10
            norm_score = max(1.6, 3.20 + title_bonus + tier_bonus - rank_decay)
            hits.append(
                SearchHit(
                    hit_id=ref,
                    source_channel="brain_library",
                    title=title,
                    account=dept_or_cat,
                    publish_time=str(row.get("publish_date") or ""),
                    url=str(row.get("source_url") or ref),
                    article_id=ref,
                    snippet=snippet,
                    has_full_content=True,
                    matched_queries=[q],
                    score=norm_score,
                    extra={
                        "brain_path": bpath,
                        "doc_type": row.get("doc_type"),
                        "category": row.get("category"),
                        "suffix": row.get("suffix"),
                    },
                )
            )
        return hits[:limit], ChannelReport(
            "brain_library",
            "ok",
            len(hits[:limit]),
            f"已检索 brain 知识库（{data.get('filters', {}).get('mode', 'hybrid')}）",
        )

    def read_file(
        self,
        brain_path: str,
        *,
        offset_line: int = 1,
        limit_lines: int = 250,
        section: str | None = None,
    ) -> ArticleDocument:
        rel = (brain_path or "").strip().removeprefix("brain://").lstrip("/")
        if not rel:
            return ArticleDocument(status="error", source_channel="brain_library", note="缺少 brain 相对路径")
        args: dict[str, Any] = {"path": rel, "offset": max(1, offset_line), "limit": limit_lines}
        if section:
            args["section"] = section
        data, err = self.call_tool("lib_read", args)
        if err or data is None:
            return ArticleDocument(
                status="error", source_channel="brain_library", article_id=f"brain://{rel}", note=err or "读取失败"
            )
        content = str(data.get("content") or data.get("text") or "")
        truncated = bool(data.get("truncated") or data.get("has_more"))
        title = str(data.get("title") or "").strip()
        src_url = f"brain://{rel}"
        if content:
            for ln in content.splitlines()[:25]:
                s = ln.strip()
                if not title and s.startswith("# "):
                    title = s[2:].strip()
                elif not title and s.lower().startswith("title:"):
                    title = s.split(":", 1)[1].strip().strip("\"'")
                elif s.lower().startswith(("source:", "source_url:")):
                    cand = s.split(":", 1)[1].strip().strip("\"'")
                    if cand.startswith(("http://", "https://")):
                        src_url = cand
        return ArticleDocument(
            status="ok" if content else "not_found",
            source_channel="brain_library",
            article_id=f"brain://{rel}",
            title=title or rel.rsplit("/", 1)[-1],
            account="brain知识库",
            url=src_url,
            content=content,
            total_chars=len(content),
            truncated=truncated,
            next_offset=(offset_line + limit_lines) if truncated else None,
            note="通过知识库 MCP 网关 lib_read 读取",
        )

    def stage_note_to_inbox(
        self,
        *,
        title: str,
        text: str,
        tags: list[str] | None = None,
        note: str = "",
        apply: bool = False,
    ) -> dict[str, Any]:
        """按现有 brain 入库合同调用 lib_contribute：默认 plan 预演，显式 apply=True 才暂存进 brain/_inbox/agent。"""
        clean_body = clean_text(text)
        clean_title = clean_text(title).strip()[:80] or "未命名入库记录"
        tag_str = ",".join(dict.fromkeys(str(t).strip() for t in (tags or []) if str(t).strip()))
        args: dict[str, Any] = {
            "op": "stage" if apply else "plan",
            "dry_run": not apply,
            "title": clean_title,
            "text": clean_body,
            "note": clean_text(note) or "editorial_review 归档入库",
        }
        if tag_str:
            args["tags"] = tag_str
        data, err = self.call_tool("lib_contribute", args)
        if err or data is None:
            return {
                "ok": False,
                "mode": "stage" if apply else "plan",
                "error": err or "lib_contribute 调用失败",
            }
        return {
            "ok": True,
            "mode": "stage" if apply else "plan",
            "staged_to_inbox": bool(apply),
            "gateway_response": data,
            "next_action": (
                "已暂存至 brain/_inbox/agent（尚未写入 knowledge/）；核对后由知识库维护者按其流程归位并刷新索引。"
                if apply
                else "当前为 plan 预演模式，未修改 brain；确认无误后附加 --apply 执行暂存至 brain/_inbox/agent。"
            ),
        }
