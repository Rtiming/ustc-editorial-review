"""所有检查器以冻结模型构造输入；独立夹具不依赖浏览器、网络或发布账号。"""

import hashlib
import json
from dataclasses import replace

import pytest

from editorial_review.audit import AuditContext, registry
from editorial_review.audit.base import make_issue, pending
from editorial_review.audit.fact_logic_checks import INITIAL
from editorial_review.audit.gate import build_report
from editorial_review.audit.semantic_bridge import (
    export_semantic_review_packet,
    import_semantic_findings,
)
from editorial_review.cli import main
from editorial_review.models import (
    AssetRef,
    AuditReport,
    ContentBlock,
    DocumentMetadata,
    LinkEntity,
    NormalizedDocument,
    RenderCell,
    RenderReport,
    SnapshotBundle,
)
from editorial_review.pipeline import EditorialReviewPipeline
from editorial_review.report import (
    write_html_report,
    write_json_report,
    write_markdown_report,
    write_sarif_report,
)
from editorial_review.rules import LoadedRule, RuleBundle, load_rule_bundle
from editorial_review.rules.schema_check import validate_rules


def rule(ref, **kw):
    mode = "render_visual" if ref.startswith("visual.") else "deterministic_offline"
    base = LoadedRule(
        ref,
        "1",
        "test",
        "1",
        "common",
        ref,
        mode,
        "minor",
        "layout_visual" if mode == "render_visual" else "language",
        "confirmed",
        "editorial_standard",
        "逐条核对",
        {},
        [],
    )
    return replace(base, **kw)


def context(*lines, refs=(), meta=None):
    doc = NormalizedDocument(
        doc_id="doc",
        snapshot_sha256="0123",
        source_kind="html",
        metadata=meta or DocumentMetadata(),
        blocks=[ContentBlock(f"b{i}", i, "paragraph", s) for i, s in enumerate(lines)],
    )
    return AuditContext(doc, None, RuleBundle([rule(ref) for ref in refs]))


def create_profiles(root):
    ref = "offline.text.typos_and_punctuation"
    item = dict(
        rule_id="fixed",
        revision="1",
        check_ref=ref,
        mode="offline",
        severity="blocker",
        status="confirmed",
        authority="platform_hard_rule",
        statement="硬规",
    )
    rows = []
    for key, layer, parents, severity in [
        ("p", "platform", [], "blocker"),
        ("a", "organization", ["p@1"], "warning"),
        ("b", "organization", ["p@1"], "suggestion"),
    ]:
        row = dict(profile_id=key, revision="1", layer=layer, status="active", path=key + ".json")
        rules = [
            dict(
                item,
                severity=severity,
                authority=item["authority"] if key == "p" else "organization_rule",
            )
        ]
        if key != "p":
            rules.append(dict(rules[0], rule_id="org", statement=key))
        data = dict(row, extends=parents, rules=rules)
        (root / row["path"]).write_text(json.dumps(data), encoding="utf-8")
        rows.append(row)
    (root / "registry.json").write_text(json.dumps(dict(profiles=rows)), encoding="utf-8")
    (root / "profile.schema.json").write_text(
        json.dumps({"type": "object", "required": ["profile_id", "rules"]}), encoding="utf-8"
    )


def test_loader_topology_conflicts_pins_and_schema(tmp_path):
    create_profiles(tmp_path)
    b = load_rule_bundle(tmp_path, ["a", "b", "a"])
    assert [x["profile_id"] for x in b.profiles_applied] == ["p", "a", "b"]
    assert b.profiles_applied[0]["sha256"] == hashlib.sha256((tmp_path / "p.json").read_bytes()).hexdigest()
    assert {x["rule_id"] for x in b.profile_conflicts} == {"fixed", "org"}
    fixed = next(r for r in b.rules if r.rule_id == "fixed")
    assert (fixed.severity, fixed.mode, fixed.dimension) == (
        "blocker",
        "deterministic_offline",
        "language",
    )
    assert validate_rules(tmp_path) == []
    p = tmp_path / "p.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["extends"] = ["a@1"]
    p.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="循环"):
        load_rule_bundle(tmp_path, ["a"])
    data["extends"] = ["p@2"]
    p.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="未注册"):
        load_rule_bundle(tmp_path, ["a"])
    del data["rules"]
    p.write_text(json.dumps(data), encoding="utf-8")
    assert validate_rules(tmp_path)


@pytest.mark.parametrize(
    ("ref", "sample", "categories"),
    [
        (
            "offline.text.punctuation_gbt15834",
            "时间：12：00；中国;学校。 本科 第25 。 学院 2025 级 5-10位（",
            {"time_colon", "halfwidth", "spacing", "range", "unpaired"},
        ),
        (
            "offline.text.numbers_and_units_gbt15835",
            "5w字 10k 220ml 和 id，3/321占1%",
            {"units", "ratio"},
        ),
        ("offline.text.typos_and_punctuation", "截止目前，再接再励，登陆系统。", {"word_usage"}),
        (
            "offline.text.journal_and_citation_style",
            "《Nature》与 Advanced Materials；《人民日报》与人民日报",
            {"publication_style"},
        ),
        (
            "offline.text.readability_and_length",
            "的 的，不错过每条。" + "文字" * 140,
            {"wordiness", "long_paragraph"},
        ),
        ("offline.dict.political_and_sensitive_guard", "中国与台湾国；中港两国。", {"territorial_term"}),
        (
            "offline.dict.ustc_names_and_terms",
            "中国科技大学，中国科大与中科大。",
            {"school_alias", "school_name"},
        ),
        (
            "offline.dict.yzjt_naming_and_places",
            "第29届研究生支教团与第25届支教队，启明星一帮一，翰海游学，六枝县，西部计划。",
            {"cohort", "project_quotes", "yzjt_term", "yzjt_place", "plan_name"},
        ),
        ("offline.dict.qckd_liuyou_terms", "最美六有大学生", {"award_name"}),
        ("offline.residue.placeholders_and_old_issue", "TODO 待补充", {"placeholder"}),
        (
            "offline.regex.external_links_and_contacts",
            "微信号：editor123 转发朋友圈领取",
            {"contact", "inducement"},
        ),
    ],
)
def test_text_atomic(ref, sample, categories):
    ctx = context(sample, refs=[ref])
    issues, unknown = registry.run(ctx)
    assert not unknown
    assert categories <= {x.category for x in issues}
    for issue in issues:
        if issue.location.char_span:
            a, b = issue.location.char_span
            assert sample[a:b] == issue.before == issue.location.quote


def test_punctuation_negatives():
    ref = "offline.text.punctuation_gbt15834"
    ctx = context("时间：12:00。Is it correct? Yes, it is! 1,000人；https://example.org/a?b=1", refs=[ref])
    assert registry.run(ctx) == ([], [])


def test_terminology_params_and_quote_exemptions():
    ctx = context(
        "错误组织名。申报类别：文体拓展。",
        "禁止使用“台湾国”。",
        refs=[
            "offline.dict.org_terminology",
            "offline.dict.qckd_liuyou_terms",
            "offline.dict.political_and_sensitive_guard",
        ],
    )
    ctx.rule_bundle.rules[0].params = {"canonical_terms": {"规范组织名": ["错误组织名"]}}
    ctx.rule_bundle.rules[1].params = {"allowed_categories": ["体育拓展"]}
    assert {x.category for x in registry.run(ctx)[0]} == {"org_term", "application_category"}


def test_metadata_credentials_and_non_wechat(tmp_path):
    refs = [
        "offline.meta." + s for s in ["title_and_digest", "cover_and_author", "original_and_aigc", "footer_credits"]
    ] + ["offline.ingest.wx_preview_safety"]
    ctx = context(
        "如侵权请联系我们删除",
        refs=refs,
        meta=DocumentMetadata(title="标" * 65, title_sources={"a": "旧", "b": "新"}, is_temp_preview=True),
    )
    path = tmp_path / "snapshot.html"
    path.write_text("?uin=" + "synthetic-value", encoding="utf-8")
    ctx.doc.sanitized_html_path = str(path)
    found, _ = registry.run(ctx)
    assert {
        "title",
        "title_sources",
        "digest",
        "cover_url",
        "author",
        "copyright_stat",
        "aigc_type",
        "footer_credits",
        "copyright_notice_text",
        "source_url",
    } <= {i.category for i in found}
    assert [i.severity for i in found if i.category == "source_url"] == ["blocker"]
    ctx.rule_bundle.target_platform = "general_doc"
    assert not {"digest", "cover_url", "author", "copyright_stat", "aigc_type"} & {
        i.category for i in registry.run(ctx)[0]
    }


def test_dates_order_actions_and_reference():
    refs = [
        "offline.date.weekday_consistency",
        "offline.links.hidden_and_actionable_entry",
        "offline.logic.claimed_sorting_order",
        "offline.fact.reference_notice_cross_check",
    ]
    ctx = context(
        "1月1日（周三）；2026年2月30日（星期一）。开始时间：12月9日 截止时间：12月8日",
        "按照申报类别及姓名首字母排序",
        "志愿服务类：王明、曹青、许红",
        "学习科研类：尹宁、程亮",
        "点击确认投票，每人仅有一次机会，可选5-10位。",
        refs=refs,
        meta=DocumentMetadata(create_time_iso="2025-12-31T20:00:00Z"),
    )
    ctx.doc.links = [
        LinkEntity("l", "hidden_anchor", url="https://example.org", is_hidden=True, hidden_reasons=["zero_area"])
    ]
    ctx.doc.assets = [AssetRef("a", "image", "cover.png", "123")]
    ctx.reference_text = "每人每天可投1至10票。截止时间：12月7日。"
    issues, u = registry.run(ctx)
    assert {
        "weekday",
        "invalid_date",
        "date_order",
        "hidden_link",
        "missing_action",
        "reference_投票频次",
        "reference_投票范围",
        "reference_截止时间",
    } <= {i.category for i in issues}
    orders = [i for i in issues if i.category == "name_order"]
    assert [i.after for i in orders] == ["曹青、王明、许红", "程亮、尹宁"]
    assert all(i.evidence["inversions"] == 1 for i in orders)
    assert all(
        i.evidence["reference_quote"] in ctx.reference_text for i in issues if i.category.startswith("reference_")
    )
    assert len(INITIAL) > 400 and u
    ctx.doc.metadata.has_vote_widget = True
    assert all(i.category != "missing_action" for i in registry.run(ctx)[0])


def cell(width, theme):
    return RenderCell(
        f"{width}_{theme}",
        "test",
        "测试",
        width,
        650,
        2,
        True,
        theme,
        "ok",
        full_page_screenshot="view.png",
    )


def test_visual_measurements_dedup_and_unavailable():
    keys = [
        "text_overlap",
        "overflow_and_clipping",
        "font_hierarchy",
        "contrast_light_dark",
        "darkmode_assets_and_bg",
        "images_and_qr",
        "whitespace_and_layout",
    ]
    ctx = context(refs=["visual.render." + k for k in keys])
    assert len(registry.run(ctx)[1]) == len(keys)
    cells = [cell(w, t) for w in (320, 375) for t in ("light", "dark")]
    evidence = {"selector": "#p1", "text": "文字", "bbox": [10, 20, 30, 40]}
    for c in cells:
        c.probes = dict(
            text_overlaps=[evidence],
            horizontal_overflows=[evidence],
            font_size_stats={"tiny_text_nodes": [dict(evidence, font_size_px=10)]},
            contrast_issues=[evidence] if c.color_scheme == "dark" else [],
            whitespace_gaps=[dict(evidence, height=410)],
            image_checks=[dict(evidence, broken=True, distorted=False)],
        )
        c.broken_images = 1
    ctx.render_report = RenderReport(
        cells=cells,
        cross_theme_findings=[dict(evidence, reason="背景异常")],
        qr_scan_results=[{"decoded": True}],
    )
    report = build_report(ctx, *registry.run(ctx))
    got = {i.category: i for i in report.issues}
    assert {
        "text_overlaps",
        "small_fonts",
        "low_contrast",
        "horizontal_overflows",
        "broken_images",
        "qr_decoded",
        "cross_theme",
        "whitespace_bands",
    } <= got.keys()
    assert len(got["text_overlaps"].related_locations) == 3
    assert got["text_overlaps"].location.bbox == [10, 20, 30, 40]
    assert got["text_overlaps"].location.screenshot_ref == "view.png"
    assert got["low_contrast"].severity == "major"
    assert report.unverified


@pytest.mark.parametrize(
    "severity,state,status,required,gate,content,release",
    [
        ("blocker", "confirmed", "confirmed", True, True, "blocked", "blocked"),
        ("major", "confirmed", "confirmed", False, False, "needs_revision", "needs_revision"),
        ("minor", "confirmed", "confirmed", False, False, "pass_with_warnings", "pass_with_warnings"),
        ("suggestion", "confirmed", "confirmed", False, False, "pass", "pass"),
        ("info", "confirmed", "confirmed", True, False, "pass", "incomplete"),
        ("info", "confirmed", "confirmed", False, True, "pass", "incomplete"),
        ("blocker", "confirmed", "candidate", False, False, "pass", "incomplete"),
        ("major", "suspected", "confirmed", False, False, "pass", "incomplete"),
    ],
)
def test_gate(severity, state, status, required, gate, content, release):
    ctx = context(refs=["test"])
    r = ctx.rule_bundle.rules[0]
    r.status = status
    if gate:
        ctx.rule_bundle.rules.append(rule("human.workflow.three_review_signoff", mode="human_gate"))
    i = make_issue(ctx, r, "type", "标题", "原因", "建议", severity=severity, state=state)
    report = build_report(ctx, [i], [pending(r, "待核", "核实")] if required else [])
    assert (report.summary["content_verdict"], report.summary["release_verdict"]) == (content, release)
    assert report.issues[0].issue_id == "F-001"
    assert sum(report.summary["severity_counts"].values()) == 1
    if gate:
        assert len(report.human_gates) == 3


def test_reports_and_semantic_bridge(tmp_path):
    secret = "marker" + "-ABCDEFGHIJ"
    url = "https://example.org/?" + "tempkey" + "=" + secret + "&uin=" + secret
    ctx = context("</script><img src=x onerror=alert(1)>" + url, refs=["test"])
    r = ctx.rule_bundle.rules[0]
    ctx.rule_bundle.rules.append(rule("semantic.term", mode="semantic_llm"))
    i = make_issue(ctx, r, "field", "核对", "原因", "建议", block=ctx.doc.blocks[0], before=url, after="替代")
    report = build_report(ctx, [i], [])
    write_json_report(report, tmp_path / "audit.json")
    write_sarif_report(report, tmp_path / "sarif.json")
    write_markdown_report(report, tmp_path / "sheet.md")
    write_html_report(report, tmp_path / "desk.html")
    export_semantic_review_packet(ctx.doc, ctx.rule_bundle, [i], tmp_path / "packet.json")
    for p in tmp_path.iterdir():
        assert secret not in p.read_text(encoding="utf-8")
    assert (
        AuditReport.from_dict(json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))).issues[0].issue_id
        == "F-001"
    )
    sarif = json.loads((tmp_path / "sarif.json").read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0" and sarif["runs"][0]["results"][0]["partialFingerprints"]
    assert "F-001" in (tmp_path / "sheet.md").read_text(encoding="utf-8")
    assert "</script><img" not in (tmp_path / "desk.html").read_text(encoding="utf-8")
    data = json.loads((tmp_path / "packet.json").read_text(encoding="utf-8"))
    assert [r["rule_id"] for r in data["rules"]] == ["semantic.term"]
    raw = i.to_dict()
    raw["rule_id"] = "semantic.term"
    p = tmp_path / "semantic.json"
    p.write_text(json.dumps({"doc_id": ctx.doc.doc_id, "issues": [raw]}), encoding="utf-8")
    imported = import_semantic_findings(p)
    assert imported[0].executor == "semantic_llm" and imported[0].state == "suspected"


def test_pipeline_lazy_components_and_snapshot_reuse(tmp_path, monkeypatch):
    import editorial_review.pipeline as pipe

    create_profiles(tmp_path)
    calls = []
    snap = SnapshotBundle("doc", "markdown", "draft.md", "now", "ok", str(tmp_path))
    ctx = context("截止目前。")
    ctx.doc.source_kind = "markdown"

    def lookup(module, name):
        calls.append(name)
        if name == "load_snapshot":
            return lambda directory: snap
        if name == "parse_snapshot":
            return lambda s: ctx.doc
        pytest.fail(name)

    monkeypatch.setattr(pipe, "component", lookup)
    out = tmp_path / "out"
    report = EditorialReviewPipeline().run(
        None,
        out,
        snapshot_dir=tmp_path,
        rules_dir=tmp_path,
        profile_ids=["p"],
        target_platform="general_doc",
        export_pdf=False,
    )
    assert calls == ["load_snapshot", "parse_snapshot"]
    assert report.coverage["mobile_layout"] == "not_applicable"
    assert (out / "audit_brief.md").is_file()
    assert len(list(out.iterdir())) == 8


def test_real_markdown_pipeline_and_cli(tmp_path):
    pytest.importorskip("editorial_review.parse", exc_type=ImportError)
    src = tmp_path / "活动.md"
    src.write_text("# 本期活动\n\n截止目前，共有10人报名。", encoding="utf-8")
    out = tmp_path / "first"
    assert main(["run", str(src), "--out", str(out), "--platform", "general_doc"]) == 0
    restored = tmp_path / "replay"
    assert (
        main(
            [
                "audit",
                "--snapshot-dir",
                str(out / "snapshot"),
                "--out",
                str(restored),
                "--platform",
                "general_doc",
            ]
        )
        == 0
    )
    for export in (out, restored):
        d = json.loads((export / "audit_report.json").read_text(encoding="utf-8"))
        assert d["document_title"] == "本期活动" and d["coverage"]["mobile_layout"] == "not_applicable"
        assert d["summary"]["release_verdict"] == "incomplete"
        assert "platform_wechat_mp" not in [p["profile_id"] for p in d["profiles_applied"]]
        assert any(i["after"] == "截至目前" for i in d["issues"])
    assert json.loads((out / "normalized_doc.json").read_text(encoding="utf-8")) == json.loads(
        (restored / "normalized_doc.json").read_text(encoding="utf-8")
    )


def test_semantic_receipt_and_offline_redaction(tmp_path):
    from editorial_review.pipeline import semantic_review
    from editorial_review.report.json_exporter import clean_data

    ctx = context("原文片段", refs=["semantic.fact"])
    ctx.rule_bundle.rules[0].mode = "semantic_llm"
    data = {
        "doc_id": ctx.doc.doc_id,
        "snapshot_sha256": ctx.doc.snapshot_sha256,
        "findings": [],
        "reviews": [{"rule_id": "semantic.fact", "status": "completed", "evidence": "核对本期通知第2段"}],
    }
    p = tmp_path / "review.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    assert semantic_review(p, ctx.doc, ctx.rule_bundle) == ([], {"semantic.fact"})
    data["snapshot_sha256"] = "other"
    p.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="快照"):
        semantic_review(p, ctx.doc, ctx.rule_bundle)
    secret = "synth" + "-token-marker"
    data = {"url": "https://example.org/?" + "uin" + "=" + secret, "quote": "摘录 " + secret}
    assert secret not in str(clean_data(data))


def test_card_style_candidate_sorting_across_intro_lines():
    """验证卡片式「先姓名、后类别」排版及导语含「投票时间为」时仍准确检出逆序。"""
    blocks = [
        "以下同学进入网络投票与答辩环节。（按照申报类别及姓名首字母排序）",
        "投票时间为即日起至12月18日12:00。",
        "王小明",
        "社会实践",
        "",
        "王小明，本科生。",
        "李华",
        "社会实践",
        "李华，硕士生。",
        "赵磊",
        "志愿服务",
        "吴迪",
        "志愿服务",
    ]
    ctx = context(*blocks, refs=["offline.logic.claimed_sorting_order"])
    found, missing = registry.run(ctx)
    assert not missing
    by_group = {i.evidence["group"]: i for i in found}
    assert set(by_group) == {"社会实践", "志愿服务"}
    assert by_group["社会实践"].before == "王小明、李华"
    assert by_group["社会实践"].after == "李华、王小明"
    assert by_group["志愿服务"].after == "吴迪、赵磊"


def test_wechat_js_coercion_and_minified_js_no_false_blocker(tmp_path):
    """验证微信 '0' * 1 / .html(false) 常量解析，以及压缩 JS 中合法 key/wxtoken 语法不误报未脱敏阻断。"""
    from bs4 import BeautifulSoup

    from editorial_review.ingest.wechat_mp import static_fields

    sample_html = (
        "<html><body><script>"
        "var msg_title = '测试标题'.html(false);"
        "var copyright_stat = '0' * 1;"
        "var aigc_type = '' * 1 || 0;"
        "window.wxtoken = params['wxtoken'] || ''; var key = obj.key;"
        "</script><div id='js_content'><p>正文</p></div></body></html>"
    )
    js, _ = static_fields(
        BeautifulSoup(sample_html, "html.parser"), {"msg_title", "copyright_stat", "aigc_type"}, "cgiDataNew", set()
    )
    assert js["msg_title"] == "测试标题"
    assert js["copyright_stat"] == 0
    assert js["aigc_type"] == 0

    ctx = context("正文", refs=["offline.ingest.wx_preview_safety"], meta=DocumentMetadata(is_temp_preview=True))
    p = tmp_path / "raw_sanitized.html"
    p.write_text(sample_html, encoding="utf-8")
    ctx.doc.sanitized_html_path = str(p)
    found, _ = registry.run(ctx)
    assert not any(i.severity == "blocker" for i in found)


def test_content_context_compilation_and_submission_calibration():
    """验证多人投稿/候选人汇编与单篇投稿语境下：硬错保留、投稿区文风与跨组织称谓降级为编校建议并标明投稿人。"""
    from editorial_review.parse.context_analyzer import analyze_document_context

    blocks = [
        ContentBlock("b001", 0, "paragraph", "根据评选通知，推荐以下同学进入网络投票。中国科大校团委发布。"),
        ContentBlock("b002", 1, "paragraph", "张同学"),
        ContentBlock("b003", 2, "paragraph", "志愿服务"),
        ContentBlock(
            "b004",
            3,
            "paragraph",
            "张同学，曾任第25届研究生支教队成员，参加西部计划；连续多年蝉联中科大一等奖学金。",
        ),
        ContentBlock("b005", 4, "paragraph", "李同学"),
        ContentBlock("b006", 5, "paragraph", "学习科研"),
        ContentBlock("b007", 6, "paragraph", "李同学，第29届支教队成员，截止目前发表多篇论文。"),
        ContentBlock(
            "b008", 7, "paragraph", "由于微信修改了推送规则，大家可以将“青春科大”加为“星标”，不错过每条团学活动。"
        ),
        ContentBlock("b009", 8, "footer", "编辑｜测试员"),
    ]
    doc = NormalizedDocument(
        doc_id="ctx-test",
        source_kind="wechat_mp_preview",
        metadata=DocumentMetadata(
            title="2026年度最美“六有”大学生等你来投票！",
            account_name="青春科大",
            account_alias="zgkdtw",
            author="",
            copyright_stat=0,
        ),
        blocks=blocks,
    )
    ctx_info = analyze_document_context(doc)
    assert ctx_info["authorship_mode"] == "multi_contributor_compilation"
    assert ctx_info["entry_count"] == 2
    assert blocks[0].extra["provenance"] == "editorial_frame"
    assert blocks[3].extra["provenance"] == "contributed_entry"
    assert blocks[3].extra["contributor_label"] == "张同学"
    assert blocks[7].extra["provenance"] == "account_template_footer"

    from editorial_review.rules.loader import DEFAULT_RULES

    bundle = load_rule_bundle(
        DEFAULT_RULES,
        ["org_ustc_qckd", "org_ustc_yzjt"],
        target_platform="wechat_mp",
        document_kind="public_notice",
        organization="org_ustc_qckd",
    )
    found, _ = registry.run(AuditContext(doc, None, bundle))
    by_cat = {i.category: i for i in found}
    # 投稿区内的跨组织称谓（第25届研究生支教队、西部计划）、校名简称（中科大）及修辞重复（连续多年蝉联）均应降级为 suggestion
    assert by_cat["cohort"].severity == "suggestion"
    assert by_cat["cohort"].evidence["editorial_boundary"] == "cross_org_contributor_reference"
    assert by_cat["cohort"].evidence["contributor_label"] == "张同学"
    assert by_cat["plan_name"].severity == "suggestion"
    assert by_cat["school_alias"].severity == "suggestion"
    assert by_cat["school_alias"].evidence["editorial_boundary"] == "respect_contributor_voice"
    # 投稿区内的硬错别字（截止目前）仍保留 minor 并标出投稿人
    typo_issues = [i for i in found if i.before == "截止目前"]
    assert typo_issues and typo_issues[0].severity == "minor"
    assert typo_issues[0].evidence["contributor_label"] == "李同学"
    # 多人汇编留空作者栏与未标原创给出符合语境的 info 说明
    assert by_cat["author"].severity == "info"
    assert "汇编" in by_cat["copyright_stat"].reason
    # 固定页尾模版区文案标记为 account_template_level
    footer_wordiness = [i for i in found if i.category == "wordiness" and i.location.block_id == "b008"]
    assert footer_wordiness and footer_wordiness[0].evidence["editorial_boundary"] == "account_template_level"


def test_single_submission_override_preserves_editor_note():
    from editorial_review.parse.context_analyzer import analyze_document_context

    blocks = [
        ContentBlock("b001", 0, "paragraph", "编者按：本期邀请支教队员分享一线故事。"),
        ContentBlock("b002", 1, "paragraph", "在海原支教的一年里，我们收获很多。"),
        ContentBlock("b003", 2, "footer", "供稿｜第29届支教队"),
    ]
    doc = NormalizedDocument(
        doc_id="sub-test",
        source_kind="wechat_mp_article",
        metadata=DocumentMetadata(title="支教手记", footer_credits={"供稿": "第29届支教队"}),
        blocks=blocks,
    )
    info = analyze_document_context(doc)
    assert info["authorship_mode"] == "contributed_submission"
    assert blocks[0].extra["provenance"] == "editorial_frame"
    assert blocks[1].extra["provenance"] == "contributed_entry"
    assert blocks[1].extra["contributor_label"] == "第29届支教队"
    assert blocks[2].extra["provenance"] == "account_template_footer"


def test_unresolved_choice_placeholder_and_internal_consistency():
    """验证未定稿多选占位符、残留模板方括号、校区称谓与时段连接符内部一致性检出。"""
    text = (
        "「学术蜗」AI 系列活动【第三期】将于 10:30—12:00 在中区 AI 中心举行。\n"
        "活动主题：「学术蜗」AI 系列沙龙第【三/四】期——AI 与自主学习\n"
        "具体时段：10:30 ~ 12:00\n"
        "活动地点：中校区AI中心"
    )
    ctx = context(text, refs=["offline.residue.placeholders_and_old_issue"])
    found, _ = registry.run(ctx)
    cats = {i.category: i for i in found}
    assert "unresolved_choice_placeholder" in cats
    assert cats["unresolved_choice_placeholder"].severity == "major"
    assert cats["unresolved_choice_placeholder"].before == "【三/四】"
    assert "residual_template_brackets" in cats
    assert cats["residual_template_brackets"].before == "【第三期】"
    assert cats["residual_template_brackets"].after == "第三期"
    assert "campus_alias_inconsistency" in cats
    assert cats["campus_alias_inconsistency"].after == "中校区"
    assert "time_range_inconsistency" in cats
