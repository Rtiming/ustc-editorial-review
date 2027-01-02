"""便捷审稿编排、分层待办摘要与三级可交付部署支撑模块。

保持零本机路径硬编码、零私人服务耦合，所有入口同时供 CLI 与 MCP 服务端复用：
1. 免填 `--out` 的智能案例目录命名与一键初审（`run_review_auto`）；
2. 两步式 AI 语义审校原地合并与草稿修订续接（`apply_semantic_to_case`）；
3. 按「结论门禁 × 三层作用域 × 四类责任角色」分流的一屏式审稿摘要（`build_case_summary` / `render_case_summary_text`）；
4. 面向外部教师、学生组织与跨机交接的标准工作区初始化（`init_workspace`）、MCP 配置生成（`generate_mcp_config`）与三级部署体检（`inspect_deployment_capabilities`）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import __version__
from .paths import (
    WORKSPACE_MARKER,
    baseline_rules_dir,
    check_workspace_binding,
    describe_planes,
    load_machine_config,
    resolve_bridge_command,
    resolve_cases_dir,
    resolve_state_dir,
    save_machine_config,
)
from .pipeline import EditorialReviewPipeline, acquire, component
from .report.triage import VERDICT_LABELS, build_triage_summary
from .storage import DraftArchiveStore

_ACCOUNT_SHORT_LABELS: dict[str, str] = {
    "中国科学技术大学学生会": "校学生会",
    "中国科大学生会": "校学生会",
    "中国科大研究生支教团": "研支团",
    "中国科学技术大学研究生支教团": "研支团",
    "青春科大": "青春科大",
    "中国科学技术大学校学生社团管理指导委员会": "社团管指委",
}

_WORKSPACE_GITIGNORE = """# 本机临时文件与私有运行态（严禁同步或入库）
.DS_Store
Thumbs.db
*.tmp
.staging_*
.local/
refresh_handles/
*.sqlite3
*.sqlite3-wal
*.sqlite3-shm
"""


def _clean_slug(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t｜]+', "_", (text or "").strip())
    cleaned = re.sub(r"[\s_]+", "_", cleaned).strip("._-")
    return cleaned[:max_len].strip("._-")


def auto_case_output_dir(
    doc: Any,
    *,
    cases_dir: Path | None = None,
    source_hint: str = "",
    now: datetime | None = None,
) -> Path:
    """按「日期_账号或稿源_标题简称」在工作区 cases/ 下生成可读、不冲突的审稿输出目录。"""
    base = (cases_dir or resolve_cases_dir()).resolve()
    stamp = (now or datetime.now()).strftime("%Y%m%d")
    acc_raw = (getattr(doc.metadata, "account_name", "") or "").strip()
    acc_short = _ACCOUNT_SHORT_LABELS.get(acc_raw) or _clean_slug(acc_raw, 12)
    title_slug = _clean_slug(getattr(doc.metadata, "title", "") or "", 22)
    if not title_slug and source_hint and not source_hint.startswith(("http://", "https://")):
        title_slug = _clean_slug(Path(source_hint).stem, 22)
    parts = [stamp]
    if acc_short:
        parts.append(acc_short)
    parts.append(title_slug or getattr(doc, "doc_id", "draft")[:8])
    folder_name = "_".join(parts)
    candidate = base / folder_name
    if not candidate.exists():
        return candidate
    for idx in range(2, 100):
        alt = base / f"{folder_name}_v{idx}"
        if not alt.exists():
            return alt
    return base / f"{folder_name}_{uuid4().hex[:6]}"


def _relocate_snapshot_dir(staged_snap: Path, final_snap: Path) -> None:
    final_snap.parent.mkdir(parents=True, exist_ok=True)
    if final_snap.exists():
        shutil.rmtree(final_snap)
    shutil.move(str(staged_snap), str(final_snap))
    meta_path = final_snap / "snapshot_meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                meta["snapshot_dir"] = str(final_snap.resolve())
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass


def run_review_auto(
    source: str | None,
    out_dir: Path | None = None,
    **kwargs: Any,
) -> tuple[Any, Path]:
    """执行初审流水线；省略 `out_dir` 时自动先采集解析并落入规范命名的案例目录。"""
    snap_arg = kwargs.get("snapshot_dir")
    if out_dir is not None:
        resolved_out = Path(out_dir).expanduser().resolve()
        report = EditorialReviewPipeline().run(source, resolved_out, **kwargs)
        return report, resolved_out

    cases_root = resolve_cases_dir()
    cases_root.mkdir(parents=True, exist_ok=True)
    if snap_arg is not None:
        snap = acquire(None, None, snapshot_dir=Path(snap_arg).expanduser().resolve())
        doc = component("parse", "parse_snapshot")(snap)
        resolved_out = auto_case_output_dir(doc, cases_dir=cases_root, source_hint=str(source or ""))
        report = EditorialReviewPipeline().run(source, resolved_out, **kwargs)
        return report, resolved_out

    staging_root = cases_root / f".staging_{os.getpid()}_{uuid4().hex[:8]}"
    try:
        staged_snap_dir = staging_root / "snapshot"
        snap = acquire(
            source,
            staged_snap_dir,
            from_html=kwargs.get("from_html"),
            download_assets=kwargs.get("download_assets", True),
        )
        doc = component("parse", "parse_snapshot")(snap)
        resolved_out = auto_case_output_dir(doc, cases_dir=cases_root, source_hint=str(source or ""))
        final_snap = resolved_out / "snapshot"
        _relocate_snapshot_dir(staged_snap_dir, final_snap)
    finally:
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)

    run_kwargs = dict(kwargs)
    run_kwargs["snapshot_dir"] = final_snap
    run_kwargs.setdefault("raw_source_for_archive", str(source) if source else None)
    report = EditorialReviewPipeline().run(source, resolved_out, **run_kwargs)
    return report, resolved_out


def resolve_case_report_target(
    target: str | Path | None = None,
    *,
    archive_dir: str | Path | None = None,
) -> tuple[Path, dict[str, Any], dict[str, Any] | None]:
    """将草稿编号（D-...）、案例目录、audit_report.json 路径或缺省值解析为 `(case_dir, report_dict, draft_record)`。"""
    raw = str(target or "").strip()
    store = DraftArchiveStore(archive_dir)

    if not raw:
        cwd_rep = Path.cwd() / "audit_report.json"
        if cwd_rep.is_file():
            data = json.loads(cwd_rep.read_text(encoding="utf-8"))
            did = (data.get("summary") or {}).get("draft_id")
            return cwd_rep.parent.resolve(), data, (store.get_draft(did) if did else None)
        recent = store.list_drafts(limit=1)
        if not recent:
            raise ValueError("未指定审稿目录或草稿编号，且当前本机草稿库为空")
        raw = recent[0]["draft_id"]

    p = Path(raw).expanduser()
    if p.is_file() and p.name.endswith(".json"):
        data = json.loads(p.read_text(encoding="utf-8"))
        did = (data.get("summary") or {}).get("draft_id")
        return p.parent.resolve(), data, (store.get_draft(did) if did else None)
    if p.is_dir():
        rep_file = p / "audit_report.json"
        if not rep_file.is_file():
            raise ValueError(f"目录中未找到 audit_report.json：{p}")
        data = json.loads(rep_file.read_text(encoding="utf-8"))
        did = (data.get("summary") or {}).get("draft_id")
        return p.resolve(), data, (store.get_draft(did) if did else None)

    draft = store.get_draft(raw)
    if draft is not None:
        latest_dir = Path(str(draft.get("latest_output_dir") or "")).expanduser()
        rep_file = latest_dir / "audit_report.json"
        if not rep_file.is_file():
            raise ValueError(f"草稿 {raw} 的最新输出目录缺少 audit_report.json：{latest_dir}")
        return latest_dir.resolve(), json.loads(rep_file.read_text(encoding="utf-8")), draft

    raise ValueError(f"未找到对应的审稿目录、报告文件或草稿编号：{raw}")


def apply_semantic_to_case(
    target: str | Path | None = None,
    *,
    findings_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    organization: str | None = None,
    profile_ids: list[str] | None = None,
    document_kind: str | None = None,
    rules_dir: str | Path | None = None,
    archive_dir: str | Path | None = None,
    draft_id: str | None = None,
    auto_archive: bool = True,
    export_pdf: bool = True,
    annotate_evidence: bool = True,
    note: str = "",
) -> tuple[Any, Path]:
    """将 AI 语义审校结果（semantic_findings.json）原地或跨目录合并至既有快照，自动续接同一 draft_id。"""
    case_dir, prev_report, draft_rec = resolve_case_report_target(target, archive_dir=archive_dir)
    snap_dir = case_dir / "snapshot"
    if not snap_dir.is_dir() and draft_rec and draft_rec.get("revisions"):
        last_snap = Path(str(draft_rec["revisions"][-1].get("snapshot_dir") or ""))
        if last_snap.is_dir():
            snap_dir = last_snap
    if not snap_dir.is_dir():
        raise ValueError(f"缺少可回放的脱敏快照目录：{case_dir / 'snapshot'}")

    sem_file = Path(findings_path).expanduser().resolve() if findings_path else (case_dir / "semantic_findings.json")
    if not sem_file.is_file():
        raise ValueError(f"未找到语义审校结果文件：{sem_file}")

    dest_dir = Path(out_dir).expanduser().resolve() if out_dir else case_dir
    prev_summary = prev_report.get("summary") or {}
    inherited_draft_id = draft_id or prev_summary.get("draft_id") or (draft_rec or {}).get("draft_id")
    inherited_org = organization or prev_report.get("organization")
    inherited_kind = document_kind or prev_report.get("document_kind") or "general"
    inherited_platform = prev_report.get("target_platform") or "wechat_mp"

    report = EditorialReviewPipeline().run(
        None,
        dest_dir,
        snapshot_dir=snap_dir,
        rules_dir=rules_dir,
        profile_ids=profile_ids,
        organization=inherited_org,
        target_platform=inherited_platform,
        document_kind=inherited_kind,
        semantic_findings_path=sem_file,
        annotate_evidence=annotate_evidence,
        export_pdf=export_pdf,
        auto_archive=auto_archive,
        archive_dir=archive_dir,
        draft_id=inherited_draft_id,
        archive_note=note or "合并深度语义与专名查证结果",
    )
    return report, dest_dir


def build_case_summary(
    target: str | Path | None = None,
    *,
    archive_dir: str | Path | None = None,
    role_filter: str | None = None,
    scope_filter: str = "all",
) -> dict[str, Any]:
    """构建面向编辑部/指导教师的一屏式分层分流摘要。"""
    case_dir, rep, draft = resolve_case_report_target(target, archive_dir=archive_dir)
    triage = build_triage_summary(rep)
    summary = rep.get("summary") or {}
    meta = rep.get("metadata_snapshot") or {}
    draft_id = summary.get("draft_id") or (draft or {}).get("draft_id")
    rev_no = summary.get("revision_no") or (draft or {}).get("latest_revision_no")

    enriched = triage["enriched_issues"]
    if role_filter:
        rf = role_filter.strip()
        enriched = [i for i in enriched if rf in i["triage"]["owner_role"]]
    if scope_filter and scope_filter != "all":
        scope_alias = {
            "article": "article_edit",
            "article_edit": "article_edit",
            "template": "template_level",
            "template_level": "template_level",
            "contributor": "contributor_voice",
            "contributor_voice": "contributor_voice",
        }
        wanted = scope_alias.get(scope_filter, scope_filter)
        enriched = [i for i in enriched if i["triage"]["scope"] == wanted]

    actionable_by_role: dict[str, list[dict[str, Any]]] = {}
    for item in enriched:
        prio = item["triage"]["priority"]
        if prio not in ("P0", "P1", "P2"):
            continue
        role = item["triage"]["owner_role"]
        loc = item.get("location") or {}
        ev = item.get("evidence") or {}
        actionable_by_role.setdefault(role, []).append(
            {
                "issue_id": item.get("issue_id"),
                "priority": prio,
                "category_label": item["triage"]["category_label"],
                "scope": item["triage"]["scope"],
                "scope_label": item["triage"]["scope_label"],
                "title": item.get("title"),
                "block_id": loc.get("block_id"),
                "quote": (loc.get("quote") or "")[:90],
                "suggestion": item.get("suggestion"),
                "before": item.get("before"),
                "after": item.get("after"),
                "evidence_image": str(case_dir / ev["annotated_evidence_path"])
                if isinstance(ev, dict) and ev.get("annotated_evidence_path")
                else None,
            }
        )

    pdf_ready = summary.get("pdf_status") == "generated" and (case_dir / "audit_report.pdf").is_file()
    brief_pdf_ready = summary.get("pdf_status") == "generated" and (case_dir / "audit_brief.pdf").is_file()
    files = {
        "case_dir": str(case_dir),
        "brief_pdf": str(case_dir / "audit_brief.pdf") if brief_pdf_ready else None,
        "brief_md": str(case_dir / "audit_brief.md") if (case_dir / "audit_brief.md").is_file() else None,
        "report_pdf": str(case_dir / "audit_report.pdf") if pdf_ready else None,
        "report_html": str(case_dir / "audit_report.html") if (case_dir / "audit_report.html").is_file() else None,
        "report_md": str(case_dir / "audit_report.md") if (case_dir / "audit_report.md").is_file() else None,
        "report_json": str(case_dir / "audit_report.json"),
        "semantic_packet": str(case_dir / "semantic_review_packet.json")
        if (case_dir / "semantic_review_packet.json").is_file()
        else None,
    }
    refresh_cmd = (
        f'editorial-review drafts refresh "{draft_id}" --source "<改稿文件或新预览链接>"' if draft_id else None
    )
    content_v = summary.get("content_verdict", "")
    release_v = summary.get("release_verdict", "")
    return {
        "title": rep.get("document_title") or meta.get("title") or "",
        "account_name": meta.get("account_name") or "",
        "organization": rep.get("organization"),
        "organization_source": summary.get("organization_source")
        or ("explicit" if rep.get("organization") else "common_only"),
        "document_kind": rep.get("document_kind") or "general",
        "draft_id": draft_id,
        "revision_no": rev_no,
        "snapshot_sha256": rep.get("snapshot_sha256"),
        "content_verdict": content_v,
        "content_verdict_label": VERDICT_LABELS.get(content_v, content_v),
        "release_verdict": release_v,
        "release_verdict_label": VERDICT_LABELS.get(release_v, release_v),
        "reasons": summary.get("reasons") or [],
        "priority_counts": triage["priority_counts"],
        "scope_counts": triage["scope_counts"],
        "owner_breakdown": triage["owner_breakdown"],
        "actionable_by_role": actionable_by_role,
        "unverified_required_count": sum(1 for u in (rep.get("unverified") or []) if u.get("required")),
        "pending_human_gates_count": sum(
            1 for g in (rep.get("human_gates") or []) if g.get("required") and g.get("status") == "pending"
        ),
        "files": files,
        "refresh_command": refresh_cmd,
    }


def render_case_summary_text(data: dict[str, Any], *, fmt: str = "text") -> str:
    """将 `build_case_summary` 渲染为简洁易读的终端纯文本或 Markdown 分流清单。"""
    pc = data["priority_counts"]
    sc = data["scope_counts"]
    org_txt = data["organization"] or "通用规范（无专项）"
    if data.get("organization_source") == "auto_inferred" and data["organization"]:
        org_txt = f"{data['organization']}（自动匹配）"
    draft_txt = f"{data['draft_id']} rev {data['revision_no']}" if data.get("draft_id") else "未入库"

    lines = [
        f"稿件：{data['title'] or '（无标题）'}",
        f"账号：{data['account_name'] or '—'} ｜ 规则层：{org_txt} ｜ 体裁：{data['document_kind']} ｜ 草稿：{draft_txt}",
        f"结论：内容审校={data['content_verdict_label']}({data['content_verdict']}) ｜ 发布门禁={data['release_verdict_label']}({data['release_verdict']})",
        (
            f"分级：P0阻断 {pc['P0']} · P1必改 {pc['P1']} · P2复核 {pc['P2']} · P3优化 {pc['P3']} · Info {pc['Info']}"
            f" ｜ 层级：本稿改动 {sc['article_edit']} · 账号模板层 {sc['template_level']} · 来稿参考层 {sc['contributor_voice']}"
        ),
    ]
    if data.get("reasons"):
        lines.append(
            f"门禁待办：{'；'.join(data['reasons'])}（待核必检项 {data['unverified_required_count']}，待签人工门禁 {data['pending_human_gates_count']}）"
        )

    lines.append("")
    if not data["actionable_by_role"]:
        lines.append("发前必办（P0–P2）：无开放必改或复核项。")
    else:
        lines.append("发前必办（P0–P2 按角色与层级分流）：")
        for role, items in data["actionable_by_role"].items():
            lines.append(f"[{role}]（共 {len(items)} 项）")
            for it in items:
                tag = (
                    "模板层"
                    if it["scope"] == "template_level"
                    else ("来稿层" if it["scope"] == "contributor_voice" else "本稿层")
                )
                loc = f" ({it['block_id']})" if it.get("block_id") else ""
                q_hint = ""
                if not loc and it.get("quote"):
                    short_q = re.sub(r"\s+", " ", str(it["quote"])).strip()[:22]
                    if short_q and short_q not in str(it.get("title") or ""):
                        q_hint = f"「{short_q}」"
                lines.append(
                    f"  - {it['priority']} {it['issue_id']} [{tag}·{it['category_label']}]{loc} {it['title']}{q_hint}"
                )
                if it.get("before") and it.get("after"):
                    b_short = str(it["before"])[:36] + ("…" if len(str(it["before"])) > 36 else "")
                    a_short = str(it["after"])[:42] + ("…" if len(str(it["after"])) > 42 else "")
                    lines.append(f"    改写：{b_short} -> {a_short}")
                elif it.get("suggestion"):
                    s_short = str(it["suggestion"]).strip()
                    if len(s_short) > 72:
                        s_short = s_short[:70].rstrip("，、；。") + "…"
                    lines.append(f"    改法：{s_short}")

    lines.append("")
    fdict = data["files"]
    lines.append(f"输出目录：{fdict['case_dir']}")
    if fdict.get("brief_pdf"):
        lines.append(f"一页简版PDF：{fdict['brief_pdf']}")
    if fdict.get("report_pdf"):
        lines.append(f"完整A4审稿单：{fdict['report_pdf']}")
    if fdict.get("report_html"):
        lines.append(f"交互工作台：{fdict['report_html']}")
    if data.get("refresh_command"):
        lines.append(f"改稿复审：{data['refresh_command']}")
    return "\n".join(lines)


def init_workspace(
    target_dir: str | Path,
    *,
    default_org: str | None = None,
    create_org_id: str | None = None,
    create_org_title: str | None = None,
    bind: bool = False,
    state_dir: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """从随包公开基线规范库一键初始化标准可交付业务工作区（Tier 2 团队/教师独立部署）。"""
    ws = Path(target_dir).expanduser().resolve()
    rules_dest = ws / "规范库"
    cases_dest = ws / "cases"
    marker = ws / WORKSPACE_MARKER

    if marker.exists() and not force:
        raise ValueError(f"目标目录已存在 {WORKSPACE_MARKER}，如需覆盖初始化请显式传入 --force：{ws}")

    ws.mkdir(parents=True, exist_ok=True)
    cases_dest.mkdir(parents=True, exist_ok=True)
    if rules_dest.exists():
        if not force:
            raise ValueError(f"目标目录已存在 规范库/，避免误覆盖已有团队规则（如需重置请加 --force）：{rules_dest}")
        shutil.rmtree(rules_dest)
    shutil.copytree(baseline_rules_dir(), rules_dest)

    created_profile_path: str | None = None
    if create_org_id:
        if not re.fullmatch(r"org_[a-z0-9_]{2,32}", create_org_id):
            raise ValueError("自定义组织规则包 ID 须以 org_ 开头且仅含小写字母、数字和下划线（如 org_ustc_sist）")
        org_title = (create_org_title or create_org_id).strip()
        tpl_path = rules_dest / "profiles" / "org_template.json"
        tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
        tpl["profile_id"] = create_org_id
        tpl["title"] = f"{org_title}推文与新闻稿审核专项"
        tpl["revision"] = "0.1.0"
        tpl["status"] = "draft"
        tpl["extends"] = ["common_editorial@1.2.0", "ustc_campus_media@1.1.0", "platform_wechat_mp@1.2.0"]
        tpl.setdefault("scope", {})["organizations"] = [org_title]
        for rule in tpl.get("rules", []):
            if isinstance(rule.get("rule_id"), str):
                rule["rule_id"] = rule["rule_id"].replace("org.example.", f"org.{create_org_id.removeprefix('org_')}.")
        out_prof = rules_dest / "profiles" / f"{create_org_id}.json"
        out_prof.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        created_profile_path = str(out_prof)

        reg_path = rules_dest / "registry.json"
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        if not any(p.get("profile_id") == create_org_id for p in reg.get("profiles", [])):
            reg.setdefault("profiles", []).append(
                {
                    "profile_id": create_org_id,
                    "title": tpl["title"],
                    "layer": "organization",
                    "revision": "0.1.0",
                    "status": "draft",
                    "path": f"profiles/{create_org_id}.json",
                }
            )
            reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    effective_default_org = default_org or create_org_id
    manifest = {
        "schema_version": 1,
        "workspace_id": _clean_slug(ws.name, 40) or "editorial-review-workspace",
        "rules_dir": "规范库",
        "kb_path": "规范库/knowledge/ustc_entities.json",
        "cases_dir": "cases",
        "default_org": effective_default_org,
        "initialized_from_version": __version__,
        "note": "业务工作区仅同步规范库与审稿记录；本机配置与草稿数据库独立存放在 XDG/APPDATA 私有目录。",
    }
    marker.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    gitignore = ws / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(_WORKSPACE_GITIGNORE, encoding="utf-8")

    check_workspace_binding(ws)

    bound_config: str | None = None
    if bind:
        cfg = load_machine_config(strict=True)
        cfg["workspace_dir"] = str(ws)
        if state_dir is not None:
            resolved_state = Path(state_dir).expanduser().resolve()
            if resolved_state.is_relative_to(ws):
                raise ValueError("草稿运行目录须在工作区外，请指定独立的 --state-dir")
            cfg["state_dir"] = str(resolved_state)
        elif cfg.get("state_dir") and Path(cfg["state_dir"]).expanduser().resolve().is_relative_to(ws):
            raise ValueError("现有本机配置的 state_dir 位于新工作区内，请先指定外部 --state-dir")
        bound_config = str(save_machine_config(cfg))

    return {
        "initialized": True,
        "workspace_dir": str(ws),
        "manifest_file": str(marker),
        "rules_dir": str(rules_dest),
        "cases_dir": str(cases_dest),
        "default_org": effective_default_org,
        "created_org_profile": created_profile_path,
        "bound": bool(bind),
        "config_file": bound_config,
    }


def generate_mcp_config(
    *,
    mode: str = "review-only",
    default_org: str | None = None,
    client: str = "generic",
    portable: bool = True,
) -> dict[str, Any]:
    """生成标准化、可交接给外部教师或编辑部电脑的 MCP 客户端配置片段。"""
    if mode not in ("review-only", "full"):
        raise ValueError("MCP 模式仅支持 review-only 或 full")
    cmd = "editorial-review"
    if not portable:
        which_bin = shutil.which("editorial-review")
        cmd = which_bin or sys.executable
    args = (
        ["mcp", "--mode", mode]
        if cmd.endswith("editorial-review") or cmd.endswith("editorial-review.exe")
        else [
            "-m",
            "editorial_review",
            "mcp",
            "--mode",
            mode,
        ]
    )
    if default_org:
        args.extend(["--default-org", default_org])

    server_key = "editorial-review" if mode == "review-only" else "editorial-review-full"
    entry = {"command": cmd, "args": args}
    if client == "codex":
        args_toml = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
        toml_snippet = f"[mcp_servers.{server_key}]\ncommand = {json.dumps(cmd)}\nargs = [{args_toml}]\n"
        return {"mode": mode, "client": client, "server_name": server_key, "toml": toml_snippet, "entry": entry}
    return {
        "mcpServers": {
            server_key: entry,
        }
    }


def _check_chromium_ready() -> tuple[bool, str]:
    if importlib.util.find_spec("playwright") is None:
        return False, "未安装 playwright 包（pip install 'ustc-editorial-review[render]'）"
    # 离线快速检查常见 Playwright 浏览器缓存目录或系统 Chrome，不启动子进程以保持 <50ms 响应
    candidates: list[Path] = []
    env_pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_pw and env_pw != "0":
        candidates.append(Path(env_pw).expanduser())
    if sys.platform == "darwin":
        candidates.append(Path.home() / "Library/Caches/ms-playwright")
        sys_chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if sys_chrome.is_file():
            has_SysChrome = True
        else:
            has_SysChrome = False
    elif sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
        candidates.append(local_app / "ms-playwright")
        has_SysChrome = bool(shutil.which("chrome") or shutil.which("msedge"))
    else:
        candidates.append(Path.home() / ".cache/ms-playwright")
        has_SysChrome = bool(
            shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        )

    for root in candidates:
        if root.is_dir() and any(root.glob("chromium-*")):
            return True, f"已就绪（{root}）"
    if has_SysChrome:
        return True, "已检测到系统浏览器（建议同时运行 python -m playwright install chromium 以获得一致离线渲染）"
    return False, "未检测到 Playwright Chromium（请运行 python -m playwright install chromium）"


def inspect_deployment_capabilities(
    *,
    planes: dict[str, Any] | None = None,
    rules_valid: bool = True,
    kb_valid: bool = True,
    workspace_errors: list[str] | None = None,
    requested_tier: str = "auto",
) -> dict[str, Any]:
    """评估当前机器满足三级部署模型中的哪一层，并给出缺失项修复命令。

    三级可交付部署模型：
    - `standalone`（Tier 1 · 零配置单机即用层）：代码包 + 随包公开基线规范库 + 可选渲染/DOCX，开箱审稿；
    - `team`（Tier 2 · 团队/指导老师独立工作区层）：Tier 1 + 绑定独立业务工作区 + 完整离线视觉/PDF渲染 + `review-only` MCP；
    - `full`（Tier 3 · 全功能协同层）：Tier 2 + 外部语义模型密钥或只读知识库/公众号归档检索桥。
    """
    pl = planes or describe_planes()
    ws_errors = list(workspace_errors or [])
    has_docx = importlib.util.find_spec("docx") is not None
    has_pw = importlib.util.find_spec("playwright") is not None
    has_cv2 = importlib.util.find_spec("cv2") is not None
    has_np = importlib.util.find_spec("numpy") is not None
    chrom_ok, chrom_note = _check_chromium_ready()
    render_ready = has_pw and has_cv2 and has_np and chrom_ok

    llm_envs = [
        k
        for k in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "DASHSCOPE_API_KEY", "MOONSHOT_API_KEY", "OPENROUTER_API_KEY")
        if os.environ.get(k, "").strip()
    ]
    has_brain_cmd = resolve_bridge_command(("EDITORIAL_BRAIN_MCP_CMD",), "brain_mcp_cmd") is not None
    has_wemp_cmd = resolve_bridge_command(("EDITORIAL_WEMP_MCP_CMD",), "wemp_mcp_cmd") is not None

    ws_plane = pl["workspace_plane"]
    state_sep = bool(pl["state_plane"]["separated_from_workspace"])
    tier1_ok = bool(rules_valid and kb_valid and state_sep and not ws_errors)
    tier2_ok = bool(
        tier1_ok
        and ws_plane["rules_source"] == "workspace"
        and ws_plane["manifest_exists"]
        and render_ready
        and has_docx
    )
    tier3_ok = bool(tier2_ok and (bool(llm_envs) or has_brain_cmd or has_wemp_cmd))

    if tier3_ok:
        detected = "full"
    elif tier2_ok:
        detected = "team"
    elif tier1_ok:
        detected = "standalone"
    else:
        detected = "unready"

    remediations: list[str] = []
    if not has_docx or not (has_pw and has_cv2 and has_np):
        remediations.append('python -m pip install -e ".[render,docx]"')
    if not chrom_ok:
        remediations.append("python -m playwright install chromium")
    if ws_plane["rules_source"] != "workspace" or not ws_plane["manifest_exists"]:
        remediations.append('editorial-review workspace init "./审稿工作区" --bind')

    tier_satisfied = True
    if requested_tier == "standalone":
        tier_satisfied = tier1_ok
    elif requested_tier == "team":
        tier_satisfied = tier2_ok
    elif requested_tier == "full":
        tier_satisfied = tier3_ok

    return {
        "detected_tier": detected,
        "requested_tier": requested_tier,
        "tier_satisfied": tier_satisfied,
        "tiers": {
            "standalone": {"ok": tier1_ok, "label": "Tier 1 零配置单机基线层"},
            "team": {"ok": tier2_ok, "label": "Tier 2 团队/教师独立工作区层（含视觉渲染与PDF）"},
            "full": {"ok": tier3_ok, "label": "Tier 3 全功能模型与检索协同层"},
        },
        "capabilities": {
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "docx_support": has_docx,
            "render_packages": has_pw and has_cv2 and has_np,
            "chromium_ready": chrom_ok,
            "chromium_detail": chrom_note,
            "pdf_export_ready": render_ready,
            "llm_env_present": bool(llm_envs),
            "llm_env_names": llm_envs,
            "brain_bridge_configured": has_brain_cmd,
            "wemp_bridge_configured": has_wemp_cmd,
            "state_dir": str(resolve_state_dir()),
        },
        "recommended_actions": remediations,
    }
