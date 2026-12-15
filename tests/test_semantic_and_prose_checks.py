"""语义审校数据包、匿名直引、列举完备性（等地）、引用卡片与元数据落地的专项测试。"""

from __future__ import annotations

import json
from pathlib import Path

from editorial_review.audit import AuditContext, registry
from editorial_review.audit.base import make_issue
from editorial_review.audit.gate import build_report
from editorial_review.audit.semantic_bridge import export_semantic_review_packet
from editorial_review.knowledge import DEFAULT_KB_PATH, EntityKnowledgeBase
from editorial_review.llm import build_semantic_messages, validate_and_ground_response
from editorial_review.models import ContentBlock, DocumentMetadata, NormalizedDocument
from editorial_review.parse.context_analyzer import analyze_document_context
from editorial_review.parse.wechat_html import collect_credits
from editorial_review.pipeline import semantic_review
from editorial_review.report.triage import category_label
from editorial_review.rules import load_rule_bundle
from editorial_review.rules.loader import DEFAULT_RULES


def test_blockquote_is_checked_by_offline_and_kb():
    """微信/秀米常以 blockquote 作为重点摘录卡片，离线规则与专名知识库不应盲目跳过。"""
    doc = NormalizedDocument(
        doc_id="doc-quote",
        blocks=[
            ContentBlock(
                "b001",
                0,
                "quote",
                "“活动不仅带我们学习方法，更带我们看见原理，触碰原理。”一位参与活动的同学这样说道。中国科大计算机科学学院。",
            )
        ],
    )
    bundle = load_rule_bundle(DEFAULT_RULES, ["common_editorial", "ustc_campus_media"], target_platform="campus_web")
    found, _ = registry.run(AuditContext(doc, None, bundle))
    cats = {i.category for i in found}
    assert "anonymous_direct_quote" in cats
    assert "ustc_entity_term" in cats
    anon = next(i for i in found if i.category == "anonymous_direct_quote")
    assert anon.state == "suspected"
    assert anon.evidence["is_blockquote"] is True
    assert anon.evidence["ai_style_signals"]

    kb = EntityKnowledgeBase.load(DEFAULT_KB_PATH)
    assert any(h["matched"] == "中国科大计算机科学学院" for h in kb.check_document(doc))


def test_anonymous_quote_and_enumerated_count_negatives_and_positives():
    """验证匿名直引与声称数目核对的精准检出，同时避免具名引语与正常列举误报。"""
    doc = NormalizedDocument(
        doc_id="doc-prose",
        blocks=[
            ContentBlock("b001", 0, "paragraph", "张教授在总结中表示：“本次实验设计紧扣课程目标。”"),
            ContentBlock("b002", 1, "paragraph", "一位现场听众感慨：“这不只是一次讲座，更是一次启迪。”"),
            ContentBlock(
                "b003", 2, "paragraph", "展台共带来六个项目：项目甲、项目乙、项目丙、项目丁、项目戊、项目己、项目庚。"
            ),
            ContentBlock("b004", 3, "paragraph", "论坛共设有三个分场：主题一（含甲、乙）、主题二和主题三。"),
            ContentBlock("b005", 4, "paragraph", "活动共推出十项内容：环节甲、环节乙、环节丙等。"),
            ContentBlock(
                "b006", 5, "paragraph", "同学们伸手指尖体验，切忌不要触碰高压端，众多莘莘学子们无时无刻都在关注进展。"
            ),
        ],
    )
    bundle = load_rule_bundle(DEFAULT_RULES, ["common_editorial"], target_platform="general_doc")
    found, _ = registry.run(AuditContext(doc, None, bundle))

    anon = [i for i in found if i.category == "anonymous_direct_quote"]
    assert len(anon) == 1 and anon[0].location.block_id == "b002"

    mismatches = [i for i in found if i.category == "enumerated_count_mismatch"]
    assert len(mismatches) == 1 and mismatches[0].location.block_id == "b003"
    assert mismatches[0].severity == "major"
    assert mismatches[0].evidence["claimed_count"] == 6 and mismatches[0].evidence["actual_count"] == 7

    word_afters = {i.before: i.after for i in found if i.category == "word_usage"}
    assert word_afters["伸手指尖"] == "伸出指尖"
    assert word_afters["切忌不要"] == "切忌"
    assert word_afters["无时无刻都在"] == "无时无刻不在"


def test_yzjt_exhaustive_dengdi_and_in_training_stage_offline():
    """验证研支团已穷尽两处服务地误加“等地”及在训期“接下来将奔赴”可离线检出，且历史沿革不误报。"""
    doc = NormalizedDocument(
        doc_id="doc-yzjt",
        metadata=DocumentMetadata(create_time_iso="2026-12-15T16:00:00+08:00"),
        blocks=[
            ContentBlock(
                "b001",
                0,
                "paragraph",
                "接下来，中国科大研究生支教团第29届支教队将奔赴贵州六枝、宁夏海原等地开展支教工作。",
            ),
            ContentBlock(
                "b002",
                1,
                "paragraph",
                "历届支教队先后奔赴青海循化、宁夏海原、贵州六枝等地服务基层教育。",
            ),
            ContentBlock(
                "b003",
                2,
                "paragraph",
                "2027年暑期完成在校培训后，第29届支教队计划奔赴宁夏海原、贵州六枝两地开展支教工作。",
            ),
        ],
    )
    bundle = load_rule_bundle(DEFAULT_RULES, organization="org_ustc_yzjt", target_platform="wechat_mp")
    found, _ = registry.run(AuditContext(doc, None, bundle))

    dengdi = [i for i in found if i.category == "yzjt_exhaustive_dengdi"]
    assert len(dengdi) == 1
    assert dengdi[0].location.block_id == "b001"
    assert dengdi[0].before == "贵州六枝、宁夏海原等地"
    assert dengdi[0].after == "贵州六枝、宁夏海原"
    assert dengdi[0].severity == "major"

    stage = [i for i in found if i.category == "yzjt_stage_timeline"]
    assert len(stage) == 1
    assert stage[0].location.block_id == "b001"
    assert stage[0].severity == "major"


def test_semantic_packet_signals_metadata_grounding_and_preflight_folding(tmp_path: Path):
    """验证语义数据包携带元数据/角色/预筛线索，支持外标题落地，且语义升级项折叠同位置离线初筛。"""
    doc = NormalizedDocument(
        doc_id="doc-sem-rich",
        snapshot_sha256="sha-rich-001",
        metadata=DocumentMetadata(
            title="中国科大某社团参加中国科大附中校园科技节示例标题",
            digest="中国科大某社团参加中国科大附中校园科技节示例标题",
            author="测试队",
            account_name="中国科大研究生支教团",
            create_time_iso="2026-12-15T16:40:00+08:00",
        ),
        blocks=[
            ContentBlock("b001", 0, "heading", "科技之光，点亮少年梦想"),
            ContentBlock("b002", 1, "paragraph", "摊位共带来三个项目：静电球、马德堡半球实验、钉板实验。"),
            ContentBlock("b003", 2, "paragraph", "马德堡半球实验前，几位同学用力拉，直到放气才能分开。"),
            ContentBlock("b004", 3, "caption", "队员向同学们演示钉板实验"),
            ContentBlock(
                "b005",
                4,
                "quote",
                "“团队不仅传授我们知识，更带我们看见知识，触碰知识。”一位参与实验的同学这样说道。",
            ),
            ContentBlock("b006", 5, "paragraph", "图文 | 甲 乙"),
            ContentBlock("b007", 6, "paragraph", "排版 | 甲"),
            ContentBlock("b008", 7, "paragraph", "审校 | 丙"),
        ],
    )
    collect_credits(doc)
    analyze_document_context(doc)
    assert doc.metadata.footer_credits == {"图文": "甲 乙", "排版": "甲", "审校": "丙"}
    assert doc.blocks[5].extra["provenance"] == "account_template_footer"

    bundle = load_rule_bundle(DEFAULT_RULES, organization="org_ustc_yzjt", target_platform="wechat_mp")
    ctx = AuditContext(doc, None, bundle)
    offline_issues, _ = registry.run(ctx)

    packet_path = tmp_path / "packet.json"
    export_semantic_review_packet(doc, bundle, offline_issues, packet_path)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))

    assert packet["metadata"]["create_time_iso"] == "2026-12-15T16:40:00+08:00"
    assert packet["blocks"][4]["role"] == "quote"
    assert packet["active_org_facts"]
    signals = packet["semantic_signals"]
    assert signals["anonymous_direct_quotes"]
    assert signals["caption_and_adjacent_text"][0]["caption_block_id"] == "b004"
    assert signals["science_and_technical_claims"]
    assert signals["title_digest_and_headings"]["digest_equals_title"] is True
    assert any(r["rule_id"] == "editorial.semantic_logic_science_and_prose" for r in packet["rules"])

    msgs = build_semantic_messages(packet)
    assert "semantic_signals" in msgs[1]["content"]
    assert "metadata" in msgs[1]["content"]
    assert "事实前提验伪" in msgs[0]["content"]

    parsed_reply = {
        "issues": [
            {
                "rule_id": "wx.title_accuracy_no_clickbait",
                "category": "title_subtitle_consistency",
                "dimension": "release_readiness",
                "severity": "minor",
                "state": "confirmed",
                "title": "外标题重复校名且摘要与标题完全相同",
                "reason": "外标题重复出现两次中国科大",
                "suggestion": "精简外标题并补写独立摘要",
                "location": {
                    "area": "title",
                    "block_id": None,
                    "field_name": "title",
                    "quote": "中国科大某社团参加中国科大附中校园科技节示例标题",
                },
                "evidence": {"basis": "metadata.title 核对"},
            },
            {
                "rule_id": "wx.title_accuracy_no_clickbait",
                "category": "title_subtitle_consistency",
                "dimension": "release_readiness",
                "severity": "minor",
                "state": "confirmed",
                "title": "同轮重复项应被拦截",
                "reason": "重复测试",
                "suggestion": "去重",
                "location": {
                    "area": "title",
                    "block_id": None,
                    "field_name": "title",
                    "quote": "中国科大某社团参加中国科大附中校园科技节示例标题",
                },
                "evidence": {"basis": "dup"},
            },
            {
                "rule_id": "editorial.speech_and_internal_boundary",
                "category": "fabricated_quote",
                "dimension": "fact",
                "severity": "major",
                "state": "confirmed",
                "title": "匿名直接引语与在训阶段事实矛盾",
                "reason": "在训期尚未正式授课，却称传授知识，且带明显AI排比句式",
                "suggestion": "删去该虚构引语或改为现场客观叙述",
                "location": {
                    "area": "body",
                    "block_id": "b005",
                    "quote": "“团队不仅传授我们知识，更带我们看见知识，触碰知识。”一位参与实验的同学这样说道。",
                },
                "evidence": {"basis": "交叉核对组织在训阶段与引语前提"},
            },
        ],
        "reviews": [
            {
                "rule_id": "editorial.semantic_logic_science_and_prose",
                "status": "completed",
                "evidence": "已逐段核查逻辑与科普准确性",
            }
        ],
        "entity_checks": [],
    }
    grounded = validate_and_ground_response(packet, parsed_reply)
    assert len(grounded["issues"]) == 2
    assert len(grounded["rejected_issues"]) == 1
    assert grounded["rejected_issues"][0]["reason"] == "duplicate_in_reply"
    title_issue = next(i for i in grounded["issues"] if i["category"] == "title_subtitle_consistency")
    assert title_issue["location"]["field_name"] == "title"
    assert title_issue["location"]["block_id"] is None

    sem_file = tmp_path / "semantic_findings.json"
    sem_file.write_text(json.dumps(grounded, ensure_ascii=False), encoding="utf-8")
    imported, completed = semantic_review(sem_file, doc, bundle)
    assert len(imported) == 2
    assert "editorial.semantic_logic_science_and_prose" in completed

    report = build_report(ctx, [*offline_issues, *imported], [], semantic_completed=completed)
    # 离线 anonymous_direct_quote 应被语义 major fabricated_quote 自动折叠，不重复输出两条
    assert not any(i.category == "anonymous_direct_quote" for i in report.issues)
    fab = next(i for i in report.issues if i.category == "fabricated_quote")
    assert fab.evidence.get("subsumed_preflight_rules")
    assert category_label("fabricated_quote") == "疑似虚构/矛盾直接引语"
    assert category_label("yzjt_exhaustive_dengdi") == "服务地已穷尽误加“等地”"

    # 若无语义升级项，离线 anonymous_direct_quote 必须保留在报告中
    offline_only_report = build_report(ctx, offline_issues, [])
    assert any(i.category == "anonymous_direct_quote" for i in offline_only_report.issues)
    # 确认 make_issue 导出正常
    assert make_issue is not None
