import json
from pathlib import Path

from ..models import VALID_DIMENSIONS, VALID_SEVERITIES, AuditIssue
from ..report.json_exporter import clean_data, write_data
from .base import make_fingerprint


def export_semantic_review_packet(doc, rule_bundle, existing_issues, out_path):
    rules = [
        {
            "rule_id": r.rule_id,
            "rule_ref": r.rule_ref,
            "statement": r.statement,
            "params": r.params,
            "source_refs": r.source_refs,
            "dimension": r.dimension,
            "status": r.status,
        }
        for r in rule_bundle.rules
        if r.mode == "semantic_llm"
    ]
    context = doc.extra.get("content_context") or {}
    guidance = context.get("editorial_guidance") or ""
    kb_matches = doc.extra.get("kb_matches") or []
    entity_queue = doc.extra.get("entity_verification_queue") or []
    write_data(
        {
            "doc_id": doc.doc_id,
            "snapshot_sha256": doc.snapshot_sha256,
            "content_context": context,
            "kb_path": "规范库/knowledge/ustc_entities.json",
            "kb_matches": kb_matches,
            "entity_verification_queue": entity_queue,
            "rules": rules,
            "instructions": (
                "逐条核对，每项意见附原文位置与本期来源。证据不足登记为待核。"
                "对 entity_verification_queue 中的未入库专名与嘉宾职称，请优先对照官方主页或本期原件核实；"
                "可长期复用的校内院系、英才班或组织词条可在 entity_checks 中标记 reusable_for_kb 并附 kb_candidate 供沉淀入库。"
                + (f" 语境提示：{guidance}" if guidance else "")
            ),
            "blocks": [
                {
                    "block_id": b.block_id,
                    "paragraph_index": b.paragraph_index,
                    "dom_selector": b.dom_selector,
                    "provenance": b.extra.get("provenance", "editorial_frame"),
                    "contributor_label": b.extra.get("contributor_label"),
                    "text": b.text,
                }
                for b in doc.blocks
            ],
            "existing_issues": [
                {
                    "fingerprint": i.fingerprint,
                    "rule_id": i.rule_id,
                    "title": i.title,
                    "location": i.location.to_dict(),
                }
                for i in existing_issues
            ],
        },
        out_path,
    )


def import_semantic_findings(json_path):
    data = clean_data(json.loads(Path(json_path).read_text(encoding="utf-8")))
    if isinstance(data, dict):
        rows = data.get("issues", data.get("findings", [] if "reviews" in data else None))
    else:
        rows = data
    if not isinstance(rows, list):
        raise ValueError("外部语义结果需要 issues 意见列表")
    issues = []
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("外部语义意见须为对象")
        row = dict(raw)
        if row.get("severity") not in VALID_SEVERITIES or row.get("dimension") not in VALID_DIMENSIONS:
            raise ValueError("外部意见严重度或维度无效")
        if not all(row.get(k) for k in ("rule_id", "title", "reason", "suggestion")):
            raise ValueError("语义审校缺少规则或说明")
        row.update(issue_id="", executor="semantic_llm", resolution="open")
        row.setdefault("category", "semantic_review")
        row.setdefault("rule_ref", row["rule_id"])
        row.setdefault("location", {"area": "body"})
        row.setdefault("state", "suspected")
        if not isinstance(row["location"], dict) or row["state"] not in (
            "confirmed",
            "suspected",
            "unverifiable",
        ):
            raise ValueError("外部语义意见的位置或状态不合法")
        row["location"].setdefault("area", "body")
        if not (row["location"].get("quote") and row.get("evidence")):
            row["state"] = "suspected"
        row["fingerprint"] = make_fingerprint(
            data.get("doc_id", "") if isinstance(data, dict) else "",
            row["rule_id"],
            row["category"],
            row["location"],
        )
        try:
            issues.append(AuditIssue.from_dict(row))
        except (TypeError, KeyError) as exc:
            raise ValueError("外部语义意见的字段不符合数据契约") from exc
    return issues
