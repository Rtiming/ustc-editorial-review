import hashlib
import json
from dataclasses import dataclass

from ..models import (
    AuditIssue,
    IssueLocation,
    NormalizedDocument,
    RenderReport,
    UnverifiedItem,
    severity_to_legacy,
)
from ..parse.context_analyzer import in_quoted_span
from ..rules import RuleBundle

# 下列类别属于文风、统稿体例或组织内部习惯，在投稿/候选人自述/转载/引语中应尊重来稿原貌并降级为编校建议，
# 不与编者正文中的硬错、事实冲突或红线违规混为一谈。
_CONTEXT_SENSITIVE_CATEGORIES = frozenset(
    {
        "school_alias",
        "cohort",
        "plan_name",
        "org_term",
        "mixed_terms",
        "units",
        "ratio",
        "publication_style",
        "long_paragraph",
        "wordiness",
        "spacing",
        "cjk_latin_spacing_inconsistency",
        "range",
    }
)
_LYRICAL_TOLERANT_CATEGORIES = frozenset(
    {
        "grammar_missing_subject",
        "ai_cliche_prose",
        "wordiness",
        "long_paragraph",
        "spacing",
        "range",
    }
)
_PLEONASM_BEFORE = frozenset({"连续多年蝉联"})


def _infer_block_from_visual_finding(doc: NormalizedDocument, finding: AuditIssue):
    """将仅有 dom_selector 或 asset_id 的视觉/动效问题映射回所属正文块，识别页头/页尾固定账号模板组件。"""
    if finding.location.block_id:
        return next((b for b in doc.blocks if b.block_id == finding.location.block_id), None)
    sel = (finding.location.dom_selector or "").strip()
    if sel and sel not in ("#js_content", "article", "body"):
        if sel == "account_template_footer":
            return next((b for b in doc.blocks if b.extra.get("provenance") == "account_template_footer"), None)
        # 优先精确匹配或块选择器前缀/子孙匹配（排除顶层 #js_content > section:nth-of-type(1) 根包装）
        matched = [
            b
            for b in doc.blocks
            if b.dom_selector
            and (
                b.dom_selector == sel
                or b.dom_selector.startswith(sel + " > ")
                or sel.startswith(b.dom_selector + " > ")
            )
        ]
        if matched:
            text_matched = [b for b in matched if (b.text or "").strip()]
            candidates = text_matched or matched
            zones = {b.extra.get("provenance") for b in candidates}
            if zones == {"account_template_footer"}:
                return candidates[0]
            if len(candidates) == 1:
                return candidates[0]
    aid = finding.location.asset_id or (
        finding.evidence.get("asset_id") if isinstance(finding.evidence, dict) else None
    )
    if aid:
        asset = next((a for a in doc.assets if a.asset_id == aid), None)
        if asset and asset.block_ids:
            owners = [b for b in doc.blocks if b.block_id in set(asset.block_ids)]
            if owners and all(b.extra.get("provenance") == "account_template_footer" for b in owners):
                return owners[0]
            if len(owners) == 1:
                return owners[0]
    return None


def _calibrate_issue_for_context(ctx, rule, finding):
    """按文档来源形态（如投稿/多人汇编/转载）及块级归属校准问题语义、严重度与编校边界。"""
    context = ctx.doc.extra.get("content_context") or {}
    authorship = context.get("authorship_mode") or "staff_original"
    publishing_org = context.get("inferred_org_profile")
    publishing_account = context.get("publishing_account") or ""
    rule_profile = rule.profile_id if hasattr(rule, "profile_id") else rule.rule_ref.split("@", 1)[0]

    block = _infer_block_from_visual_finding(ctx.doc, finding)

    zone = block.extra.get("provenance") if block is not None else finding.location.area
    contributor = block.extra.get("contributor_label") if block is not None else None
    rhetorical = block.extra.get("rhetorical_register") if block is not None else None
    quoted = in_quoted_span(block, finding.location.char_span) if block is not None else False
    is_style_or_convention = finding.category in _CONTEXT_SENSITIVE_CATEGORIES or (
        finding.category == "word_usage" and finding.before in _PLEONASM_BEFORE
    )
    is_secondary_org_rule = bool(publishing_org and rule_profile.startswith("org_") and rule_profile != publishing_org)

    if zone:
        finding.evidence.setdefault("context_zone", zone)
    if authorship:
        finding.evidence.setdefault("authorship_mode", authorship)
    if contributor:
        finding.evidence.setdefault("contributor_label", contributor)
    if rhetorical:
        finding.evidence.setdefault("rhetorical_register", rhetorical)
    if quoted:
        finding.evidence["in_quoted_span"] = True

    # 1. 投稿/候选人个人简介/转载正文区块
    if zone == "contributed_entry":
        label_desc = f"「{contributor}」" if contributor else ""
        if is_secondary_org_rule and is_style_or_convention:
            finding.severity = "suggestion"
            finding.legacy_severity = severity_to_legacy(finding.severity)
            finding.evidence["editorial_boundary"] = "cross_org_contributor_reference"
            finding.reason = (
                f"{finding.reason}（本文发布号为「{publishing_account or publishing_org}」，"
                f"本段属投稿/候选人{label_desc}个人经历提及，非本号专属术语强制项）"
            )
            finding.suggestion = (
                f"{finding.suggestion}；如属多人来稿/投稿汇编，可结合统稿尺度决定是否统一称谓或保留来稿原貌"
            )
        elif is_style_or_convention:
            if finding.severity == "minor":
                finding.severity = "suggestion"
                finding.legacy_severity = severity_to_legacy(finding.severity)
            finding.evidence["editorial_boundary"] = "respect_contributor_voice"
            finding.reason = f"{finding.reason}（属投稿/来稿区块{label_desc}，非编者自写正文）"
            finding.suggestion = f"{finding.suggestion}；结合投稿定位决定是否统一编校，避免过度改写来稿原貌"
        else:
            finding.evidence["editorial_boundary"] = "contributor_hard_fix"
            if contributor and contributor not in finding.reason:
                finding.reason = f"{finding.reason}（位于投稿/候选人{label_desc}区块，属明显硬伤建议修正）"
    # 2. 公众号固定页尾模版区（星标引导、署名栏、通用免责声明）
    elif zone == "account_template_footer":
        finding.evidence["editorial_boundary"] = "account_template_level"
        if finding.category == "wordiness":
            finding.severity = "suggestion"
            finding.legacy_severity = severity_to_legacy(finding.severity)
            finding.reason = f"{finding.reason}（位于公众号固定页尾模版区，属账号模板级文案而非单篇正文语病）"
            finding.suggestion = "若需调整可在公众号统一页尾模板中一次修订，无需逐篇改稿"
    # 3. 编者正文中的引号/书名号内文风命中（保护直接引语与正式专名）
    elif quoted and is_style_or_convention:
        if finding.severity == "minor":
            finding.severity = "suggestion"
            finding.legacy_severity = severity_to_legacy(finding.severity)
        finding.evidence["editorial_boundary"] = "preserve_exact_quote"
        finding.reason = f"{finding.reason}（引号/书名号内，确认是否保留原名原话）"
    # 3b. 散文诗式抒情导语/结语短句区（“可改可不改坚决不改”，修辞省略与诗意节奏不作发稿瓶颈）
    elif rhetorical == "lyrical" and (is_style_or_convention or finding.category in _LYRICAL_TOLERANT_CATEGORIES):
        if finding.severity == "minor":
            finding.severity = "suggestion"
            finding.legacy_severity = severity_to_legacy(finding.severity)
        finding.evidence["editorial_boundary"] = "preserve_lyrical_voice"
        if "抒情" not in finding.reason and "修辞" not in finding.reason:
            finding.reason = f"{finding.reason}（位于抒情短句区，属修辞表达可保留原貌）"
    # 4. 页头/页尾固定视觉素材（如首屏账号徽标动图、文末星标与关注码横幅的深色白块或动效体积）
    elif finding.category in (
        "darkmode_white_box_glare",
        "animated_blank_first_frame",
        "oversized_animation",
    ):
        asset_id = finding.location.asset_id or finding.evidence.get("asset_id")
        if asset_id:
            asset = next((a for a in ctx.doc.assets if a.asset_id == asset_id), None)
            if asset and asset.block_ids:
                owner = next((b for b in ctx.doc.blocks if b.block_id == asset.block_ids[0]), None)
                is_header_logo = bool(owner and owner.paragraph_index == 0 and not (owner.text or "").strip())
                is_template_chrome = bool(
                    owner
                    and (
                        owner.extra.get("provenance") == "account_template_footer"
                        or is_header_logo
                        or (
                            owner.paragraph_index <= 3
                            and authorship
                            in ("multi_contributor_compilation", "contributed_submission", "official_notice")
                        )
                    )
                )
                if is_template_chrome:
                    finding.evidence["context_zone"] = "account_template_chrome"
                    finding.evidence["editorial_boundary"] = "account_template_level"
                    if "账号固定头尾" not in finding.suggestion:
                        finding.suggestion = (
                            f"{finding.suggestion}（属账号固定头尾视觉组件，优化模板一次即可惠及后续推送）"
                        )
    return finding


@dataclass
class AuditContext:
    doc: NormalizedDocument
    render_report: RenderReport | None
    rule_bundle: RuleBundle
    reference_text: str | None = None
    reference_source: str | None = None


def make_fingerprint(doc_id, rule_id, category, anchor):
    payload = json.dumps([doc_id, rule_id, category, anchor], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def make_issue(
    ctx,
    rule,
    category,
    title,
    reason,
    suggestion,
    *,
    location=None,
    block=None,
    span=None,
    before=None,
    after=None,
    anchor=None,
    severity=None,
    dimension=None,
    **kwargs,
):
    loc = location or IssueLocation(area="body" if block else "metadata")
    if block:
        loc.block_id, loc.paragraph_index, loc.dom_selector = (
            block.block_id,
            block.paragraph_index,
            block.dom_selector,
        )
        if span:
            start, end = span
            loc.char_span = [start, end]
            loc.quote = block.text[start:end]
            loc.context_before = block.text[max(0, start - 14) : start]
            loc.context_after = block.text[end : end + 14]
        else:
            loc.quote = block.text[:140]
    if anchor is None:
        occurrence = block.text[: span[0]].count(loc.quote) if block and span and loc.quote else 0
        block_anchor = loc.block_id
        if block and loc.quote and sum(b.text.count(loc.quote) for b in ctx.doc.blocks) == 1:
            # 唯一原文随段落移位仍能跨版定位；同文多次出现时保留块与出现序号。
            block_anchor = None
        anchor = [
            block_anchor,
            loc.field_name,
            loc.asset_id,
            None if block else loc.dom_selector,
            loc.quote,
            occurrence,
        ]
    kwargs.setdefault("fix_effort", rule.fix_effort)
    return AuditIssue(
        "",
        make_fingerprint(ctx.doc.doc_id, rule.rule_id, category, anchor),
        dimension or rule.dimension,
        category,
        rule.rule_id,
        rule.rule_ref,
        title,
        reason,
        suggestion,
        rule.mode,
        severity or rule.severity,
        rule_status=rule.status,
        source_refs=rule.source_refs,
        location=loc,
        before=before,
        after=after,
        **kwargs,
    )


def pending(rule, reason, action, required=True):
    return UnverifiedItem("", rule.dimension, rule.check_ref, required, reason, action, rule.rule_id)


class CheckerRegistry:
    def __init__(self):
        self.checkers = {}

    def register(self, *refs):
        def install(fn):
            for ref in refs:
                if ref in self.checkers:
                    raise ValueError(f"重复注册 {ref}")
                self.checkers[ref] = fn
            return fn

        return install

    def run(self, ctx):
        from ..models import VALID_SEVERITIES

        issues, missing = {}, []
        for rule in ctx.rule_bundle.rules:
            if rule.mode in ("semantic_llm", "human_gate"):
                continue
            checker = self.checkers.get(rule.check_ref)
            if checker is None:
                missing.append(pending(rule, "规则缺少可用检查器", "按原条文人工核对"))
                continue
            found, unknown = checker(ctx, rule)
            for finding in found:
                finding = _calibrate_issue_for_context(ctx, rule, finding)
                # 多个规则包可在同一原子检查器上独立给出同一结论。
                # 相同位置、问题及修改意见共用主项，全部适用条款仍可追溯。
                identity = (
                    rule.check_ref,
                    finding.category,
                    json.dumps(finding.location.to_dict(), sort_keys=True),
                    finding.title,
                    finding.reason,
                    finding.before,
                    finding.after,
                    finding.suggestion,
                    json.dumps(finding.evidence, sort_keys=True, ensure_ascii=False),
                )
                previous = issues.get(identity)
                if previous is None or previous.rule_id == finding.rule_id:
                    issues[identity] = finding
                    continue

                def rank(i):
                    return (i.rule_status != "confirmed", VALID_SEVERITIES.index(i.severity))

                primary = min((previous, finding), key=rank)
                primary.evidence = {
                    **primary.evidence,
                    "applicable_rules": sorted(
                        set(previous.evidence.get("applicable_rules", [previous.rule_ref]) + [finding.rule_ref])
                    ),
                }
                issues[identity] = primary
            missing.extend(unknown)
        return list(issues.values()), missing


registry = CheckerRegistry()
