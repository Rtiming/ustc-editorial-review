import argparse
import json
import sys
from pathlib import Path

from .knowledge import EntityKnowledgeBase, validate_kb
from .llm import PROVIDER_PRESETS, run_semantic_audit
from .paths import (
    check_workspace_binding,
    describe_planes,
    load_machine_config,
    resolve_kb_path,
    resolve_rules_dir,
    save_machine_config,
)
from .pipeline import EditorialReviewPipeline, acquire, component, render
from .report.json_exporter import clean_text, write_data


def parser():
    p = argparse.ArgumentParser(prog="editorial_review")
    commands = p.add_subparsers(dest="command", required=True)
    _add_review_commands(commands)
    _add_search_commands(commands)
    _add_output_commands(commands)
    _add_draft_commands(commands)
    _add_knowledge_commands(commands)
    _add_workspace_commands(commands)
    return p


def _add_review_commands(commands):
    for name in ("run", "ingest", "render", "audit"):
        c = commands.add_parser(name)
        c.add_argument(
            "--out",
            type=Path,
            required=(name != "run"),
            help="审稿输出目录（run 省略时自动在工作区 cases/ 下按“日期_账号_标题”创建独立目录）",
        )
        if name == "run":
            c.add_argument("--input", dest="input_source")
            c.add_argument("--json-summary", action="store_true", help="输出 JSON 摘要")
            c.add_argument("--brief", action="store_true", help="输出按编辑部角色与三层作用域分流的一屏式纯文本摘要")
        if name in ("run", "ingest"):
            c.add_argument("source", nargs="?" if name == "run" else None)
            c.add_argument("--from-html")
            c.add_argument("--no-download-assets", dest="download_assets", action="store_false")
        if name in ("run", "render", "audit"):
            c.add_argument("--snapshot-dir", type=Path, required=name != "run")
            c.add_argument("--matrix", dest="matrix_preset", choices=("core", "full"), default="core")
        if name in ("run", "audit"):
            c.add_argument("--rules-dir", type=Path)
            c.add_argument("--org", dest="organization")
            c.add_argument("--profiles", dest="profile_ids", nargs="+")
            c.add_argument("--platform", "--target-platform", dest="target_platform", default="wechat_mp")
            c.add_argument("--document-kind", default="general")
            c.add_argument("--skip-render", action="store_true")
            c.add_argument("--reference", dest="reference_doc")
            c.add_argument("--semantic-findings", dest="semantic_findings_path")
            c.add_argument(
                "--llm-provider",
                choices=tuple(sorted(PROVIDER_PRESETS)),
                help="直接调用外部 OpenAI 兼容模型（如 deepseek/openai/qwen/moonshot/ollama）执行语义审校与专名核查",
            )
            c.add_argument("--llm-model", help="覆盖默认模型名，例如 deepseek-chat / deepseek-reasoner")
            c.add_argument("--llm-base-url", help="自定义 OpenAI 兼容 API Base URL")
            c.add_argument("--llm-api-key-env", help="读取 API Key 的环境变量名（如 DEEPSEEK_API_KEY）")
            c.add_argument(
                "--enable-search",
                dest="enable_search_tools",
                action="store_true",
                default=False,
                help="开启 AI 审稿时的公众号历史库与专名库自动查证（DeepSeek Tool Calling）",
            )
            c.add_argument(
                "--no-annotate-evidence",
                dest="annotate_evidence",
                action="store_false",
                default=True,
                help="关闭图文圈注证据截图生成",
            )
            c.add_argument(
                "--no-pdf",
                dest="export_pdf",
                action="store_false",
                default=True,
                help="关闭 A4 出版级 PDF 审稿单导出",
            )
            c.add_argument("--archive-dir", type=Path, help="指定本地草稿库目录（默认 .local/draft_archive）")
            c.add_argument(
                "--no-archive",
                dest="auto_archive",
                action="store_false",
                default=True,
                help="关闭本次审稿自动入库",
            )
            c.add_argument("--draft-id", help="将本次审稿绑定到已有草稿 ID 生成下一修订版本")
            c.add_argument("--archive-note", default="", help="本次修订的入库备注")
            c.add_argument(
                "--save-kb-candidates",
                action="store_true",
                default=False,
                help="将 AI 核验出的可复用专名以 candidate 状态写入本地知识库",
            )
            c.add_argument(
                "--authorship",
                default="auto",
                choices=(
                    "auto",
                    "staff_original",
                    "contributed_submission",
                    "multi_contributor_compilation",
                    "authorized_reprint",
                    "official_notice",
                ),
                help="稿件创作与来源形态（默认 auto 自动识别投稿/汇编/转载/自采）",
            )
    sem = commands.add_parser("semantic", help="使用任意 OpenAI 兼容模型（如 DeepSeek）消费待审包并生成语义结果")
    sem.add_argument("--packet", type=Path, required=True, help="semantic_review_packet.json 路径")
    sem.add_argument("--out", type=Path, required=True, help="输出的 semantic_findings.json 路径")
    sem.add_argument(
        "--provider",
        default="deepseek",
        choices=tuple(sorted(PROVIDER_PRESETS)),
        help="模型提供商预设（默认 deepseek）",
    )
    sem.add_argument("--model", help="模型名称（如 deepseek-chat / deepseek-reasoner / qwen-plus）")
    sem.add_argument("--base-url", help="自定义 OpenAI 兼容 Base URL")
    sem.add_argument("--api-key-env", help="API Key 环境变量名")
    sem.add_argument("--timeout", type=float, default=120.0, help="请求超时秒数")
    sem.add_argument("--save-kb-candidates", action="store_true", default=False)
    sem.add_argument("--enable-search", dest="enable_search_tools", action="store_true", default=False)
    sem.add_argument("--archive-dir", type=Path)
    sem.add_argument("--kb-path", type=Path, default=None)

    ap_sem = commands.add_parser(
        "apply-semantic",
        help="将 semantic_findings.json 一键合并进既有审稿目录或草稿编号，重绘红框圈注图、重出 PDF 并原地续接同一 draft_id",
    )
    ap_sem.add_argument(
        "target", nargs="?", default=None, help="审稿输出目录或草稿编号 D-...（默认取当前目录或最新草稿）"
    )
    ap_sem.add_argument(
        "--findings", type=Path, dest="findings_path", help="语义结果 JSON 路径（默认取目录内 semantic_findings.json）"
    )
    ap_sem.add_argument("--out", type=Path, dest="out_dir", help="可选：另存到新输出目录（默认原地更新该案例目录）")
    ap_sem.add_argument("--org", dest="organization")
    ap_sem.add_argument("--draft-id", dest="draft_id", help="可选：显式指定续接的草稿编号 D-...")
    ap_sem.add_argument("--profiles", dest="profile_ids", nargs="+")
    ap_sem.add_argument("--document-kind")
    ap_sem.add_argument("--rules-dir", type=Path)
    ap_sem.add_argument("--archive-dir", type=Path)
    ap_sem.add_argument("--no-archive", dest="auto_archive", action="store_false", default=True)
    ap_sem.add_argument("--no-pdf", dest="export_pdf", action="store_false", default=True)
    ap_sem.add_argument("--no-annotate-evidence", dest="annotate_evidence", action="store_false", default=True)
    ap_sem.add_argument("--note", default="", help="本次语义合并的修订备注")
    ap_sem.add_argument("--brief", action="store_true", help="输出一屏式纯文本待办单")

    sum_cmd = commands.add_parser(
        "summary",
        help="按「结论门禁 × 三层作用域 × 四类编辑角色」输出一屏式审稿分流待办单（支持目录、报告路径或草稿编号）",
    )
    sum_cmd.add_argument(
        "target", nargs="?", default=None, help="审稿目录、audit_report.json 或草稿编号 D-...（省略取最近草稿）"
    )
    sum_cmd.add_argument(
        "--format", dest="fmt", choices=("text", "json"), default="text", help="输出格式（默认 text 一屏纯文本）"
    )
    sum_cmd.add_argument("--role", dest="role_filter", help="按角色筛选：主编 / 文案 / 美编 / 运营")
    sum_cmd.add_argument(
        "--scope",
        dest="scope_filter",
        choices=("all", "article", "template", "contributor"),
        default="all",
        help="按审核层级筛选：all 全部 / article 本稿必改层 / template 账号模板优化层 / contributor 来稿参考层",
    )
    sum_cmd.add_argument("--archive-dir", type=Path)


def _add_search_commands(commands):
    sr_sub = commands.add_parser(
        "search", help="像真人一样搜索、钻取、精读、收藏与入库（可选接入 brain 知识库与公众号归档库）"
    ).add_subparsers(dest="search_op", required=True)
    sr_q = sr_sub.add_parser(
        "query",
        help="跨源关键词检索（brain 知识库 + 本地已存 + 草稿库 + 公众号归档库 + 搜狗低频兜底；外部通道需在本机配置后启用）",
    )
    sr_q.add_argument("query", nargs="?", default="")
    sr_q.add_argument("--queries", nargs="+", help="多同义词/中英文变体联合检索")
    sr_q.add_argument("--account", help="限定公众号名称")
    sr_q.add_argument("--year", help="精确限定年份（如 2024，等价于 --since 2024-01-01 --until 2024-12-31）")
    sr_q.add_argument("--since", dest="start_date", help="起始日期（如 2025 或 2025-01）")
    sr_q.add_argument("--until", dest="end_date", help="截止日期（如 2026 或 2026-12）")
    sr_q.add_argument("--scope", choices=("all", "brain", "local", "orangepi", "sogou", "drafts"), default="all")
    sr_q.add_argument("--no-sogou", dest="include_sogou", action="store_false", default=True)
    sr_q.add_argument("--limit", type=int, default=15)
    sr_q.add_argument("--archive-dir", type=Path)

    sr_acc = sr_sub.add_parser("account", help="像点进公众号主页一样查看某公众号历史推文与覆盖范围")
    sr_acc.add_argument("account")
    sr_acc.add_argument("--query", default="")
    sr_acc.add_argument("--year", help="精确限定年份（如 2025）")
    sr_acc.add_argument("--since", dest="start_date")
    sr_acc.add_argument("--until", dest="end_date")
    sr_acc.add_argument("--limit", type=int, default=20)
    sr_acc.add_argument("--archive-dir", type=Path)

    sr_sync = sr_sub.add_parser(
        "sync-account", help="单会话批量同步某公众号在公众号归档库中的全部已缓存全文至本机库（零微信风控）"
    )
    sr_sync.add_argument("account")
    sr_sync.add_argument("--year")
    sr_sync.add_argument("--since", dest="start_date")
    sr_sync.add_argument("--until", dest="end_date")
    sr_sync.add_argument("--limit", type=int, default=200)
    sr_sync.add_argument("--tags", nargs="*", default=[])
    sr_sync.add_argument("--archive-dir", type=Path)

    sr_read = sr_sub.add_parser(
        "read", help="按需精读单篇正文（支持 brain:// 路径、article_id、draft_id、URL 与 --save 收藏）"
    )
    sr_read.add_argument("ref", help="brain:// 路径、article_id、draft_id、saved_id 或文章 URL")
    sr_read.add_argument("--save", action="store_true", help="将正文顺手收藏入本机库供离线秒查")
    sr_read.add_argument(
        "--allow-public-fetch", action="store_true", help="缓存未命中时允许单次公网直取（遇TCaptcha即停）"
    )
    sr_read.add_argument("--offset", type=int, default=0)
    sr_read.add_argument("--max-chars", type=int, default=12000)
    sr_read.add_argument("--tags", nargs="*", default=[])
    sr_read.add_argument("--note", default="")
    sr_read.add_argument("--archive-dir", type=Path)

    sr_imp = sr_sub.add_parser("import-html", help="将本人浏览器验证后另存的推文 HTML 导入本机已收藏库")
    sr_imp.add_argument("html_path", type=Path)
    sr_imp.add_argument("--url", dest="source_url")
    sr_imp.add_argument("--tags", nargs="*", default=[])
    sr_imp.add_argument("--note", default="从本人浏览器保存页面导入")
    sr_imp.add_argument("--archive-dir", type=Path)

    sr_stage = sr_sub.add_parser(
        "stage-to-brain",
        help="经知识库 MCP 网关的 lib_contribute 将精读推文暂存进 brain/_inbox/agent（默认 plan 预演）",
    )
    sr_stage.add_argument("ref", help="article_id / saved_id / draft_id")
    sr_stage.add_argument("--tags", nargs="*", default=[])
    sr_stage.add_argument("--note", default="")
    sr_stage.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="显式执行 stage 暂存至 brain/_inbox/agent（不传则仅 plan 预演）",
    )
    sr_stage.add_argument("--archive-dir", type=Path)

    sr_exp = sr_sub.add_parser(
        "export-archive", help="按 wechat_archive.py 兼容格式导出单篇本地归档包（含 SHA-256 回执）"
    )
    sr_exp.add_argument("ref", help="article_id / saved_id / draft_id")
    sr_exp.add_argument("--out", type=Path, required=True, help="归档导出根目录")
    sr_exp.add_argument("--archive-dir", type=Path)

    sr_accs = sr_sub.add_parser("accounts", help="列出公众号归档库已订阅公众号与本机已收藏公众号")
    sr_accs.add_argument("--archive-dir", type=Path)

    sr_find = sr_sub.add_parser("find-account", help="在微信只读搜索发现新的公众号")
    sr_find.add_argument("keyword")
    sr_find.add_argument("--archive-dir", type=Path)

    sr_alb = sr_sub.add_parser(
        "album", help="免登录抓取微信公众号合集（mp/appmsgalbum）跨年目录（支持合集URL或已保存HTML）"
    )
    sr_alb.add_argument("target", help="合集 URL（mp.weixin.qq.com/mp/appmsgalbum?...）、__biz 或本地 HTML 文件")
    sr_alb.add_argument("--album-id", help="仅当 target 为 __biz 时传入")
    sr_alb.add_argument("--max-pages", type=int, default=10, help="最多翻页数（默认 10，每页约 10 篇）")
    sr_alb.add_argument("--account", default="", help="可选：补填公众号名称")
    sr_alb.add_argument("--archive-dir", type=Path)

    sr_bf = sr_sub.add_parser(
        "fetch-browser", help="调用本机真实可见 Chrome 下载单篇/批量微信推文并入库（遇验证暂停或即停，绝不绕过）"
    )
    sr_bf.add_argument("urls", nargs="*", help="一个或多个微信公众号推文 URL")
    sr_bf.add_argument("--urls-file", type=Path, help="每行一个 URL 的文本文件")
    sr_bf.add_argument("--from-album", help="先拉取指定微信合集目录再逐篇用浏览器下载")
    sr_bf.add_argument("--max-pages", type=int, default=5, help="配合 --from-album 使用的最大合集页数")
    sr_bf.add_argument("--limit", type=int, default=10, help="单批最多下载篇数（默认 10，防止高频）")
    sr_bf.add_argument("--delay", type=float, default=5.0, help="多篇间人类节奏间隔秒数（默认 5.0s）")
    sr_bf.add_argument("--headless", action="store_true", default=False, help="无头运行（默认打开可见 Chrome 窗口）")
    sr_bf.add_argument(
        "--wait-human",
        action="store_true",
        default=False,
        help="遇微信人机验证时暂停等待本人在可见浏览器窗口手动确认后按回车继续",
    )
    sr_bf.add_argument(
        "--download-assets", action="store_true", default=False, help="同时下载正文高清图片到本地快照目录"
    )
    sr_bf.add_argument("--snapshot-root", type=Path, help="可选：保存每篇脱敏快照的根目录")
    sr_bf.add_argument("--tags", nargs="*", default=[])
    sr_bf.add_argument("--note", default="通过本机可见浏览器采集入库")
    sr_bf.add_argument("--archive-dir", type=Path)

    sr_st = sr_sub.add_parser("status", help="查看 brain 知识库、公众号归档库授权与订阅、本机库及搜狗冷却健康状态")
    sr_st.add_argument("--archive-dir", type=Path)
    sr_st.add_argument("--timeout", type=float, default=None, help="外部网关单次探活超时秒数（默认 8s）")


def _add_output_commands(commands):
    mcp_cmd = commands.add_parser("mcp", help="启动标准 stdio MCP 服务端（供 DSH/Claude/Codex/Cursor 等复用）")
    mcp_cmd.add_argument(
        "--mode",
        choices=("full", "review-only"),
        default="full",
        help="full 全量工具；review-only 仅暴露纯本地自动审核工具",
    )
    mcp_cmd.add_argument("--archive-dir", type=Path)
    mcp_cmd.add_argument("--rules-dir", type=Path, default=None)
    mcp_cmd.add_argument("--kb-path", type=Path, default=None)
    mcp_cmd.add_argument(
        "--default-org",
        dest="default_organization",
        default=None,
        help="可选：审稿工具默认组织专项（如 org_ustc_stgzw）",
    )

    pdf_cmd = commands.add_parser("pdf", help="从已有 audit_report.json 独立导出 A4 出版级 PDF 审稿单")
    pdf_cmd.add_argument("--report", type=Path, required=True, help="audit_report.json 路径")
    pdf_cmd.add_argument("--out", type=Path, required=True, help="输出的 PDF 文件路径")
    pdf_cmd.add_argument("--base-dir", type=Path, help="圈注图片与渲染截图根目录（默认取 report 所在目录）")

    mcp_cfg = commands.add_parser(
        "mcp-config",
        help="生成可交给指导老师、学生编辑或 AI 客户端粘贴的标准 MCP 配置片段（默认零外部依赖的 review-only 模式）",
    )
    mcp_cfg.add_argument("--mode", choices=("review-only", "full"), default="review-only")
    mcp_cfg.add_argument(
        "--default-org", dest="default_org", default=None, help="可选：默认组织专项（如 org_ustc_stgzw / org_ustc_xsh）"
    )
    mcp_cfg.add_argument("--client", choices=("generic", "claude", "cursor", "codex"), default="generic")
    mcp_cfg.add_argument(
        "--absolute-command",
        dest="portable",
        action="store_false",
        default=True,
        help="写入当前机器的绝对可执行路径（适用于虚拟环境未加入全局 PATH 的电脑）",
    )


def _add_draft_commands(commands):
    dr_sub = commands.add_parser("drafts", help="管理已入库审稿草稿、查看修订对比与刷新链接").add_subparsers(
        dest="draft_op", required=True
    )
    dr_list = dr_sub.add_parser("list", help="列出已入库草稿及最新修订状态")
    dr_list.add_argument("--archive-dir", type=Path)
    dr_list.add_argument(
        "--status", choices=("active", "published", "archived", "expired_link", "verification_blocked")
    )
    dr_list.add_argument("--account")
    dr_list.add_argument("--query")
    dr_list.add_argument("--limit", type=int, default=50)

    dr_show = dr_sub.add_parser("show", help="查看单篇草稿的历次修订、回归对比与刷新日志")
    dr_show.add_argument("draft_id")
    dr_show.add_argument("--archive-dir", type=Path)

    dr_search = dr_sub.add_parser("search", help="按标题/公众号/正文摘要检索已入库草稿")
    dr_search.add_argument("query")
    dr_search.add_argument("--archive-dir", type=Path)
    dr_search.add_argument("--limit", type=int, default=20)

    dr_refresh = dr_sub.add_parser("refresh", help="刷新草稿链接（或绑定新链接/文件）并在内容变化时自动重审对比")
    dr_refresh.add_argument("draft_id")
    dr_refresh.add_argument(
        "--source", dest="new_source", help="传入新预览链接（如换新 tempkey 后）或新本地文件覆盖原句柄"
    )
    dr_refresh.add_argument("--force", action="store_true", help="即使内容指纹未变也强制重跑渲染与审校")
    dr_refresh.add_argument("--out", type=Path, help="指定本次修订的输出目录（默认存放在草稿库 revisions/ 下）")
    dr_refresh.add_argument("--matrix", dest="matrix_preset", choices=("core", "full"))
    dr_refresh.add_argument("--no-download-assets", dest="download_assets", action="store_false", default=True)
    dr_refresh.add_argument("--no-annotate-evidence", dest="annotate_evidence", action="store_false", default=True)
    dr_refresh.add_argument("--no-pdf", dest="export_pdf", action="store_false", default=True)
    dr_refresh.add_argument("--llm-provider", choices=tuple(sorted(PROVIDER_PRESETS)))
    dr_refresh.add_argument("--llm-model")
    dr_refresh.add_argument("--llm-base-url")
    dr_refresh.add_argument("--llm-api-key-env")
    dr_refresh.add_argument("--enable-search", dest="enable_search_tools", action="store_true", default=False)
    dr_refresh.add_argument("--save-kb-candidates", action="store_true", default=False)
    dr_refresh.add_argument("--note", default="")
    dr_refresh.add_argument("--archive-dir", type=Path)

    dr_status = dr_sub.add_parser("status", help="更新草稿生命周期状态（如 published / archived）")
    dr_status.add_argument("draft_id")
    dr_status.add_argument(
        "status", choices=("active", "published", "archived", "expired_link", "verification_blocked")
    )
    dr_status.add_argument("--archive-dir", type=Path)

    dr_imp = dr_sub.add_parser("import-existing", help="将历史已审目录（含 audit_report.json）补录入草稿库")
    dr_imp.add_argument("output_dir", type=Path)
    dr_imp.add_argument("--source", dest="raw_source", help="可选：绑定可刷新原始链接或本地文件路径")
    dr_imp.add_argument("--draft-id")
    dr_imp.add_argument("--note", default="从已有审校目录入库")
    dr_imp.add_argument("--archive-dir", type=Path)

    dr_stage = dr_sub.add_parser(
        "stage-to-brain",
        help="经知识库 MCP 网关的 lib_contribute 将定稿草稿暂存进 brain/_inbox/agent（默认 plan 预演）",
    )
    dr_stage.add_argument("draft_id")
    dr_stage.add_argument("--tags", nargs="*", default=[])
    dr_stage.add_argument("--note", default="")
    dr_stage.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="显式执行 stage 暂存至 brain/_inbox/agent（不传则仅 plan 预演）",
    )
    dr_stage.add_argument("--archive-dir", type=Path)


def _add_knowledge_commands(commands):
    kb_sub = commands.add_parser("kb", help="查询、校验或扩充校内专名知识库").add_subparsers(
        dest="kb_op", required=True
    )
    kb_list = kb_sub.add_parser("list")
    kb_list.add_argument("--kb-path", type=Path, default=None)
    kb_list.add_argument("--category")
    kb_list.add_argument("--status", choices=("confirmed", "candidate", "retired"))

    kb_search = kb_sub.add_parser("search")
    kb_search.add_argument("query")
    kb_search.add_argument("--kb-path", type=Path, default=None)
    kb_search.add_argument("--category")

    kb_val = kb_sub.add_parser("validate")
    kb_val.add_argument("--kb-path", type=Path, default=None)

    kb_add = kb_sub.add_parser("add")
    kb_add.add_argument("--kb-path", type=Path, default=None)
    kb_add.add_argument("--entity-id", required=True)
    kb_add.add_argument("--category", required=True)
    kb_add.add_argument("--canonical", required=True)
    kb_add.add_argument("--short-names", nargs="*", default=[])
    kb_add.add_argument("--variants", nargs="*", default=[])
    kb_add.add_argument("--parent-unit")
    kb_add.add_argument("--english-name")
    kb_add.add_argument("--nuance", default="")
    kb_add.add_argument("--tags", nargs="*", default=[])
    kb_add.add_argument("--status", choices=("confirmed", "candidate"), default="candidate")
    kb_add.add_argument("--source-title")
    kb_add.add_argument("--source-url")

    sub = commands.add_parser("rules").add_subparsers(dest="operation", required=True)
    for name in ("list", "validate"):
        sub.add_parser(name).add_argument("--rules-dir", type=Path, default=None)


def _add_workspace_commands(commands):
    doc_cmd = commands.add_parser(
        "doctor", help="核验代码仓、业务工作区、规范/专名库与本机 XDG 运行态四平面及部署层级健康状态"
    )
    doc_cmd.add_argument(
        "--live", action="store_true", default=False, help="附带检测公众号归档库与 brain 知识库在线状态"
    )
    doc_cmd.add_argument("--require-workspace", action="store_true", help="要求规范库与专名库都来自当前业务工作区")
    doc_cmd.add_argument(
        "--tier",
        dest="requested_tier",
        choices=("auto", "standalone", "team", "full"),
        default="auto",
        help="按三级部署标准验收：standalone 单机基线层 / team 团队工作区与渲染PDF层 / full 全功能协同层",
    )

    ws_sub = commands.add_parser(
        "workspace", help="管理本机工作区初始化与绑定（~/.config/ustc-editorial-review/config.json）"
    ).add_subparsers(dest="ws_op", required=True)
    ws_sub.add_parser("show", help="显示当前生效的四平面路径与工作区绑定")
    ws_bind = ws_sub.add_parser("bind", help="将本机配置绑定到指定业务工作区目录（不硬编码进代码仓）")
    ws_bind.add_argument("workspace_dir", type=Path, help="含 规范库/ 或 editorial.workspace.json 的业务工作区目录")
    ws_bind.add_argument(
        "--state-dir", type=Path, help="可选：自定义本机私有运行态目录（默认 XDG ~/.local/state/ustc-editorial-review）"
    )
    ws_init = ws_sub.add_parser(
        "init",
        help="从随包公开基线一键初始化标准可交付业务工作区（含规范库、cases、防泄漏 .gitignore 及可选新组织模板）",
    )
    ws_init.add_argument("workspace_dir", type=Path, help="要初始化的新工作区目录")
    ws_init.add_argument("--org", dest="default_org", default=None, help="可选：登记该工作区默认组织规则包 ID")
    ws_init.add_argument(
        "--create-org", dest="create_org_id", default=None, help="可选：同时从模板创建新组织规则包（如 org_ustc_sist）"
    )
    ws_init.add_argument("--org-title", dest="create_org_title", default=None, help="配合 --create-org 填写的组织全称")
    ws_init.add_argument("--bind", action="store_true", default=False, help="初始化完成后立即绑定为本机默认工作区")
    ws_init.add_argument("--state-dir", type=Path, default=None, help="配合 --bind 使用的自定义私有运行态目录")
    ws_init.add_argument("--force", action="store_true", default=False, help="允许覆盖已有工作区清单与规范库")


def _workspace(args):
    if args["ws_op"] == "show":
        return describe_planes()
    if args["ws_op"] == "init":
        from .ops import init_workspace

        return init_workspace(
            args["workspace_dir"],
            default_org=args.get("default_org"),
            create_org_id=args.get("create_org_id"),
            create_org_title=args.get("create_org_title"),
            bind=bool(args.get("bind")),
            state_dir=args.get("state_dir"),
            force=bool(args.get("force")),
        )

    ws_dir = args["workspace_dir"].expanduser().resolve()
    if not ws_dir.is_dir():
        raise ValueError(f"工作区目录不存在：{ws_dir}")
    check_workspace_binding(ws_dir)
    cfg = load_machine_config(strict=True)
    cfg["workspace_dir"] = str(ws_dir)
    if args["state_dir"] is not None:
        cfg["state_dir"] = str(args["state_dir"].expanduser().resolve())
    if cfg.get("state_dir") and Path(cfg["state_dir"]).expanduser().resolve().is_relative_to(ws_dir):
        raise ValueError("草稿运行目录须在工作区外，请指定独立的 --state-dir。保留原绑定")
    saved_to = save_machine_config(cfg)
    return {"bound": True, "config_file": str(saved_to), "planes": describe_planes()}


def _doctor(args):
    from .rules.schema_check import validate_rules

    planes = describe_planes()
    rules_root = resolve_rules_dir()
    kb_file = resolve_kb_path()
    rule_errors = (
        validate_rules(rules_root)
        if (rules_root / "registry.json").is_file()
        else [f"缺少规范库 registry.json：{rules_root}"]
    )
    kb_errors = validate_kb(kb_file)
    workspace_errors = []
    try:
        load_machine_config(strict=True)
    except ValueError as error:
        workspace_errors.append(str(error))
    if planes["workspace_plane"]["rules_source"] == "invalid_manifest":
        workspace_errors.append("工作区清单无效，请修复 editorial.workspace.json")
    elif args["require_workspace"] and planes["workspace_plane"]["rules_source"] != "workspace":
        workspace_errors.append("未使用工作区的两份规则文件，请检查 workspace bind 和环境变量覆盖")
    from .ops import inspect_deployment_capabilities

    requested_tier = args.get("requested_tier") or "auto"
    deployment = inspect_deployment_capabilities(
        planes=planes,
        rules_valid=not rule_errors,
        kb_valid=not kb_errors,
        workspace_errors=workspace_errors,
        requested_tier=requested_tier,
    )
    base_ok = not (rule_errors or kb_errors or workspace_errors) and planes["state_plane"]["separated_from_workspace"]
    if requested_tier != "auto" and not deployment["tier_satisfied"]:
        base_ok = False
    result = {
        "ok": base_ok,
        "workspace_errors": workspace_errors,
        "planes": planes,
        "rules_valid": not rule_errors,
        "rules_errors": rule_errors,
        "kb_valid": not kb_errors,
        "kb_errors": kb_errors,
        "deployment": deployment,
    }
    if args.get("live"):
        from .search import UnifiedWeChatSearchEngine

        result["live_status"] = UnifiedWeChatSearchEngine().health_status()
    return result


def _rules(args):
    from .rules.schema_check import validate_rules

    root = resolve_rules_dir(args["rules_dir"])
    if args["operation"] == "list":
        return json.loads((root / "registry.json").read_text(encoding="utf-8"))["profiles"]
    errors = validate_rules(root)
    if errors:
        raise ValueError("\n".join(errors))
    return {"valid": True, "rules_dir": str(root)}


def _knowledge(args):
    op = args["kb_op"]
    kb_path = resolve_kb_path(args["kb_path"])
    if op == "validate":
        errors = validate_kb(kb_path)
        if errors:
            raise ValueError("\n".join(errors))
        return {"valid": True, "path": str(kb_path)}

    kb = EntityKnowledgeBase.load(kb_path)
    if op == "list":
        return kb.search("", category=args.get("category"), status=args.get("status"))
    if op == "search":
        return kb.search(args["query"], category=args.get("category"))

    sources = []
    if args.get("source_title") or args.get("source_url"):
        sources.append(
            {
                "title": args.get("source_title") or args.get("source_url"),
                "url": args.get("source_url") or "",
            }
        )
    return kb.upsert_entry(
        {
            "entity_id": args["entity_id"],
            "category": args["category"],
            "canonical": args["canonical"],
            "short_names": args["short_names"],
            "acceptable_variants": args["variants"],
            "parent_unit": args.get("parent_unit"),
            "english_name": args.get("english_name"),
            "nuance_note": args.get("nuance", ""),
            "tags": args["tags"],
            "status": args["status"],
            "sources": sources,
        },
        save_disk=True,
    )


def _drafts(args):
    from .storage import DraftArchiveStore

    op = args.pop("draft_op")
    archive_dir = args.pop("archive_dir")
    if op == "stage-to-brain":
        from .search import UnifiedWeChatSearchEngine

        return UnifiedWeChatSearchEngine(archive_dir).stage_draft_to_brain(**args)

    store = DraftArchiveStore(archive_dir)
    if op == "list":
        return store.list_drafts(**args)
    if op == "show":
        draft = store.get_draft(args["draft_id"])
        if draft is None:
            raise ValueError(f"未找到草稿 {args['draft_id']}")
        return draft
    if op == "search":
        return store.search_drafts(**args)
    if op == "status":
        return store.set_status(**args)
    if op == "import-existing":
        return store.import_existing_output(**args)
    if op == "refresh":
        args["out_dir"] = args.pop("out")
        return store.refresh_draft(**args)
    raise ValueError(f"未知草稿操作：{op}")


def _fetch_sources(engine, args):
    urls = list(args["urls"] or [])
    if args["urls_file"]:
        lines = args["urls_file"].read_text(encoding="utf-8").splitlines()
        urls.extend(line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#"))
    if args["from_album"]:
        album = engine.fetch_album(args["from_album"], max_pages=args["max_pages"])
        urls.extend(hit["url"] for hit in album.get("hits", []) if hit.get("url"))
    return list(dict.fromkeys(urls))[: max(1, args["limit"])]


def _search(args):
    from .search import UnifiedWeChatSearchEngine

    op = args.pop("search_op")
    engine = UnifiedWeChatSearchEngine(args.pop("archive_dir"))
    if op == "query":
        return engine.search(**args)
    if op == "account":
        return engine.search_account(**args)
    if op == "sync-account":
        return engine.sync_account_cache(**args)
    if op == "read":
        return engine.read_article(**args)
    if op == "import-html":
        return engine.import_html_article(**args)
    if op == "stage-to-brain":
        return engine.stage_article_to_brain(**args)
    if op == "export-archive":
        return engine.export_wechat_archive(args["ref"], args["out"])
    if op == "accounts":
        return engine.list_accounts()
    if op == "find-account":
        return engine.find_accounts(args["keyword"])
    if op == "album":
        return engine.fetch_album(
            args["target"], album_id=args["album_id"], max_pages=args["max_pages"], account_hint=args["account"]
        )
    if op == "fetch-browser":
        return engine.fetch_with_browser(
            _fetch_sources(engine, args),
            headless=args["headless"],
            wait_human=args["wait_human"],
            delay_sec=args["delay"],
            download_assets=args["download_assets"],
            export_snapshot_root=args["snapshot_root"],
            tags=args["tags"],
            note=args["note"],
        )
    if op == "status":
        timeout = args.get("timeout")
        return engine.health_status(probe_timeout_sec=timeout) if timeout is not None else engine.health_status()
    raise ValueError(f"未知检索操作：{op}")


def _semantic(args):
    out_data = run_semantic_audit(
        args["packet"],
        args["out"],
        provider=args["provider"],
        model=args.get("model"),
        base_url=args.get("base_url"),
        api_key_env=args.get("api_key_env"),
        timeout_sec=args["timeout"],
        save_kb_candidates=args["save_kb_candidates"],
        kb_path=args["kb_path"],
        enable_search_tools=args["enable_search_tools"],
        archive_dir=args.get("archive_dir"),
    )
    return {
        "provider": out_data["provider"],
        "model": out_data["model"],
        "issues_count": len(out_data["issues"]),
        "rejected_issues_count": len(out_data["rejected_issues"]),
        "reviews_count": len(out_data["reviews"]),
        "entity_checks_count": len(out_data["entity_checks"]),
        "search_trace_count": len(out_data.get("search_trace") or []),
        "saved_kb_candidate_ids": out_data["saved_kb_candidate_ids"],
        "out": str(args["out"]),
    }


def _pdf(args):
    from .report import write_pdf_report

    rep_path = args["report"]
    raw = json.loads(rep_path.read_text(encoding="utf-8"))
    base = args.get("base_dir") or rep_path.parent
    pdf_out = write_pdf_report(raw, args["out"], base_dir=base)
    return {"pdf_path": str(pdf_out), "bytes": pdf_out.stat().st_size}


def _review(name, args, p):
    out = args.pop("out")
    source = args.pop("source", None)
    brief = bool(args.pop("brief", False))
    if name == "render":
        snap = acquire(None, None, snapshot_dir=args["snapshot_dir"])
        doc = component("parse", "parse_snapshot")(snap)
        data = render(doc, snap, out, args["matrix_preset"])
        write_data(data.to_dict(), out / "render_report.json")
        return {"cells": len(data.cells), "replay_mode": data.replay_mode}
    if name == "ingest":
        snap = acquire(source, out, **args)
        return {"snapshot_dir": snap.snapshot_dir, "status": snap.status}
    if name == "run":
        from .ops import build_case_summary, render_case_summary_text, run_review_auto

        alternate = args.pop("input_source")
        args.pop("json_summary")
        if alternate and source and alternate != source:
            p.error("位置参数和 --input 的稿源不一致")
        source = source or alternate
        if not source and not args["snapshot_dir"]:
            p.error("需提供稿源或 --snapshot-dir")
        report, resolved_out = run_review_auto(source, out, **args)
        if brief:
            sdata = build_case_summary(resolved_out, archive_dir=args.get("archive_dir"))
            return render_case_summary_text(sdata)
        summary = dict(report.summary)
        summary["out_dir"] = str(resolved_out)
        summary["organization"] = report.organization
        summary["document_kind"] = report.document_kind
        return summary
    if not source and not args["snapshot_dir"]:
        p.error("需提供稿源或 --snapshot-dir")
    return EditorialReviewPipeline().run(source, out, **args).summary


def _apply_semantic_cli(args):
    from .ops import apply_semantic_to_case, build_case_summary, render_case_summary_text

    brief = bool(args.pop("brief", False))
    target = args.pop("target", None)
    report, dest_dir = apply_semantic_to_case(target, **args)
    if brief:
        sdata = build_case_summary(dest_dir, archive_dir=args.get("archive_dir"))
        return render_case_summary_text(sdata)
    summary = dict(report.summary)
    summary["out_dir"] = str(dest_dir)
    summary["organization"] = report.organization
    summary["document_kind"] = report.document_kind
    return summary


def _summary_cli(args):
    from .ops import build_case_summary, render_case_summary_text

    sdata = build_case_summary(
        args.get("target"),
        archive_dir=args.get("archive_dir"),
        role_filter=args.get("role_filter"),
        scope_filter=args.get("scope_filter") or "all",
    )
    if args.get("fmt") == "json":
        return sdata
    return render_case_summary_text(sdata)


def _mcp_config_cli(args):
    from .ops import generate_mcp_config

    res = generate_mcp_config(
        mode=args["mode"],
        default_org=args.get("default_org"),
        client=args["client"],
        portable=bool(args.get("portable", True)),
    )
    if args["client"] == "codex":
        return res["toml"].rstrip("\n")
    return res


_COMMANDS = {
    "rules": _rules,
    "workspace": _workspace,
    "doctor": _doctor,
    "kb": _knowledge,
    "drafts": _drafts,
    "pdf": _pdf,
    "search": _search,
    "semantic": _semantic,
    "apply-semantic": _apply_semantic_cli,
    "summary": _summary_cli,
    "mcp-config": _mcp_config_cli,
}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    p = parser()
    args = vars(p.parse_args(argv))
    name = args.pop("command")
    try:
        if name == "mcp":
            from .mcp_server import EditorialMCPServer

            EditorialMCPServer(**args).serve_stdio()
            return 0
        if name in ("run", "ingest", "render", "audit"):
            result = _review(name, args, p)
        else:
            result = _COMMANDS[name](args)
        if isinstance(result, str):
            print(result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if name == "doctor" and isinstance(result, dict) and not result["ok"] else 0
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(clean_text(str(exc)), file=sys.stderr)
        return 1
