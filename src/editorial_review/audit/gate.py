from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

from ..models import VALID_DIMENSIONS, VALID_SEVERITIES, AuditReport, HumanGateItem, UnverifiedItem
from .base import pending


def merge_issues(issues):
    groups = {}
    for item in issues:
        groups.setdefault(item.fingerprint, []).append(item)
    merged = []
    for group in groups.values():
        primary = min(group, key=lambda x: (x.state != "confirmed", VALID_SEVERITIES.index(x.severity)))
        for item in group:
            for loc in [item.location, *item.related_locations]:
                if loc != primary.location and loc not in primary.related_locations:
                    primary.related_locations.append(loc)
        merged.append(primary)
    merged.sort(
        key=lambda x: (
            VALID_SEVERITIES.index(x.severity),
            x.location.paragraph_index or 0,
            x.rule_id,
            x.fingerprint,
        )
    )
    for i, item in enumerate(merged, 1):
        item.issue_id = f"F-{i:03}"
    return merged


def _absorb_subsumed_preflight_issues(issues):
    """当深度语义审校已对同一引文给出更严重的升级结论时，折叠同位置的离线疑似初筛项，避免重复提醒。"""
    preflight_categories = {"anonymous_direct_quote"}
    semantic_high = [
        item
        for item in issues
        if item.executor == "semantic_llm" and item.severity in ("blocker", "major") and item.location.quote
    ]
    if not semantic_high:
        return issues
    kept = []
    for item in issues:
        if item.executor != "semantic_llm" and item.category in preflight_categories and item.state == "suspected":
            q = item.location.quote or ""
            matched_sem = next(
                (
                    sem
                    for sem in semantic_high
                    if sem.location.block_id == item.location.block_id
                    and q
                    and (q in sem.location.quote or sem.location.quote in q)
                ),
                None,
            )
            if matched_sem is not None:
                subsumed = list(matched_sem.evidence.get("subsumed_preflight_rules") or [])
                if item.rule_ref not in subsumed:
                    subsumed.append(item.rule_ref)
                matched_sem.evidence = {**matched_sem.evidence, "subsumed_preflight_rules": subsumed}
                continue
        kept.append(item)
    return kept


def build_report(ctx, issues, unverified, *, semantic_completed=()):
    doc, bundle = ctx.doc, ctx.rule_bundle
    issues = merge_issues(_absorb_subsumed_preflight_issues(issues))
    unknown = list(unverified)
    if doc.coverage.get("body") in ("partial", "unavailable"):
        unknown.append(
            UnverifiedItem("", "release_readiness", "source.body", True, "未取得完整正文", "补齐本期稿件快照")
        )
    if doc.coverage.get("images") in ("partial", "unavailable") and any(
        r.mode == "render_visual" and "images_and_qr" in r.check_ref for r in bundle.rules
    ):
        unknown.append(
            UnverifiedItem("", "layout_visual", "source.images", True, "图片像素覆盖不足", "补齐缺失素材并重新渲染")
        )
    gates = []
    for r in bundle.rules:
        if r.mode == "semantic_llm" and r.rule_id not in semantic_completed:
            unknown.append(
                pending(
                    r,
                    "语义规则尚未逐条核验",
                    "按待审包核对本期证据",
                    required=r.params.get("required", True),
                )
            )
        if r.mode == "human_gate":
            roles = r.params.get("roles") or (
                ["初审", "复审", "终审"] if "three_review" in r.check_ref else ["责任审核人"]
            )
            for role in roles:
                gates.append(
                    HumanGateItem(
                        f"H-{len(gates) + 1:03}",
                        r.statement,
                        r.rule_id,
                        role,
                        required=r.params.get("required", True),
                    )
                )
    for issue in issues:
        if issue.severity in ("major", "blocker") and (issue.state != "confirmed" or issue.rule_status != "confirmed"):
            r = next((r for r in bundle.rules if r.rule_id == issue.rule_id), None)
            if r and issue.resolution == "open":
                unknown.append(pending(r, issue.issue_id + " 的适用性或事实待核", "人工复核原文与依据"))
    unknown = list({(u.rule_id, u.reason, u.required): u for u in unknown}.values())
    for i, u in enumerate(unknown, 1):
        u.item_id = f"U-{i:03}"
    opened = [i for i in issues if i.resolution in ("open", "reopened")]
    confirmed = [i for i in opened if i.state == "confirmed" and i.rule_status == "confirmed"]
    content = "pass"
    if any(i.severity == "blocker" for i in confirmed):
        content = "blocked"
    elif any(i.severity == "major" and i.state == "confirmed" for i in opened):
        content = "needs_revision"
    elif any(i.severity == "minor" for i in opened):
        content = "pass_with_warnings"
    reasons = []
    if any(u.required for u in unknown):
        reasons.append("必检项缺少证据")
    if any(g.required for g in gates):
        reasons.append("必需的人工签发尚无回执")
    if bundle.profile_conflicts:
        reasons.append("存在未决规则冲突")
    severity = Counter(i.severity for i in issues)
    dimensions = Counter(i.dimension for i in issues)
    coverage = dict(doc.coverage)
    cells = ctx.render_report.cells if ctx.render_report else []
    visual = (
        "complete"
        if cells and all(c.status == "ok" for c in cells)
        else ("partial" if any(c.status in ("ok", "partial") for c in cells) else "unavailable")
    )
    if not cells and doc.source_kind in ("markdown", "text", "docx") and not doc.sanitized_html_path:
        visual = "not_applicable"
    coverage["mobile_layout"] = visual
    dark = [c for c in cells if c.color_scheme == "dark"]
    coverage["dark_mode"] = (
        "complete"
        if dark and all(c.status == "ok" for c in dark)
        else "partial"
        if any(c.status in ("partial", "ok") for c in dark)
        else "not_applicable"
        if visual == "not_applicable"
        else "unavailable"
    )
    return AuditReport(
        run_id=str(uuid4()),
        generated_at=datetime.now(timezone.utc).isoformat(),
        doc_id=doc.doc_id,
        source_kind=doc.source_kind,
        source_ref=doc.source_ref,
        snapshot_sha256=doc.snapshot_sha256,
        document_title=doc.metadata.title,
        target_platform=bundle.target_platform,
        document_kind=bundle.document_kind,
        organization=bundle.organization,
        profiles_applied=bundle.profiles_applied,
        profile_conflicts=bundle.profile_conflicts,
        summary=dict(
            content_verdict=content,
            release_verdict="incomplete" if reasons and content != "blocked" else content,
            severity_counts={k: severity[k] for k in VALID_SEVERITIES},
            dimension_counts={k: dimensions[k] for k in VALID_DIMENSIONS},
            issue_count=len(issues),
            reasons=reasons,
        ),
        coverage=coverage,
        metadata_snapshot=doc.metadata.to_dict(),
        content_context=dict(doc.extra.get("content_context", {})),
        stats={
            **doc.stats,
            "characters": len(doc.full_text.replace("\n", "")),
            "estimated_reading_minutes": round(len(doc.full_text) / 350, 1),
            "browser_version": ctx.render_report.browser_version if ctx.render_report else "",
            "replay_mode": ctx.render_report.replay_mode if ctx.render_report else "skipped",
            "animated_asset_count": len(ctx.render_report.animation_inspections) if ctx.render_report else 0,
            "dynamic_capture_count": len(ctx.render_report.dynamic_component_findings) if ctx.render_report else 0,
        },
        render_matrix=[c.to_dict() for c in cells],
        animation_inspections=list(ctx.render_report.animation_inspections) if ctx.render_report else [],
        dynamic_component_findings=list(ctx.render_report.dynamic_component_findings) if ctx.render_report else [],
        kb_matches=list(doc.extra.get("kb_matches", [])),
        entity_verification_queue=list(doc.extra.get("entity_verification_queue", [])),
        issues=issues,
        unverified=unknown,
        human_gates=gates,
        semantic_packet_ref="semantic_review_packet.json",
    )
