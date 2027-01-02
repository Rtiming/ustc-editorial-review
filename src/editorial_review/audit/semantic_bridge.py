import json
import re
from pathlib import Path

from ..models import VALID_DIMENSIONS, VALID_SEVERITIES, AuditIssue
from ..report.json_exporter import clean_data, write_data
from .base import make_fingerprint
from .text_checks import find_anonymous_direct_quotes, find_enumerated_lists

_DENGDI_PAIR_RE = re.compile(r"([\u3400-\u9fff]{2,10}[、，,和与及][\u3400-\u9fff]{2,10})等地(?:区)?")
_TEMPORAL_STAGE_RE = re.compile(
    r"(?:接下来|随后|近期|不久后|下一步|即将|将奔赴|计划赴|已赴|已完成|传授.{0,6}知识|正式授课)"
)
_SCIENCE_TERMS_RE = re.compile(
    r"实验|原理|放电|电流|电压|气压|压强|放气|通气|磁场|电磁|折射|反射|化学反应|催化剂|量子|基因|算法|模型|辐射|能量守恒|惯性|浮力|电弧|静电|正态分布|概率"
)


def _packet_metadata(doc) -> dict:
    m = doc.metadata
    return {
        "title": m.title or "",
        "title_sources": dict(m.title_sources or {}),
        "digest": m.digest or "",
        "author": m.author or "",
        "account_name": m.account_name or "",
        "account_alias": m.account_alias or "",
        "create_time_iso": m.create_time_iso,
        "publish_time_iso": m.publish_time_iso,
        "server_time_iso": m.server_time_iso,
        "copyright_stat": m.copyright_stat,
        "is_original": m.is_original,
        "aigc_type": m.aigc_type,
        "footer_credits": dict(m.footer_credits or {}),
    }


def extract_semantic_signals(doc, rule_bundle) -> dict:
    """从正文、元数据与规则参数中预提炼高风险语义核查线索，帮助任意LLM聚焦易漏硬伤。"""
    blocks = doc.blocks
    non_code = [b for b in blocks if b.role != "code" and not b.extra.get("is_code")]

    # 1. 匿名/泛称直接引语线索（重点交叉核对事实前提与AI腔特征）
    anon_quotes = [
        {
            "block_id": hit["block"].block_id,
            "role": hit["block"].role,
            "quote": hit["matched"],
            "ai_style_signals": hit["ai_signals"],
            "verify_focus": "交叉核对说话人身份与事实前提是否成立（如是否真有授课/长期接触等前提），并判断是否系事后概括或AI生成排比套话",
        }
        for hit in find_anonymous_direct_quotes(blocks)[:10]
    ]

    # 2. 两项及以上列举后接“等地”线索（核对是否已穷尽全部对象）
    reported_locs_by_cohort: dict = {}
    stage_constraints: list[dict] = []
    for r in rule_bundle.rules:
        params = r.params or {}
        if isinstance(params.get("reported_locations_by_cohort"), dict):
            reported_locs_by_cohort.update(params["reported_locations_by_cohort"])
        if any(
            k in params
            for k in (
                "stage_snapshot",
                "planned_dispatch_year",
                "in_training_activities",
                "not_yet_occurred_at_training_stage",
            )
        ):
            stage_constraints.append(
                {
                    "rule_id": r.rule_id,
                    "cohort": params.get("cohort"),
                    "stage_snapshot": params.get("stage_snapshot"),
                    "planned_dispatch_year": params.get("planned_dispatch_year"),
                    "in_training_activities": params.get("in_training_activities") or [],
                    "not_yet_occurred_at_training_stage": params.get("not_yet_occurred_at_training_stage") or [],
                }
            )

    dengdi_hits: list[dict] = []
    for b in non_code:
        for m in _DENGDI_PAIR_RE.finditer(b.text or ""):
            dengdi_hits.append(
                {
                    "block_id": b.block_id,
                    "quote": m.group(0),
                    "context": (b.text or "")[max(0, m.start() - 24) : min(len(b.text or ""), m.end() + 24)],
                }
            )

    # 3. 时间线与组织阶段过渡句线索
    temporal_hits: list[dict] = []
    for b in non_code:
        text = b.text or ""
        if b.extra.get("provenance") == "account_template_footer":
            continue
        found_terms = list(dict.fromkeys(m.group(0) for m in _TEMPORAL_STAGE_RE.finditer(text)))
        if found_terms:
            temporal_hits.append(
                {
                    "block_id": b.block_id,
                    "role": b.role,
                    "triggers": found_terms[:5],
                    "excerpt": text[:180],
                }
            )

    # 4. 声称数目与实列清单（供核查数目一致、并列结构齐整及图文呼应）
    enum_lists = [
        {
            "block_id": hit["block"].block_id,
            "claimed_count": hit["claimed_count"],
            "actual_count": hit["actual_count"],
            "is_mismatch": hit["is_mismatch"],
            "items": hit["items"],
            "excerpt": hit["matched"][:160],
        }
        for hit in find_enumerated_lists(blocks)[:10]
    ]

    # 5. 图注与前后相邻正文段配对（检查图文衔接与项目遗漏）
    caption_pairs: list[dict] = []
    for idx, b in enumerate(blocks):
        if b.role != "caption" or not (b.text or "").strip():
            continue
        prev_txt = next(
            (
                blocks[j]
                for j in range(idx - 1, -1, -1)
                if (blocks[j].text or "").strip() and blocks[j].role != "caption"
            ),
            None,
        )
        next_txt = next(
            (
                blocks[j]
                for j in range(idx + 1, len(blocks))
                if (blocks[j].text or "").strip() and blocks[j].role != "caption"
            ),
            None,
        )
        caption_pairs.append(
            {
                "caption_block_id": b.block_id,
                "caption_text": b.text,
                "prev_block_id": prev_txt.block_id if prev_txt else None,
                "prev_excerpt": (prev_txt.text or "")[:120] if prev_txt else "",
                "next_block_id": next_txt.block_id if next_txt else None,
                "next_excerpt": (next_txt.text or "")[:120] if next_txt else "",
            }
        )

    # 6. 标题、摘要与正文首部主副标题对照
    leading_headings = [
        {"block_id": b.block_id, "role": b.role, "text": b.text}
        for b in blocks[:5]
        if (b.text or "").strip()
        and (b.role in ("heading", "subheading") or (b.paragraph_index <= 2 and len(b.text) <= 50))
    ]
    title_digest_headings = {
        "metadata_title": doc.metadata.title or "",
        "metadata_digest": doc.metadata.digest or "",
        "digest_equals_title": bool(
            doc.metadata.title and doc.metadata.digest and doc.metadata.title.strip() == doc.metadata.digest.strip()
        ),
        "author": doc.metadata.author or "",
        "account_name": doc.metadata.account_name or "",
        "leading_headings": leading_headings,
    }

    # 7. 科普、实验与技术原理解释段落（提示重点核查科学准确性）
    science_claims: list[dict] = []
    for b in non_code:
        text = b.text or ""
        if b.extra.get("provenance") == "account_template_footer":
            continue
        terms = list(dict.fromkeys(m.group(0) for m in _SCIENCE_TERMS_RE.finditer(text)))
        if len(terms) >= 2 or any(t in terms for t in ("放气", "通气", "电流", "放电", "原理", "气压", "压强")):
            science_claims.append(
                {
                    "block_id": b.block_id,
                    "role": b.role,
                    "science_terms": terms[:8],
                    "excerpt": text[:200],
                }
            )

    return {
        "anonymous_direct_quotes": anon_quotes,
        "exhaustive_list_dengdi": {
            "reported_locations_by_cohort": reported_locs_by_cohort,
            "candidates": dengdi_hits[:10],
        },
        "timeline_and_stage_clues": {
            "doc_reference_date": (
                doc.metadata.publish_time_iso or doc.metadata.create_time_iso or doc.metadata.server_time_iso
            ),
            "stage_constraints": stage_constraints,
            "temporal_transitions": temporal_hits[:8],
        },
        "enumerated_lists": enum_lists,
        "caption_and_adjacent_text": caption_pairs[:12],
        "title_digest_and_headings": title_digest_headings,
        "science_and_technical_claims": science_claims[:10],
    }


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
    # 组织层离线规则里记录的届次、项目、服务期等事实参数一并透出，避免语义审校缺少组织基线事实。
    active_org_facts = [
        {
            "rule_id": r.rule_id,
            "statement": r.statement,
            "params": r.params,
        }
        for r in rule_bundle.rules
        if r.layer == "organization" and r.mode != "semantic_llm" and r.params
    ]
    context = doc.extra.get("content_context") or {}
    guidance = context.get("editorial_guidance") or ""
    kb_matches = doc.extra.get("kb_matches") or []
    entity_queue = doc.extra.get("entity_verification_queue") or []
    asset_alts = {a.asset_id: a.alt for a in doc.assets if a.alt}
    signals = extract_semantic_signals(doc, rule_bundle)
    write_data(
        {
            "doc_id": doc.doc_id,
            "snapshot_sha256": doc.snapshot_sha256,
            "metadata": _packet_metadata(doc),
            "content_context": context,
            "kb_path": "规范库/knowledge/ustc_entities.json",
            "kb_matches": kb_matches,
            "entity_verification_queue": entity_queue,
            "active_org_facts": active_org_facts,
            "semantic_signals": signals,
            "rules": rules,
            "instructions": (
                "遵循成熟出版三审三校“错必改、疑则商、可改可不改坚决不改”原则，结合 metadata、blocks 及 semantic_signals 审校，采用精炼页边短批注（title≤18字，reason≤48字一句话直指病灶，suggestion≤48字直给改法，不写长篇小作文）。"
                "重点查：1）发稿时间与报名排期/组织阶段是否矛盾；2）匿名直接引语是否存在事实前提矛盾或AI排比虚构；"
                "3）已穷尽对象误加“等/等地”、前后条款门槛自相矛盾、数目与图文衔接硬伤；4）科普/专业原理错误与妨碍理解的真语病；"
                "5）核验 entity_verification_queue 新专名。"
                "修辞豁免铁律：对 rhetorical_register='lyrical' 或导语/结语散文诗短句的承前省主语（如省“我们”）、比喻拟人排比及合乎学年情理的节令寒暄（如“在这个冬日……如约相见”），一律尊重语感，严禁按病句或机械时间差挑刺。"
                + (f" 语境提示：{guidance}" if guidance else "")
            ),
            "blocks": [
                {
                    "block_id": b.block_id,
                    "paragraph_index": b.paragraph_index,
                    "role": b.role,
                    "dom_selector": b.dom_selector,
                    "provenance": b.extra.get("provenance", "editorial_frame"),
                    "rhetorical_register": b.extra.get("rhetorical_register"),
                    "contributor_label": b.extra.get("contributor_label"),
                    "asset_ids": list(b.asset_ids or []),
                    "image_alts": [asset_alts[aid] for aid in (b.asset_ids or []) if aid in asset_alts],
                    "text": b.text,
                }
                for b in doc.blocks
            ],
            "existing_issues": [
                {
                    "fingerprint": i.fingerprint,
                    "rule_id": i.rule_id,
                    "category": i.category,
                    "severity": i.severity,
                    "state": i.state,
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
        t_clean = str(row["title"]).strip().rstrip("。；")
        r_clean = str(row["reason"]).strip()
        if t_clean and r_clean != t_clean and r_clean.startswith(t_clean):
            stripped = r_clean[len(t_clean) :].lstrip("。：:—- ")
            if stripped:
                row["reason"] = stripped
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
