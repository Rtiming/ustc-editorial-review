"""模型无关语义审校与专名核查执行器。

消费 `semantic_review_packet.json`，支持 DeepSeek / Qwen / OpenAI / Kimi / Ollama 等
任意 OpenAI 兼容模型执行语义审校与专名核查，经过严格的原文落地反幻觉校验后，
输出可直接被 `editorial_review.pipeline.semantic_review()` 消费的 `semantic_findings.json`
和专名核查结果 `entity_checks.json`。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..knowledge import EntityKnowledgeBase
from ..models import VALID_DIMENSIONS, VALID_SEVERITIES
from ..paths import resolve_kb_path
from ..report.json_exporter import write_data
from .client import LLMConfig, OpenAICompatibleClient, _is_reasoning_model, extract_json_object, resolve_llm_config

_SEARCH_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "wechat_search",
            "description": "统一检索 brain 知识库（校内制度/通知/往期归档）、本机收藏库、审稿草稿库、公众号归档库已订阅公众号及搜狗微信低频兜底，用于核对往期活动届次、嘉宾头衔、专名与历史口径。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词（支持空格分隔多词）"},
                    "account": {"type": "string", "description": "可选：限定公众号名称"},
                    "start_date": {"type": "string", "description": "可选：起始日期如 2025-01"},
                    "end_date": {"type": "string", "description": "可选：截止日期如 2026-12"},
                    "limit": {"type": "integer", "description": "返回条数上限（1-10）"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wechat_search_account",
            "description": "按公众号名称查看该号历史推文与覆盖范围，用于核对同一公众号的往期栏目期数与固定口径。",
            "parameters": {
                "type": "object",
                "properties": {
                    "account": {"type": "string", "description": "公众号名称，如 青春科大 或 中国科大研究生支教团"},
                    "query": {"type": "string", "description": "可选：号内筛选关键词"},
                    "start_date": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["account"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wechat_read_article",
            "description": "读取搜索命中的单篇正文片段（支持 brain://... 知识库文档、article_id、draft_id 或文章 URL），核对具体人名、日期、条款或表述。",
            "parameters": {
                "type": "object",
                "properties": {
                    "article_id_or_url": {
                        "type": "string",
                        "description": "检索结果返回的 brain:// 路径、article_id、draft_id 或文章 URL",
                    },
                    "max_chars": {"type": "integer", "description": "最大返回字符数（默认 4000）"},
                },
                "required": ["article_id_or_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ustc_kb_search",
            "description": "检索中国科学技术大学本地专名知识库（一级学院、跨院科技英才班、校区、团学组织与核定口径）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，如 华罗庚、少年班、支教队"},
                },
                "required": ["query"],
            },
        },
    },
]

_SYSTEM_PROMPT = """你是一名资深中国科学技术大学团学融媒体与校园新闻总编级审稿专家。
请严格基于输入 JSON 中的稿件元数据（metadata）、正文段落（blocks，含 role 与配图信息）、高风险预筛线索（semantic_signals）、内容语境、本地专名知识库（kb_matches）、组织事实（active_org_facts）和待核专名队列完成深度语义审校，只输出一个合法 JSON 对象，不要输出任何额外解释文本。

必须遵守的审稿铁律：
1. **严格原文落地**：
   - 正文/页尾问题（`area = "body" | "footer"`）：`location.quote` 必须是对应 `blocks[block_id].text` 中**逐字连续出现**的原文子串，严禁改写、省略或编造原文。
   - 外标题/摘要问题（`area = "title" | "metadata"`）：`location.field_name` 填 `"title"` 或 `"digest"`，`location.quote` 必须逐字取自 `metadata.title` 或 `metadata.digest`。
2. **时间线、主体身份与组织阶段交叉验伪**：
   - 必须结合 `metadata.create_time_iso` / `publish_time_iso`、`semantic_signals.timeline_and_stage_clues` 及规则 `params` 中的 `stage_snapshot`、`planned_dispatch_year`、`in_training_activities`、`not_yet_occurred_at_training_stage` 核对全文时间线与主体行为边界。
   - 拦截越阶段表述：例如仍在校培训期的届次写成“接下来将奔赴……”而漏写“计划赴/明年暑期”，或把尚未发生的正式授课/派驻写成既成事实（属严重事实偏差，定 `major`）。
3. **直接引语真实性与AI腔感言双重验伪（绝不敷衍）**：
   - 重点审视 `semantic_signals.anonymous_direct_quotes` 及所有 `role="quote"` 或含双引号的发言段。
   - 严禁只泛泛给一条“请核实出处”就过关！必须做双重验伪：
     ① **事实前提验伪**：结合发言人身份与本文时间线/组织阶段，检验引语所断言的关系或动作是否可能成立（例如未正式任课却被学生称“不仅传授我们知识”属于明显事实矛盾）；
     ② **口吻与AI编造特征验伪**：审视“一位/一名/某位……说道/表示”类匿名引语是否呈现典型AI书面排比金句（如“不仅……更……”“看见X，触碰X”）且缺乏具体年级/细节。
   - 只要存在**事实前提矛盾**或**强烈虚构/AI编造特征**，直接定 `severity = "major"`、`category = "fabricated_quote"`，明确指出矛盾点并建议删除或改写为客观陈述；仅缺采访记录且事实前提无矛盾时再定 `minor`（`category = "direct_quote_verification"`）。
4. **列举完备性、“等/等地”逻辑与结构核查**：
   - 对照规则 `params` 中的完整集合（如 `reported_locations_by_cohort`）及 `semantic_signals.exhaustive_list_dengdi` / `enumerated_lists`：已穷尽全部对象（如本届全部两处服务地）却加“等/等地”，属事实范围虚扩，定 `major`（`category = "exhaustive_list_dengdi"`）。
   - 检查声称数目与实列项数是否相符、并列短语结构是否齐整（如同类概念被不相关项拆散）。
5. **科普、实验与专业常识准确性**：
   - 对 `semantic_signals.science_and_technical_claims` 及所有实验/技术/学术描写逐句验错：核查科学原理是否写反（如抽真空容器需“通气/进气”而非“放气”）、物理/化学/工程概念是否张冠李戴（如静电球辉光放电误写为“控制电流”）、因果逻辑是否倒置或量级失实。明显科学原理硬伤直接定 `major`（`category = "fact_physics_error"` 或 `"fact_science_error"`）。
6. **真实语病搭配、图文衔接与标题一致性**：
   - 检出动宾/主谓搭配错误（如“伸手指尖”）、前后主语或时间状语逻辑冲突（`category = "grammar_and_collocation"` 或 `"logic_gap"`）。
   - 对照 `semantic_signals.caption_and_adjacent_text`，检查正文是否漏写紧邻配图与图注的核心主题导致图文脱节（`category = "text_image_cohesion"`）。
   - 对照 `semantic_signals.title_digest_and_headings`，检查外标题、摘要、内页副标题与正文活动全称是否一致、是否存在重复冗余（`category = "title_subtitle_consistency"`）。
7. **尊重来稿边界、善用知识库与专名核查**：
   - 对 `contributed_entry` 保留个人文风，仅标硬伤、事实错误、专名误写与合规风险；对 `account_template_footer` 仅标明显硬错。
   - 遵守 `kb_matches` 已确认词条的 `nuance_note` 口径；逐项评估 `entity_verification_queue` 并输出 `entity_checks`（`verified | suspected_issue | needs_web_verification`，有校内长期复用价值时设 `reusable_for_kb = true` 并附 `kb_candidate`）。
8. **诚实规则回执与智能去重升级**：
   - 对输入 `rules` 中的每一条 `rule_id` 都要在 `reviews` 中输出回执；仅当仅凭本数据包已有文本和知识库即可完整确认该规则时才写 `status = "completed"`，缺少本期原件/授权书/后台配置等外部材料则写 `status = "needs_source"`。
   - `existing_issues_summary` 中已由离线引擎以 `confirmed` 检出的同类同位置问题不要重复提报；但如果离线仅给出了 `state = "suspected"` 的初筛提示（如 `anonymous_direct_quote`），而你通过深度语义核查发现更严重的事实矛盾或AI编造硬伤，**必须提报升级版 `major` 语义意见**并写清具体矛盾依据。

严格按以下 JSON 结构返回：
{
  "issues": [
    {
      "rule_id": "必须取自输入 rules 中的 rule_id（科普/语病/逻辑/列举/图文衔接优先用 editorial.semantic_logic_science_and_prose，引语验伪用 editorial.speech_and_internal_boundary）",
      "category": "简短英文蛇形类别，优先选用：fact_physics_error / fact_science_error / fact_physics_expression / fabricated_quote / direct_quote_verification / exhaustive_list_dengdi / yzjt_stage_timeline / logic_gap / grammar_and_collocation / text_image_cohesion / title_subtitle_consistency / ai_cliche_prose / fact_entity / credits_and_format_check",
      "dimension": "compliance | fact | language | layout_visual | release_readiness",
      "severity": "blocker | major | minor | suggestion | info",
      "state": "confirmed | suspected | unverifiable",
      "confidence": "high | medium | low",
      "title": "不超过26字的问题标题",
      "reason": "结合时间线、语境、规则参数或科学常识说明具体问题与矛盾点",
      "suggestion": "具体可执行的改稿或核实建议",
      "before": "原句或错词（可选）",
      "after": "建议改法（可选，待核则填 null）",
      "location": {
        "area": "body | title | footer | metadata",
        "block_id": "正文/页尾填 blocks 中的 block_id；外标题/摘要填 null",
        "field_name": "仅 area 为 title/metadata 时填 title 或 digest，正文省略或填 null",
        "quote": "从目标块或对应元数据字段中逐字复制的连续原文"
      },
      "evidence": {
        "basis": "判断依据或对应知识库/规则/时间线要点"
      }
    }
  ],
  "reviews": [
    {
      "rule_id": "输入 rules 中的 rule_id",
      "status": "completed | needs_source",
      "evidence": "简短说明本轮检查覆盖范围与结论或缺失依据"
    }
  ],
  "entity_checks": [
    {
      "term": "来自 entity_verification_queue 的词条",
      "entity_type": "词条类型",
      "status": "verified | suspected_issue | needs_web_verification",
      "canonical_suggestion": "规范全称或建议写法（待查则填 null）",
      "reason": "判断理由或待查官网方向",
      "reusable_for_kb": false,
      "kb_candidate": null
    }
  ]
}"""


def build_semantic_messages(packet: dict[str, Any], *, max_blocks_chars: int = 24000) -> list[dict[str, str]]:
    """将 semantic_review_packet 整理为对 DeepSeek / OpenAI 等模型友好的双角色消息。"""
    blocks = []
    used_chars = 0
    truncated = False
    for blk in packet.get("blocks", []):
        txt = str(blk.get("text") or "")
        aids = list(blk.get("asset_ids") or [])
        if not txt.strip() and not aids:
            continue
        if used_chars + len(txt) > max_blocks_chars and blocks:
            truncated = True
            break
        item: dict[str, Any] = {
            "block_id": blk.get("block_id"),
            "paragraph_index": blk.get("paragraph_index"),
            "role": blk.get("role", "paragraph"),
            "provenance": blk.get("provenance", "editorial_frame"),
            "contributor_label": blk.get("contributor_label"),
            "text": txt,
        }
        if aids:
            item["asset_ids"] = aids
        if blk.get("image_alts"):
            item["image_alts"] = blk["image_alts"]
        blocks.append(item)
        used_chars += len(txt)

    compact_packet = {
        "doc_id": packet.get("doc_id"),
        "metadata": packet.get("metadata") or {},
        "content_context": packet.get("content_context") or {},
        "instructions": packet.get("instructions") or "",
        "rules": [
            {
                "rule_id": r.get("rule_id"),
                "dimension": r.get("dimension"),
                "status": r.get("status"),
                "statement": r.get("statement"),
                "params": r.get("params") or {},
            }
            for r in packet.get("rules", [])
        ],
        "active_org_facts": packet.get("active_org_facts") or [],
        "semantic_signals": packet.get("semantic_signals") or {},
        "kb_matches": packet.get("kb_matches") or [],
        "entity_verification_queue": packet.get("entity_verification_queue") or [],
        "historical_search_context": packet.get("historical_search_context") or [],
        "existing_issues_summary": [
            {
                "rule_id": i.get("rule_id"),
                "category": i.get("category"),
                "severity": i.get("severity"),
                "state": i.get("state"),
                "title": i.get("title"),
                "quote": (i.get("location") or {}).get("quote", ""),
            }
            for i in (packet.get("existing_issues") or [])[:40]
        ],
        "blocks": blocks,
        "blocks_truncated": truncated,
    }
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "请审核以下稿件数据包并严格返回 JSON：\n"
            + json.dumps(compact_packet, ensure_ascii=False, indent=2),
        },
    ]


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _ground_quote(
    blocks: list[dict[str, Any]],
    block_id: str | None,
    quote: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """核验模型引用的原文片段是否真实存在于稿件段落中，必要时自动纠偏 block_id。"""
    if not quote:
        return None, None
    by_id = {b.get("block_id"): b for b in blocks if b.get("block_id")}
    # 1. 目标块精确子串匹配
    if block_id and block_id in by_id and quote in str(by_id[block_id].get("text") or ""):
        return by_id[block_id], quote
    # 2. 全文精确子串匹配（处理模型填错 block_id 但引文完全准确的情况）
    exact_hits = [b for b in blocks if quote in str(b.get("text") or "")]
    if len(exact_hits) == 1:
        return exact_hits[0], quote
    if len(exact_hits) > 1:
        return exact_hits[0], quote
    # 3. 容忍空格差异，反查原始精确切片
    norm_q = _normalize_ws(quote)
    if len(norm_q) >= 4:
        pattern = re.compile(r"\s+".join(re.escape(part) for part in norm_q.split(" ")))
        search_pool = [by_id[block_id]] if block_id and block_id in by_id else blocks
        for candidate in [*search_pool, *blocks]:
            txt = str(candidate.get("text") or "")
            m = pattern.search(txt)
            if m:
                return candidate, m.group(0)
    return None, None


def _ground_metadata_quote(
    metadata: dict[str, Any],
    quote: str,
    field_name: str | None = None,
) -> tuple[str | None, str | None]:
    """核验指向外标题、摘要或作者字段的引文是否真实存在于 metadata 中。"""
    if not quote or not isinstance(metadata, dict):
        return None, None
    fields = [field_name] if field_name in ("title", "digest", "author") else ["title", "digest", "author"]
    for key in fields:
        val = str(metadata.get(key) or "")
        if val and quote in val:
            return key, quote
    norm_q = _normalize_ws(quote)
    if len(norm_q) >= 4:
        pattern = re.compile(r"\s+".join(re.escape(part) for part in norm_q.split(" ")))
        for key in fields:
            val = str(metadata.get(key) or "")
            m = pattern.search(val)
            if m:
                return key, m.group(0)
    return None, None


def validate_and_ground_response(
    packet: dict[str, Any],
    parsed: dict[str, Any],
) -> dict[str, Any]:
    """对任意模型的原始 JSON 输出执行规则白名单、原文落地和去重校验。"""
    rules_by_id = {r["rule_id"]: r for r in packet.get("rules", []) if r.get("rule_id")}
    blocks = packet.get("blocks", [])
    metadata = packet.get("metadata") or {}
    existing_pairs = {
        (i.get("rule_id"), (i.get("location") or {}).get("quote", "")) for i in packet.get("existing_issues", [])
    }

    accepted_issues: list[dict[str, Any]] = []
    rejected_issues: list[dict[str, Any]] = []
    seen_in_reply: set[tuple[str, str, str]] = set()

    for raw in parsed.get("issues") or []:
        if not isinstance(raw, dict):
            continue
        rid = str(raw.get("rule_id") or "").strip()
        if rid not in rules_by_id:
            rejected_issues.append({"reason": "unregistered_rule_id", "raw": raw})
            continue
        rule = rules_by_id[rid]
        sev = str(raw.get("severity") or "minor").strip().lower()
        if sev == "warning":
            sev = "minor"
        if sev not in VALID_SEVERITIES:
            sev = "minor"
        dim = str(raw.get("dimension") or rule.get("dimension") or "fact").strip()
        if dim not in VALID_DIMENSIONS:
            dim = rule.get("dimension") or "fact"

        title = str(raw.get("title") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        suggestion = str(raw.get("suggestion") or "").strip()
        if not (title and reason and suggestion):
            rejected_issues.append({"reason": "missing_required_text", "raw": raw})
            continue

        loc = dict(raw.get("location") or {})
        area = str(loc.get("area") or "body").strip() or "body"
        quote = str(loc.get("quote") or raw.get("before") or "").strip()
        block_id = loc.get("block_id")
        field_name = loc.get("field_name")
        if quote:
            matched_block, exact_quote = (None, None)
            matched_meta_field: str | None = None
            if area in ("title", "metadata") and not block_id:
                matched_meta_field, exact_quote = _ground_metadata_quote(metadata, quote, field_name)
            if matched_meta_field is None:
                matched_block, exact_quote = _ground_quote(blocks, block_id, quote)
            if matched_block is None and matched_meta_field is None:
                matched_meta_field, exact_quote = _ground_metadata_quote(metadata, quote, field_name)
            if matched_block is not None and exact_quote is not None:
                loc["block_id"] = matched_block.get("block_id")
                loc["paragraph_index"] = matched_block.get("paragraph_index")
                if matched_block.get("dom_selector"):
                    loc["dom_selector"] = matched_block.get("dom_selector")
                loc["quote"] = exact_quote
                txt = str(matched_block.get("text") or "")
                idx = txt.find(exact_quote)
                if idx >= 0:
                    loc["char_span"] = [idx, idx + len(exact_quote)]
                    loc["context_before"] = txt[max(0, idx - 14) : idx]
                    loc["context_after"] = txt[idx + len(exact_quote) : idx + len(exact_quote) + 14]
            elif matched_meta_field is not None and exact_quote is not None:
                loc["area"] = "title" if matched_meta_field == "title" and area == "title" else "metadata"
                loc["block_id"] = None
                loc["field_name"] = matched_meta_field
                loc["quote"] = exact_quote
            else:
                rejected_issues.append({"reason": "quote_not_grounded", "raw": raw})
                continue
        loc.setdefault("area", area)

        if (rid, loc.get("quote", "")) in existing_pairs:
            rejected_issues.append({"reason": "duplicate_existing_issue", "raw": raw})
            continue
        reply_key = (rid, str(loc.get("block_id") or loc.get("field_name") or ""), str(loc.get("quote") or ""))
        if reply_key in seen_in_reply:
            rejected_issues.append({"reason": "duplicate_in_reply", "raw": raw})
            continue
        seen_in_reply.add(reply_key)

        state = str(raw.get("state") or "suspected").strip()
        if state not in ("confirmed", "suspected", "unverifiable"):
            state = "suspected"
        confidence = str(raw.get("confidence") or "medium").strip()
        if confidence not in ("high", "medium", "low"):
            confidence = "medium"

        ev = raw.get("evidence")
        if not isinstance(ev, dict):
            ev = {"basis": str(ev)} if ev else {"basis": "LLM 语义审校"}

        accepted_issues.append(
            {
                "rule_id": rid,
                "rule_ref": rule.get("rule_ref") or rid,
                "category": str(raw.get("category") or "semantic_review").strip(),
                "dimension": dim,
                "severity": sev,
                "state": state,
                "confidence": confidence,
                "title": title,
                "reason": reason,
                "suggestion": suggestion,
                "before": raw.get("before") or loc.get("quote") or None,
                "after": raw.get("after"),
                "location": loc,
                "evidence": ev,
            }
        )

    valid_reviews: list[dict[str, Any]] = []
    seen_reviews: set[str] = set()
    for row in parsed.get("reviews") or []:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("rule_id") or "").strip()
        if rid not in rules_by_id or rid in seen_reviews:
            continue
        status = str(row.get("status") or "needs_source").strip()
        if status not in ("completed", "needs_source"):
            status = "needs_source"
        evidence = str(row.get("evidence") or "").strip()
        if not evidence:
            continue
        seen_reviews.add(rid)
        valid_reviews.append({"rule_id": rid, "status": status, "evidence": evidence})

    entity_checks: list[dict[str, Any]] = []
    for item in parsed.get("entity_checks") or []:
        if not isinstance(item, dict) or not item.get("term"):
            continue
        st = str(item.get("status") or "needs_web_verification").strip()
        if st not in ("verified", "suspected_issue", "needs_web_verification"):
            st = "needs_web_verification"
        entity_checks.append(
            {
                "term": str(item["term"]).strip(),
                "entity_type": str(item.get("entity_type") or "general").strip(),
                "status": st,
                "canonical_suggestion": item.get("canonical_suggestion"),
                "reason": str(item.get("reason") or "").strip(),
                "reusable_for_kb": bool(item.get("reusable_for_kb")),
                "kb_candidate": item.get("kb_candidate") if isinstance(item.get("kb_candidate"), dict) else None,
            }
        )

    return {
        "doc_id": packet.get("doc_id", ""),
        "snapshot_sha256": packet.get("snapshot_sha256", ""),
        "issues": accepted_issues,
        "reviews": valid_reviews,
        "entity_checks": entity_checks,
        "rejected_issues": rejected_issues,
    }


def _persist_kb_candidates(entity_checks: list[dict[str, Any]], kb_path: Path) -> list[str]:
    """把模型提议的复用型专名写入本地知识库（固定标为 candidate，等待人工或官源复核转 confirmed）。"""
    kb = EntityKnowledgeBase.load(kb_path)
    saved_ids: list[str] = []
    for item in entity_checks:
        if not item.get("reusable_for_kb"):
            continue
        cand = item.get("kb_candidate")
        if not isinstance(cand, dict):
            continue
        canonical = str(cand.get("canonical") or item.get("canonical_suggestion") or item.get("term") or "").strip()
        if not canonical:
            continue
        slug = re.sub(r"[^a-z0-9_]+", "_", str(cand.get("entity_id") or "").lower()).strip("_")
        if not slug:
            # 用稳定前缀 + 简化哈希构造合法 entity_id
            import hashlib

            slug = "auto." + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:10]
        entry = {
            "entity_id": str(cand.get("entity_id") or slug),
            "category": str(cand.get("category") or item.get("entity_type") or "general"),
            "canonical": canonical,
            "short_names": list(cand.get("short_names") or []),
            "english_name": cand.get("english_name"),
            "parent_unit": cand.get("parent_unit"),
            "acceptable_variants": list(cand.get("acceptable_variants") or [canonical]),
            "avoid_patterns": [],
            "nuance_note": str(cand.get("nuance_note") or item.get("reason") or "").strip(),
            "tags": list(cand.get("tags") or ["ai_candidate"]),
            "status": "candidate",  # 自动入库严禁直接跳过人工确认写 confirmed
            "sources": list(cand.get("sources") or []),
        }
        res = kb.upsert_entry(entry, save_disk=True)
        saved_ids.append(res["entity_id"])
    return saved_ids


def _execute_search_tool(
    tool_name: str,
    args: dict[str, Any],
    engine: Any,
    kb: EntityKnowledgeBase,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """执行单次只读核查工具调用，返回 `(给模型的紧凑结果, 写入 search_trace 的留痕记录)`。"""
    if tool_name == "wechat_search":
        q = str(args.get("query") or "").strip()
        lim = min(max(int(args.get("limit") or 6), 1), 10)
        res = engine.search(
            q,
            account=args.get("account") or None,
            start_date=args.get("start_date") or None,
            end_date=args.get("end_date") or None,
            limit=lim,
        )
        compact = {
            "total_hits": res["total_hits"],
            "channels": res["channels"],
            "hits": [
                {
                    "id": h.get("article_id") or h.get("draft_id") or h.get("hit_id"),
                    "channel": h.get("source_channel"),
                    "title": h.get("title"),
                    "account": h.get("account"),
                    "publish_time": h.get("publish_time"),
                    "snippet": h.get("snippet"),
                    "has_full_content": h.get("has_full_content"),
                }
                for h in res.get("hits", [])
            ],
        }
        return compact, {"tool": tool_name, "args": args, "total_hits": res["total_hits"]}

    if tool_name == "wechat_search_account":
        acc = str(args.get("account") or "").strip()
        lim = min(max(int(args.get("limit") or 8), 1), 15)
        res = engine.search_account(
            acc,
            query=str(args.get("query") or ""),
            start_date=args.get("start_date") or None,
            limit=lim,
        )
        compact = {
            "account": acc,
            "total_hits": res["total_hits"],
            "account_coverage": res.get("account_coverage"),
            "hits": [
                {
                    "id": h.get("article_id") or h.get("draft_id") or h.get("hit_id"),
                    "title": h.get("title"),
                    "publish_time": h.get("publish_time"),
                    "snippet": h.get("snippet"),
                }
                for h in res.get("hits", [])
            ],
        }
        return compact, {"tool": tool_name, "args": args, "total_hits": res["total_hits"]}

    if tool_name == "wechat_read_article":
        ref = str(args.get("article_id_or_url") or "").strip()
        mc = min(max(int(args.get("max_chars") or 4000), 500), 8000)
        doc = engine.read_article(ref, save=False, allow_public_fetch=False, max_chars=mc)
        compact = {
            "status": doc.get("status"),
            "title": doc.get("title"),
            "account": doc.get("account"),
            "publish_time": doc.get("publish_time"),
            "content": doc.get("content", "")[:mc],
            "truncated": doc.get("truncated"),
            "note": doc.get("note"),
        }
        return compact, {"tool": tool_name, "args": {"article_id_or_url": ref}, "status": doc.get("status")}

    if tool_name == "ustc_kb_search":
        q = str(args.get("query") or "").strip()
        hits = kb.search(q)[:8]
        compact = {
            "count": len(hits),
            "entries": [
                {
                    "entity_id": e.get("entity_id"),
                    "canonical": e.get("canonical"),
                    "status": e.get("status"),
                    "parent_unit": e.get("parent_unit"),
                    "nuance_note": e.get("nuance_note"),
                }
                for e in hits
            ],
        }
        return compact, {"tool": tool_name, "args": args, "count": len(hits)}

    return {"error": f"未知工具 {tool_name}"}, {"tool": tool_name, "error": "unknown_tool"}


def run_semantic_audit(
    packet_path: str | Path,
    out_path: str | Path,
    *,
    provider: str = "deepseek",
    model: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
    api_key: str | None = None,
    timeout_sec: float = 120.0,
    save_kb_candidates: bool = False,
    kb_path: str | Path | None = None,
    entity_checks_out: str | Path | None = None,
    enable_search_tools: bool = False,
    archive_dir: str | Path | None = None,
    search_engine: Any = None,
    max_tool_rounds: int = 5,
) -> dict[str, Any]:
    """执行完整外部 LLM 语义审校与专名核查（可选开启像真人一样的公众号查库 Tool Calling），
    写出 semantic_findings.json 与 entity_checks.json。"""
    packet = json.loads(Path(packet_path).read_text(encoding="utf-8"))
    config: LLMConfig = resolve_llm_config(
        provider,
        model=model,
        base_url=base_url,
        api_key_env=api_key_env,
        timeout_sec=timeout_sec,
    )
    client = OpenAICompatibleClient(config, api_key=api_key)
    search_trace: list[dict[str, Any]] = []
    target_kb = resolve_kb_path(kb_path)

    engine = None
    kb = None
    if enable_search_tools:
        from ..search import UnifiedWeChatSearchEngine

        engine = search_engine or UnifiedWeChatSearchEngine(archive_dir)
        kb = EntityKnowledgeBase.load(target_kb)
        # 对不支持原生 tools 的推理模型（如 deepseek-reasoner），先对前 4 个待核专名预查本地/公众号归档库注入上下文
        if _is_reasoning_model(config.model):
            pre_ctx = []
            for ent in (packet.get("entity_verification_queue") or [])[:4]:
                term = str(ent.get("term") or "").strip()
                if not term:
                    continue
                res = engine.search(term, scope="all", limit=3, include_sogou=False)
                search_trace.append(
                    {"tool": "prefetch_wechat_search", "args": {"query": term}, "total_hits": res["total_hits"]}
                )
                if res["hits"]:
                    pre_ctx.append(
                        {
                            "term": term,
                            "hits": [
                                {
                                    "title": h.get("title"),
                                    "account": h.get("account"),
                                    "publish_time": h.get("publish_time"),
                                    "snippet": h.get("snippet"),
                                }
                                for h in res["hits"]
                            ],
                        }
                    )
            if pre_ctx:
                packet["historical_search_context"] = pre_ctx

    messages: list[dict[str, Any]] = build_semantic_messages(packet)
    use_native_tools = bool(
        enable_search_tools and engine is not None and kb is not None and not _is_reasoning_model(config.model)
    )
    if use_native_tools:
        messages[0]["content"] = (
            messages[0]["content"]
            + "\n\n你已接入只读公众号与校内专名检索工具（wechat_search / wechat_search_account / wechat_read_article / ustc_kb_search）。"
            "遇到不确定的往期期数、嘉宾头衔、学院/英才班名称或历史口径时，可像真人编辑一样主动调工具查证（最多 4 轮），核实完毕后再输出严格 JSON 审校结论。"
        )

    reply: dict[str, Any] = {}
    if use_native_tools:
        total_calls = 0
        for _ in range(max_tool_rounds):
            reply = client.chat(messages, json_mode=False, tools=_SEARCH_TOOL_SCHEMAS, tool_choice="auto")
            tcalls = reply.get("tool_calls") or []
            if not tcalls:
                break
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.get("content") or "",
                    "tool_calls": tcalls,
                }
            )
            for tc in tcalls:
                total_calls += 1
                fn = tc.get("function") or {}
                tname = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    targs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except ValueError:
                    targs = {}
                compact, trace_item = _execute_search_tool(tname, targs, engine, kb)
                search_trace.append(trace_item)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or f"call_{total_calls}"),
                        "content": json.dumps(compact, ensure_ascii=False),
                    }
                )
            if total_calls >= 12:
                break
        # 若最后一轮仍未给正文内容，强制收口输出严格 JSON
        if not (reply.get("content") or "").strip() or (reply.get("tool_calls") or []):
            messages.append({"role": "user", "content": "查证完毕，请立刻按要求的严格 JSON 结构输出最终审校结果。"})
            reply = client.chat(messages, json_mode=True)
    else:
        reply = client.chat(messages, json_mode=True)

    parsed = extract_json_object(reply["content"])
    result = validate_and_ground_response(packet, parsed)
    result["provider"] = config.provider
    result["model"] = reply.get("model") or config.model
    result["usage"] = reply.get("usage") or {}
    result["search_trace"] = search_trace
    if save_kb_candidates and result["entity_checks"]:
        result["saved_kb_candidate_ids"] = _persist_kb_candidates(result["entity_checks"], target_kb)
    else:
        result["saved_kb_candidate_ids"] = []

    out = Path(out_path)
    write_data(result, out)
    checks_path = Path(entity_checks_out) if entity_checks_out is not None else out.with_name("entity_checks.json")
    write_data(
        {
            "doc_id": result["doc_id"],
            "snapshot_sha256": result["snapshot_sha256"],
            "provider": result["provider"],
            "model": result["model"],
            "entity_checks": result["entity_checks"],
            "search_trace": search_trace,
            "saved_kb_candidate_ids": result["saved_kb_candidate_ids"],
        },
        checks_path,
    )
    return result
