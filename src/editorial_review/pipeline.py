"""串联冻结快照、精确规则版本和同源报告。"""

import hashlib
import json
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

from .audit import AuditContext, registry
from .audit.gate import build_report
from .audit.semantic_bridge import export_semantic_review_packet, import_semantic_findings
from .models import RenderReport
from .report import (
    write_brief_markdown,
    write_brief_pdf_report,
    write_html_report,
    write_json_report,
    write_markdown_report,
    write_pdf_report,
    write_sarif_report,
)
from .report.json_exporter import write_data
from .rules.loader import load_rule_bundle


def component(module, name):
    try:
        return getattr(import_module("." + module, __package__), name)
    except (ModuleNotFoundError, AttributeError) as exc:
        raise RuntimeError(f"所需组件 {module}.{name} 尚不可用（{exc}）") from exc


def read_reference(path):
    path = Path(path)
    if path.suffix.lower() != ".docx":
        return path.read_text(encoding="utf-8-sig")
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    return "\n".join("".join(n.text or "" for n in p.iter(ns + "t")) for p in root.iter(ns + "p"))


def acquire(source, out_dir, *, from_html=None, snapshot_dir=None, download_assets=True):
    if snapshot_dir is not None:
        return component("ingest", "load_snapshot")(snapshot_dir)
    return component("ingest", "ingest_source")(
        str(source), out_dir, from_html=from_html, download_assets=download_assets
    )


def render(doc, snapshot, out_dir, preset, skip=False):
    if skip or snapshot.status != "ok" or not (doc.sanitized_html_path or doc.assets):
        reason = "已跳过渲染" if skip else "无可回放的 HTML"
        skipped = RenderReport(doc_id=doc.doc_id, notes=[reason])
        if doc.sanitized_html_path:
            try:
                from .render.profiles import render_matrix
            except ImportError:
                return skipped
            skipped.cells = render_matrix(preset)
            for cell in skipped.cells:
                cell.reason = reason
        return skipped
    result = component("render", "render_document")(doc, out_dir, matrix_preset=preset)
    # 报告可随目录移动；二维码只记录主机和摘要，不保存私人入群路径。
    root = Path(out_dir).resolve()

    def portable(ref):
        path = Path(ref)
        return path.relative_to(root).as_posix() if path.is_absolute() and path.is_relative_to(root) else ref

    for cell in result.cells:
        cell.screenshot_paths = [portable(ref) for ref in cell.screenshot_paths]
        if cell.full_page_screenshot:
            cell.full_page_screenshot = portable(cell.full_page_screenshot)
    for item in result.animation_inspections:
        for key in ("keyframe_sheet_path", "settled_frame_path", "animated_asset_path"):
            if item.get(key):
                item[key] = portable(item[key])
    for item in result.dynamic_component_findings:
        for key in ("before_screenshot", "after_screenshot"):
            if item.get(key):
                item[key] = portable(item[key])
    for row in result.qr_scan_results:
        values = row.get("decoded")
        if isinstance(values, list):
            row["decoded"] = [
                {
                    "host": urlsplit(v).hostname if v.startswith(("https://", "http://")) else None,
                    "sha256": hashlib.sha256(v.encode()).hexdigest(),
                }
                if isinstance(v, str)
                else v
                for v in values
            ]
    return result


def semantic_review(path, doc, bundle):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if (
            raw.get("doc_id", doc.doc_id) != doc.doc_id
            or raw.get("snapshot_sha256", doc.snapshot_sha256) != doc.snapshot_sha256
        ):
            raise ValueError("外部审校结果与本稿快照不符")
    active = {r.rule_id: r for r in bundle.rules if r.mode == "semantic_llm"}
    issues = import_semantic_findings(path)
    for i in issues:
        if i.rule_id not in active:
            raise ValueError(f"外部意见引用未激活的语义规则 {i.rule_id}")
        r = active[i.rule_id]
        i.rule_status, i.rule_ref, i.dimension = r.status, r.rule_ref, r.dimension
        if i.location.quote:
            in_blocks = any(
                i.location.quote in b.text and (not i.location.block_id or b.block_id == i.location.block_id)
                for b in doc.blocks
            )
            in_metadata = (
                not i.location.block_id
                and i.location.area in ("title", "metadata")
                and any(
                    i.location.quote in str(val or "")
                    for val in (doc.metadata.title, doc.metadata.digest, doc.metadata.author)
                )
            )
            if not (in_blocks or in_metadata):
                raise ValueError("语义意见原文摘录与目标块不符")
    # 发现问题和完成整条规则的审查是两种证据；只有绑定版本的逐条回执才关闭待核项。
    complete = set()
    if isinstance(raw, dict) and raw.get("snapshot_sha256") and raw.get("doc_id") == doc.doc_id:
        for row in raw.get("reviews", []):
            if row.get("rule_id") in active and row.get("status") == "completed" and row.get("evidence"):
                complete.add(row["rule_id"])
    return issues, complete


def _extract_semantic_notes(path, doc, bundle) -> dict[str, str]:
    """提取已执行语义审查但标记为 needs_source（待线下原件/真机核实）的具体回执说明。"""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("doc_id") != doc.doc_id:
        return {}
    active = {r.rule_id for r in bundle.rules if r.mode == "semantic_llm"}
    notes: dict[str, str] = {}
    for row in raw.get("reviews") or []:
        if not isinstance(row, dict):
            continue
        rid = row.get("rule_id")
        ev = str(row.get("evidence") or "").strip()
        if rid in active and row.get("status") == "needs_source" and ev:
            notes[rid] = ev
    return notes


def _export_review_pdf(report, out, enabled):
    """只登记本轮写出的文件。旧目录里可能留着上一版的同名PDF。"""
    if not enabled:
        return "skipped"
    try:
        path = write_pdf_report(report, out / "audit_report.pdf", base_dir=out)
        write_brief_pdf_report(report, out / "audit_brief.pdf", base_dir=out)
        if path.is_file() and path.stat().st_size:
            return "generated"
    except (ImportError, OSError, RuntimeError):
        pass
    return "failed"


class EditorialReviewPipeline:
    @staticmethod
    def run(
        source,
        out_dir,
        *,
        from_html=None,
        snapshot_dir=None,
        rules_dir=None,
        profile_ids=None,
        organization=None,
        target_platform="wechat_mp",
        document_kind="general",
        download_assets=True,
        skip_render=False,
        matrix_preset="core",
        reference_doc=None,
        semantic_findings_path=None,
        authorship="auto",
        llm_provider=None,
        llm_model=None,
        llm_base_url=None,
        llm_api_key_env=None,
        enable_search_tools=False,
        annotate_evidence=True,
        save_kb_candidates=False,
        export_pdf=True,
        auto_archive=True,
        archive_dir=None,
        draft_id=None,
        raw_source_for_archive=None,
        archive_note="",
    ):
        out = Path(out_dir)
        if matrix_preset not in ("core", "full"):
            raise ValueError("未知渲染矩阵")
        explicit_org = None if organization in (None, "", "auto") else organization
        explicit_kind = None if document_kind in (None, "", "auto") else document_kind
        # 先校验显式传入的规则组合；未指定组织/体裁时待快照解析后按公众号与文本特征自动匹配。
        rules = load_rule_bundle(
            rules_dir,
            profile_ids,
            target_platform=target_platform,
            document_kind=explicit_kind or "general",
            organization=explicit_org,
        )
        snapshot = acquire(
            source,
            out / "snapshot",
            from_html=from_html,
            snapshot_dir=snapshot_dir,
            download_assets=download_assets,
        )
        doc = component("parse", "parse_snapshot")(snapshot)
        if authorship and authorship != "auto":
            from .parse.context_analyzer import analyze_document_context

            analyze_document_context(doc, authorship_override=authorship)
        doc_ctx = doc.extra.get("content_context") or {}
        inferred_org = doc_ctx.get("inferred_org_profile")
        if not inferred_org and not (doc.metadata.account_name or "").strip() and rules_dir is None:
            from .paths import resolve_workspace_default_org

            ws_default_org = resolve_workspace_default_org()
        else:
            ws_default_org = None
        inferred_kind = doc_ctx.get("inferred_document_kind") or "general"
        effective_org = explicit_org
        org_source = "explicit" if explicit_org else "common_only"
        effective_kind = explicit_kind or "general"
        kind_source = "explicit" if (explicit_kind and explicit_kind != "general") else "default"
        if explicit_kind in (None, "general") and inferred_kind != "general":
            effective_kind = inferred_kind
            kind_source = "auto_inferred"
        candidate_auto_org = inferred_org or ws_default_org
        if explicit_org is None and profile_ids is None and candidate_auto_org:
            try:
                rules = load_rule_bundle(
                    rules_dir,
                    None,
                    target_platform=target_platform,
                    document_kind=effective_kind,
                    organization=candidate_auto_org,
                )
                effective_org = candidate_auto_org
                org_source = "auto_inferred" if inferred_org else "workspace_default"
            except ValueError:
                effective_org = None
                org_source = "common_only"
        elif effective_kind != (explicit_kind or "general"):
            rules = load_rule_bundle(
                rules_dir,
                profile_ids,
                target_platform=target_platform,
                document_kind=effective_kind,
                organization=effective_org,
            )
        rendered = render(doc, snapshot, out, matrix_preset, skip_render)
        ctx = AuditContext(
            doc,
            rendered,
            rules,
            read_reference(reference_doc) if reference_doc else None,
            str(reference_doc) if reference_doc else None,
        )
        found, unknown = registry.run(ctx)
        packet_path = out / "semantic_review_packet.json"
        export_semantic_review_packet(doc, rules, found, packet_path)
        effective_semantic_path = semantic_findings_path
        if not effective_semantic_path and llm_provider:
            from .llm.semantic_runner import run_semantic_audit

            auto_findings_path = out / "semantic_findings.json"
            run_semantic_audit(
                packet_path,
                auto_findings_path,
                provider=llm_provider,
                model=llm_model,
                base_url=llm_base_url,
                api_key_env=llm_api_key_env,
                save_kb_candidates=save_kb_candidates,
                enable_search_tools=enable_search_tools,
                archive_dir=archive_dir,
            )
            effective_semantic_path = auto_findings_path
        external, complete = (
            semantic_review(effective_semantic_path, doc, rules) if effective_semantic_path else ([], set())
        )
        sem_notes = _extract_semantic_notes(effective_semantic_path, doc, rules) if effective_semantic_path else {}
        report = build_report(
            ctx,
            [*found, *external],
            unknown,
            semantic_completed=complete,
            semantic_notes=sem_notes,
        )
        report.summary["organization_source"] = org_source
        report.summary["document_kind_source"] = kind_source
        if annotate_evidence and not skip_render and rendered.cells and doc.sanitized_html_path:
            try:
                annotated_refs = component("render", "annotate_report_evidence")(doc, rendered, report, out)
                report.stats["annotated_evidence_count"] = len(annotated_refs)
            except RuntimeError:
                report.stats["annotated_evidence_count"] = 0
        else:
            report.stats["annotated_evidence_count"] = 0
        write_data(doc.to_dict(), out / "normalized_doc.json")
        write_data(rendered.to_dict(), out / "render_report.json")
        report.summary["pdf_status"] = _export_review_pdf(report, out, export_pdf)
        write_json_report(report, out / "audit_report.json")
        write_sarif_report(report, out / "audit_report.sarif.json")
        write_markdown_report(report, out / "audit_report.md")
        write_brief_markdown(report, out / "audit_brief.md")
        write_html_report(report, out / "audit_report.html")
        if auto_archive:
            from .storage import DraftArchiveStore

            store = DraftArchiveStore(archive_dir)
            receipt = store.record_audit(
                report,
                doc,
                output_dir=out,
                snapshot_dir=snapshot.snapshot_dir,
                raw_source=raw_source_for_archive or (str(source) if source else None),
                draft_id=draft_id,
                profiles_requested=profile_ids,
                reference_doc=reference_doc,
                matrix_preset=matrix_preset,
                note=archive_note,
            )
            report.stats["draft_archive"] = receipt
            report.summary["draft_id"] = receipt["draft_id"]
            report.summary["revision_no"] = receipt["revision_no"]
            report.summary["revision_diff"] = {
                "is_first_revision": receipt["diff"]["is_first_revision"],
                "content_changed": receipt["diff"]["content_changed"],
                "fixed_count": receipt["diff"]["fixed_count"],
                "new_count": receipt["diff"]["new_count"],
                "persisting_count": receipt["diff"]["persisting_count"],
            }
            write_json_report(report, out / "audit_report.json")
        return report
