"""零第三方依赖的标准 stdio MCP 服务端（JSON-RPC 2.0 / MCP 2024-11-05）。

支持两种运行模式：
- `full`（默认，本机全功能）：暴露自动审核工具 + 生产 `brain` 知识库检索 + 公众号多源检索 + 单篇精读收藏 + `_inbox` 暂存入库；
- `review-only`（独立审稿部署，如教师办公电脑 / DSH 独立工作区）：**仅暴露纯本地自动审核工具**
  （`editorial_review_run`、`editorial_review_apply_semantic`、`editorial_draft_refresh`、`editorial_rules_list`、`draft_search`、`ustc_kb_search`），
  零外部公众号归档库、零 `brain` 网关、零外部搜狗抓取依赖，严守设备与数据边界。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .knowledge import EntityKnowledgeBase
from .paths import resolve_cases_dir, resolve_kb_path, resolve_rules_dir
from .pipeline import EditorialReviewPipeline
from .report.json_exporter import clean_data, write_data
from .storage import DraftArchiveStore

SERVER_INFO_FULL = {"name": "ustc-editorial-review", "version": __version__}
SERVER_INFO_REVIEW_ONLY = {"name": "ustc-editorial-review-audit", "version": __version__}
PROTOCOL_VERSION = "2024-11-05"

REVIEW_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "editorial_review_run",
        "description": (
            "对微信公众号推文/预览链接、本地 HTML、Word(.docx) 或 Markdown 稿件执行全自动初审："
            "下载正文与全部图片、按中科大+团学+政治表述+社团名录规范离线核查、用本机浏览器模拟手机浅色/深色排版与二维码检测、"
            "生成带红框标注的证据截图与 A4 出版级 PDF/HTML/Markdown 审稿单，并自动归档至本机草稿库。"
            "返回结构化问题清单、semantic_review_packet 路径、待核配图路径及报告文件路径。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "微信公众号推文/临时预览 URL，或本机 .html / .docx / .md / .txt 文件路径",
                },
                "out_dir": {
                    "type": "string",
                    "description": "可选：本次审核输出目录；不传则自动在工作区 输出/ 或 cases/ 下按日期标题创建独立目录",
                },
                "organization": {
                    "type": "string",
                    "description": "可选：适用组织专项 ID 或名称（如 org_ustc_stgzw、社团管指委、org_ustc_qckd、org_ustc_yzjt）",
                },
                "profile_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：显式指定规则包 ID 列表",
                },
                "document_kind": {
                    "type": "string",
                    "enum": [
                        "general",
                        "event_news",
                        "event_preview",
                        "recruitment",
                        "public_notice",
                        "feature_story",
                        "summary_report",
                    ],
                    "description": "可选：稿件体裁（默认 general）",
                },
                "authorship": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "staff_original",
                        "contributed_submission",
                        "multi_contributor_compilation",
                        "authorized_reprint",
                        "official_notice",
                    ],
                    "description": "可选：稿件来源形态（默认 auto 自动识别）",
                },
                "skip_render": {"type": "boolean", "description": "是否跳过手机排版浏览器渲染（默认 false）"},
                "export_pdf": {"type": "boolean", "description": "是否生成 A4 出版级 PDF 审稿单（默认 true）"},
                "annotate_evidence": {"type": "boolean", "description": "是否生成问题位置红框圈注截图（默认 true）"},
                "draft_id": {"type": "string", "description": "可选：绑定已有草稿 ID 生成新一轮修订复审"},
                "note": {"type": "string", "description": "可选：本次审稿备注"},
            },
            "required": ["source"],
        },
    },
    {
        "name": "editorial_review_apply_semantic",
        "description": (
            "将 AI（如 DeepSeek）完成深度语义/政治导向/图文视觉复核后的结构化意见写入已有审稿快照，"
            "重新生成合并版 A4 PDF（含 AI 意见的红框圈注截图）、HTML 与 Markdown 终稿报告。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_dir": {"type": "string", "description": "editorial_review_run 返回的 snapshot_dir 路径"},
                "out_dir": {"type": "string", "description": "审稿输出目录（通常与首次运行相同）"},
                "doc_id": {"type": "string", "description": "semantic_review_packet.json 中的 doc_id"},
                "snapshot_sha256": {
                    "type": "string",
                    "description": "semantic_review_packet.json 中的 snapshot_sha256",
                },
                "issues": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "AI 深度审校发现的问题数组（每项需含 rule_id, severity, dimension, title, reason, suggestion, location）",
                },
                "reviews": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "可选：逐条语义规则的核查回执（rule_id, status='completed', evidence）",
                },
                "organization": {"type": "string", "description": "与首次运行一致的组织专项"},
                "profile_ids": {"type": "array", "items": {"type": "string"}},
                "document_kind": {"type": "string"},
                "export_pdf": {"type": "boolean", "description": "是否重导出 A4 PDF（默认 true）"},
                "annotate_evidence": {"type": "boolean", "description": "是否重绘红框圈注截图（默认 true）"},
            },
            "required": ["snapshot_dir", "out_dir", "doc_id", "snapshot_sha256", "issues"],
        },
    },
    {
        "name": "editorial_draft_refresh",
        "description": "刷新本机已入库审稿草稿（可传入改稿后的新预览链接或本地文件），仅在内容变化或 force=true 时重审并输出修订回归对比。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {"type": "string", "description": "草稿 ID（如 D-20261204-...）"},
                "new_source": {"type": "string", "description": "可选：新预览链接或新本地稿件路径"},
                "force": {"type": "boolean", "description": "内容未变时是否强制重审（默认 false）"},
                "note": {"type": "string", "description": "本次复审备注"},
            },
            "required": ["draft_id"],
        },
    },
    {
        "name": "editorial_review_summary",
        "description": (
            "获取指定草稿编号（D-...）或审稿输出目录的分层分流摘要：按结论门禁、三层作用域（本稿必改/账号模板优化/来稿原貌参考）"
            "及四类编辑部角色（主编/文案/美编/运营）输出精简待办清单与报告路径，避免读取大体积原始 JSON。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "可选：草稿 ID（如 D-20270102-...）或审稿输出目录；留空默认取最近一篇草稿",
                },
                "role": {
                    "type": "string",
                    "description": "可选：按责任角色筛选（主编 / 文案 / 美编 / 运营）",
                },
                "scope": {
                    "type": "string",
                    "enum": ["all", "article", "template", "contributor"],
                    "description": "可选：按修改作用域层级筛选（默认 all）",
                },
            },
        },
    },
    {
        "name": "editorial_rules_list",
        "description": "列出当前工作区已启用的所有审核规范包、版本、状态及知识库词库概览。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "draft_search",
        "description": "检索本机审稿草稿库（已审核过的未发布草稿推文），查看最新版本、P0–P3 计数与回归进展。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "可选：标题/正文关键词（留空则列最近草稿）"},
                "account": {"type": "string", "description": "可选：限定账号或组织"},
                "limit": {"type": "integer", "description": "返回条数（默认 20）"},
            },
        },
    },
    {
        "name": "ustc_kb_search",
        "description": "检索本机规范词库：中国科大校名/一级学院/英才班/校区/团学组织专名库、政治规范提法与涉港澳台红线词库、在册学生社团正式全称名录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "查询词（留空返回全部已收录专名）"},
                "category": {
                    "type": "string",
                    "description": "可选：college | elite_class | campus | student_org | award_program | research_unit | political | club",
                },
            },
        },
    },
]

SEARCH_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "wechat_search",
        "description": "像真人一样跨源检索：自动融合 brain 知识库（可选 MCP 网关）、本机收藏库、审稿草稿库、公众号归档库已订阅公众号与搜狗微信低频兜底，去重排序并明确回报各通道状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "主查询词（支持空格分隔多词）"},
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：多个同义词或中英文变体查询词列表",
                },
                "account": {"type": "string", "description": "可选：限定公众号名称"},
                "year": {"type": "string", "description": "可选：精确限定年份（如 2024）"},
                "start_date": {"type": "string", "description": "可选：起始日期（如 2025-01 或 2026-06-01）"},
                "end_date": {"type": "string", "description": "可选：截止日期"},
                "scope": {
                    "type": "string",
                    "enum": ["all", "brain", "local", "orangepi", "sogou", "drafts"],
                    "description": "检索范围（默认 all；brain 仅查生产知识库，orangepi 仅查已订阅公众号，drafts 仅查审稿草稿库）",
                },
                "limit": {"type": "integer", "description": "最大返回条数（默认 12，上限 30）"},
                "include_sogou": {"type": "boolean", "description": "结果偏少时是否启用搜狗微信低频兜底（默认 true）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "wechat_search_account",
        "description": "像点进某个公众号主页一样检索该号的历史文章，并回报库内时间覆盖范围；若尚未订阅则自动调用只读接口发现账号信息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": "公众号名称，如 青春科大、中国科大研究生支教团"},
                "query": {"type": "string", "description": "可选：号内筛选关键词"},
                "year": {"type": "string", "description": "可选：精确限定年份（如 2025）"},
                "start_date": {"type": "string", "description": "可选：起始日期"},
                "end_date": {"type": "string", "description": "可选：截止日期"},
                "limit": {"type": "integer", "description": "返回条数（默认 15）"},
            },
            "required": ["account"],
        },
    },
    {
        "name": "wechat_read_article",
        "description": "按需读取单篇正文（支持 brain://... 知识库文档、本机收藏库、审稿草稿库与公众号归档库缓存，零风控）；传入 save=true 可顺手收藏进本机库；遇微信 TCaptcha 立即停止不绕过。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "article_id_or_url": {
                    "type": "string",
                    "description": "检索命中返回的 brain:// 路径、article_id、draft_id、saved_id 或微信文章 URL",
                },
                "save": {"type": "boolean", "description": "是否顺手收藏入本机已存库（默认 false）"},
                "allow_public_fetch": {
                    "type": "boolean",
                    "description": "缓存未命中时是否允许单次公开直取（默认 false）",
                },
                "offset": {"type": "integer", "description": "分页字符偏移（brain:// 文档按 1-based 行号，默认 0）"},
                "max_chars": {"type": "integer", "description": "单次最大返回字符数（默认 10000）"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "收藏时附带的标签"},
                "note": {"type": "string", "description": "收藏备注"},
            },
            "required": ["article_id_or_url"],
        },
    },
    {
        "name": "stage_to_brain_inbox",
        "description": "将已检索精读的推文或已定稿的审稿草稿经知识库 MCP 网关的 lib_contribute 暂存进 brain/_inbox/agent。默认 apply=false 仅执行 dry-run plan 预演，绝不直接写入 brain/knowledge/ 或自动 finalize。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["article", "draft"],
                    "description": "入库对象类型：article（已检索/已收藏推文）或 draft（审稿草稿库中的 D-... 草稿）",
                },
                "ref": {
                    "type": "string",
                    "description": "article_id / saved_id / draft_id（如 D-20261204-...）",
                },
                "apply": {
                    "type": "boolean",
                    "description": "false（默认）仅执行 plan 预演不改 brain；true 执行 stage 暂存至 brain/_inbox/agent",
                },
                "tags": {"type": "array", "items": {"type": "string"}, "description": "可选标签列表"},
                "note": {"type": "string", "description": "可选来源/入库说明"},
            },
            "required": ["kind", "ref"],
        },
    },
    {
        "name": "wechat_list_accounts",
        "description": "列出公众号归档库已订阅的公众号清单与本机已收藏推文涉及的公众号。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "wechat_find_accounts",
        "description": "在微信中只读搜索发现新的公众号（返回名称、简介与 fakeid，不自动订阅）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "公众号名称关键词，如 中国科学技术大学学生会"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "wechat_album_fetch",
        "description": "免登录分页读取微信公众号合集（mp.weixin.qq.com/mp/appmsgalbum）跨年文章目录；遇人机验证或频控立即停止不绕过。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "album_url": {"type": "string", "description": "合集完整 URL（含 __biz 与 album_id）"},
                "max_pages": {"type": "integer", "description": "最多翻页数（默认 5，上限 20）"},
                "account": {"type": "string", "description": "可选：公众号名称提示"},
            },
            "required": ["album_url"],
        },
    },
    {
        "name": "wechat_search_status",
        "description": "查看 brain 知识库新鲜度、公众号归档库订阅数与公众号授权是否过期、本机收藏/草稿库规模及搜狗冷却状态。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

# 保持向后兼容：全量工具列表（search 工具在前，review 工具在后）
MCP_TOOLS: list[dict[str, Any]] = [*SEARCH_MCP_TOOLS, *REVIEW_MCP_TOOLS]
SERVER_INFO = SERVER_INFO_FULL


def _safe_slug(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", (text or "").strip()).strip("_")
    return cleaned[:max_len] or "draft"


def _default_output_dir(source: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = resolve_cases_dir()
    hint = Path(source).stem if not source.startswith(("http://", "https://")) else "wechat"
    return (base / f"{stamp}_{_safe_slug(hint)}").resolve()


def _summarize_pipeline_result(report: Any, out_dir: Path) -> dict[str, Any]:
    out = Path(out_dir).resolve()
    snap_dir = out / "snapshot"
    assets_dir = snap_dir / "assets"
    image_files: list[str] = []
    if assets_dir.is_dir():
        for p in sorted(assets_dir.iterdir()):
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                image_files.append(str(p))
    evidence_dir = out / "evidence"
    evidence_files = [str(p) for p in sorted(evidence_dir.glob("*.png"))] if evidence_dir.is_dir() else []

    issues_brief = [
        {
            "issue_id": i.issue_id,
            "severity": i.severity,
            "dimension": i.dimension,
            "category": i.category,
            "rule_id": i.rule_id,
            "title": i.title,
            "reason": i.reason,
            "suggestion": i.suggestion,
            "quote": i.location.quote,
            "block_id": i.location.block_id,
            "annotated_evidence_path": (
                i.evidence.get("annotated_evidence_path") or i.evidence.get("annotated_image")
                if isinstance(i.evidence, dict)
                else None
            ),
            "annotated_image": (
                i.evidence.get("annotated_evidence_path") or i.evidence.get("annotated_image")
                if isinstance(i.evidence, dict)
                else None
            ),
        }
        for i in report.issues[:60]
    ]
    return {
        "ok": True,
        "out_dir": str(out),
        "snapshot_dir": str(snap_dir),
        "doc_id": report.doc_id,
        "draft_id": report.summary.get("draft_id"),
        "revision_no": report.summary.get("revision_no"),
        "organization": report.organization,
        "document_kind": report.document_kind,
        "summary": report.summary,
        "content_verdict": report.summary.get("content_verdict"),
        "release_verdict": report.summary.get("release_verdict"),
        "verdict": report.summary.get("content_verdict"),
        "release_readiness": report.summary.get("release_verdict"),
        "issue_count": len(report.issues),
        "issues": issues_brief,
        "files": {
            "report_pdf": str(out / "audit_report.pdf")
            if report.summary.get("pdf_status") == "generated" and (out / "audit_report.pdf").is_file()
            else None,
            "report_html": str(out / "audit_report.html") if (out / "audit_report.html").is_file() else None,
            "report_md": str(out / "audit_report.md") if (out / "audit_report.md").is_file() else None,
            "report_json": str(out / "audit_report.json") if (out / "audit_report.json").is_file() else None,
            "semantic_review_packet": str(out / "semantic_review_packet.json")
            if (out / "semantic_review_packet.json").is_file()
            else None,
            "normalized_doc": str(out / "normalized_doc.json") if (out / "normalized_doc.json").is_file() else None,
        },
        "annotated_evidence_count": len(evidence_files),
        "annotated_evidence_files": evidence_files[:30],
        "downloaded_image_count": len(image_files),
        "downloaded_image_files": image_files[:30],
    }


class EditorialMCPServer:
    """无第三方依赖的 MCP 请求分发器（支持 full 与 review-only 两种边界模式）。"""

    def __init__(
        self,
        *,
        archive_dir: str | Path | None = None,
        kb_path: str | Path | None = None,
        rules_dir: str | Path | None = None,
        default_organization: str | None = None,
        mode: str = "full",
        engine: Any = None,
    ) -> None:
        if mode not in ("full", "review-only"):
            raise ValueError(f"不支持的 MCP 模式：{mode}（仅支持 full 或 review-only）")
        self.mode = mode
        self.archive_dir = archive_dir
        self.kb_path = resolve_kb_path(kb_path)
        self.rules_dir = resolve_rules_dir(rules_dir) if rules_dir is not None else None
        self.default_organization = default_organization
        self._engine = engine
        self._drafts: DraftArchiveStore | None = None

    @property
    def tools(self) -> list[dict[str, Any]]:
        return REVIEW_MCP_TOOLS if self.mode == "review-only" else MCP_TOOLS

    @property
    def server_info(self) -> dict[str, str]:
        return SERVER_INFO_REVIEW_ONLY if self.mode == "review-only" else SERVER_INFO_FULL

    @property
    def drafts(self) -> DraftArchiveStore:
        if self._engine is not None:
            return self._engine.drafts
        if self._drafts is None:
            self._drafts = DraftArchiveStore(self.archive_dir)
        return self._drafts

    @property
    def engine(self):
        if self.mode == "review-only":
            raise ValueError("当前 MCP 服务运行在 review-only（纯自动审核）模式，未启用跨源检索与外部网关工具")
        if self._engine is None:
            from .search import UnifiedWeChatSearchEngine

            self._engine = UnifiedWeChatSearchEngine(self.archive_dir)
        return self._engine

    def _search_extra_lexicons(self, query: str, category: str | None) -> dict[str, Any]:
        q = (query or "").strip().lower()
        rules_root = resolve_rules_dir(self.rules_dir)
        extra: dict[str, Any] = {}

        pol_path = rules_root / "knowledge" / "political_terms.json"
        if pol_path.is_file() and category in (None, "", "political"):
            try:
                pol = json.loads(pol_path.read_text(encoding="utf-8"))
                hits = []
                for item in pol.get("exact_replacements") or []:
                    blob = f"{item.get('bad', '')} {item.get('canonical', '')} {item.get('reason', '')}".lower()
                    if not q or q in blob:
                        hits.append(item)
                for item in pol.get("regex_rules") or []:
                    blob = f"{item.get('title', '')} {item.get('reason', '')} {item.get('suggestion', '')}".lower()
                    if not q or q in blob:
                        hits.append(item)
                if hits:
                    extra["political_terms"] = hits[:40]
            except (OSError, ValueError):
                pass

        club_path = rules_root / "knowledge" / "ustc_student_clubs.json"
        if club_path.is_file() and category in (None, "", "club"):
            try:
                cdata = json.loads(club_path.read_text(encoding="utf-8"))
                hits = []
                for item in cdata.get("clubs") or []:
                    blob = f"{item.get('canonical', '')} {item.get('category', '')} {item.get('unit', '')}".lower()
                    if not q or q in blob:
                        hits.append(item)
                if hits:
                    extra["student_clubs"] = hits[:50]
            except (OSError, ValueError):
                pass

        return extra

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        allowed = {t["name"] for t in self.tools}
        if name not in allowed:
            raise ValueError(f"当前模式（{self.mode}）未启用 MCP 工具：{name}")

        if name == "editorial_review_run":
            from .ops import run_review_auto

            source = str(args.get("source") or "").strip()
            if not source:
                raise ValueError("source 不能为空")
            explicit_out = Path(args["out_dir"]).expanduser().resolve() if args.get("out_dir") else None
            org = args.get("organization") or self.default_organization
            report, out_dir = run_review_auto(
                source,
                explicit_out,
                rules_dir=self.rules_dir,
                organization=org,
                profile_ids=args.get("profile_ids"),
                document_kind=str(args.get("document_kind") or "general"),
                authorship=str(args.get("authorship") or "auto"),
                skip_render=bool(args.get("skip_render", False)),
                export_pdf=bool(args.get("export_pdf", True)),
                annotate_evidence=bool(args.get("annotate_evidence", True)),
                archive_dir=self.archive_dir,
                draft_id=args.get("draft_id") or None,
                archive_note=str(args.get("note") or ""),
            )
            return _summarize_pipeline_result(report, out_dir)

        if name == "editorial_review_apply_semantic":
            snap_dir = Path(str(args.get("snapshot_dir") or "")).expanduser().resolve()
            out_dir = Path(str(args.get("out_dir") or "")).expanduser().resolve()
            if not snap_dir.is_dir():
                raise ValueError(f"snapshot_dir 不存在：{snap_dir}")
            sem_payload = {
                "doc_id": str(args.get("doc_id") or ""),
                "snapshot_sha256": str(args.get("snapshot_sha256") or ""),
                "issues": list(args.get("issues") or []),
                "reviews": list(args.get("reviews") or []),
            }
            sem_path = out_dir / "semantic_findings.json"
            write_data(sem_payload, sem_path)
            existing_draft_id = None
            prev_rep_file = out_dir / "audit_report.json"
            if prev_rep_file.is_file():
                try:
                    prev_rep = json.loads(prev_rep_file.read_text(encoding="utf-8"))
                    existing_draft_id = (prev_rep.get("summary") or {}).get("draft_id")
                except (OSError, ValueError):
                    pass
            org = args.get("organization") or self.default_organization
            report = EditorialReviewPipeline().run(
                None,
                out_dir,
                snapshot_dir=snap_dir,
                rules_dir=self.rules_dir,
                organization=org,
                profile_ids=args.get("profile_ids"),
                document_kind=str(args.get("document_kind") or "general"),
                semantic_findings_path=sem_path,
                export_pdf=bool(args.get("export_pdf", True)),
                annotate_evidence=bool(args.get("annotate_evidence", True)),
                archive_dir=self.archive_dir,
                auto_archive=True,
                draft_id=existing_draft_id,
                archive_note="合并 AI 深度语义与视觉复核结果",
            )
            return _summarize_pipeline_result(report, out_dir)

        if name == "editorial_review_summary":
            from .ops import build_case_summary, render_case_summary_text

            sdata = build_case_summary(
                args.get("target") or None,
                archive_dir=self.archive_dir,
                role_filter=args.get("role") or None,
                scope_filter=str(args.get("scope") or "all"),
            )
            sdata["formatted_text"] = render_case_summary_text(sdata)
            return sdata

        if name == "editorial_draft_refresh":
            return self.drafts.refresh_draft(
                str(args.get("draft_id") or ""),
                new_source=args.get("new_source") or None,
                force=bool(args.get("force", False)),
                note=str(args.get("note") or ""),
            )

        if name == "editorial_rules_list":
            root = resolve_rules_dir(self.rules_dir)
            reg = json.loads((root / "registry.json").read_text(encoding="utf-8"))
            return {
                "rules_dir": str(root),
                "revision": reg.get("revision"),
                "updated_on": reg.get("updated_on"),
                "profiles": reg.get("profiles", []),
                "knowledge_bases": reg.get("knowledge_bases", []),
                "has_student_clubs": (root / "knowledge" / "ustc_student_clubs.json").is_file(),
            }

        if name == "draft_search":
            return {
                "drafts": self.drafts.list_drafts(
                    account=args.get("account") or None,
                    query=args.get("query") or None,
                    limit=min(max(int(args.get("limit") or 20), 1), 50),
                )
            }

        if name == "ustc_kb_search":
            category = args.get("category") or None
            query = str(args.get("query") or "")
            res: dict[str, Any] = {}
            if category not in ("political", "club"):
                kb = EntityKnowledgeBase.load(self.kb_path)
                res["entries"] = kb.search(query, category=category)
            res.update(self._search_extra_lexicons(query, category))
            return res

        # 以下工具仅在 full 模式启用
        if name == "wechat_search":
            return self.engine.search(
                str(args.get("query") or ""),
                queries=args.get("queries"),
                account=args.get("account") or None,
                year=args.get("year") or None,
                start_date=args.get("start_date") or None,
                end_date=args.get("end_date") or None,
                scope=str(args.get("scope") or "all"),
                limit=min(max(int(args.get("limit") or 12), 1), 30),
                include_sogou=bool(args.get("include_sogou", True)),
            )
        if name == "wechat_search_account":
            return self.engine.search_account(
                str(args.get("account") or ""),
                query=str(args.get("query") or ""),
                year=args.get("year") or None,
                start_date=args.get("start_date") or None,
                end_date=args.get("end_date") or None,
                limit=min(max(int(args.get("limit") or 15), 1), 30),
            )
        if name == "wechat_read_article":
            return self.engine.read_article(
                str(args.get("article_id_or_url") or ""),
                save=bool(args.get("save", False)),
                allow_public_fetch=bool(args.get("allow_public_fetch", False)),
                offset=max(int(args.get("offset") or 0), 0),
                max_chars=min(max(int(args.get("max_chars") or 10000), 200), 60000),
                tags=args.get("tags"),
                note=str(args.get("note") or ""),
            )
        if name == "stage_to_brain_inbox":
            kind = str(args.get("kind") or "article").strip()
            ref = str(args.get("ref") or "").strip()
            apply = bool(args.get("apply", False))
            tags = args.get("tags")
            note = str(args.get("note") or "")
            if kind == "draft":
                return self.engine.stage_draft_to_brain(ref, apply=apply, tags=tags, note=note)
            if kind == "article":
                return self.engine.stage_article_to_brain(ref, apply=apply, tags=tags, note=note)
            raise ValueError(f"不支持的入库类型：{kind}（仅支持 article 或 draft）")
        if name == "wechat_list_accounts":
            return self.engine.list_accounts()
        if name == "wechat_find_accounts":
            return self.engine.find_accounts(str(args.get("keyword") or ""))
        if name == "wechat_album_fetch":
            return self.engine.fetch_album(
                str(args.get("album_url") or ""),
                max_pages=min(max(int(args.get("max_pages") or 5), 1), 20),
                account_hint=str(args.get("account") or ""),
            )
        if name == "wechat_search_status":
            return self.engine.health_status()
        raise ValueError(f"未知 MCP 工具：{name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        if req_id is None:
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": self.server_info,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.tools}}
        if method == "tools/call":
            params = msg.get("params") or {}
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            try:
                payload = clean_data(self.call_tool(tname, targs))
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        inp = stdin or sys.stdin
        out = stdout or sys.stdout
        for stream in (inp, out):
            if hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8")
                except (OSError, ValueError):
                    pass
        for raw_line in inp:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                out.write(json.dumps(err, ensure_ascii=False) + "\n")
                out.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
