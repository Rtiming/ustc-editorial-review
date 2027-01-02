"""验证审核层次升级（自动规则匹配、级联去重、三层作用域、新离线检查）、便捷 CLI/MCP 闭环与三级部署初始化。

所有测试使用合成数据，不含任何真实人名、私人主机或本机路径。
"""

from __future__ import annotations

import json
from pathlib import Path

from editorial_review import cli
from editorial_review.audit import AuditContext, registry
from editorial_review.audit.gate import build_report
from editorial_review.mcp_server import EditorialMCPServer
from editorial_review.models import (
    AssetRef,
    ContentBlock,
    DocumentMetadata,
    NormalizedDocument,
    RenderCell,
    RenderReport,
)
from editorial_review.parse.context_analyzer import analyze_document_context
from editorial_review.report.triage import build_triage_summary, category_label
from editorial_review.rules.loader import load_rule_bundle


def test_offline_timeline_contradiction_dash_and_spacing_checks():
    doc = NormalizedDocument(
        doc_id="syn_timeline_01",
        source_kind="wechat_mp_preview",
        source_ref="wechat_mp://demo/preview#1",
        snapshot_sha256="a" * 64,
        metadata=DocumentMetadata(
            title="学风建设｜新一届读书笔记征集即将开启",
            digest="示例摘要文字长度适中用于测试自动审校规则与时间线校验。",
            author="示例编辑部",
            account_name="中国科学技术大学学生会",
            create_time_iso="2027-01-02T17:00:00+08:00",
        ),
        blocks=[
            ContentBlock("b001", 0, "heading", "新一届读书笔记征集即将开启"),
            ContentBlock(
                "b002",
                1,
                "paragraph",
                "欢迎尝试AI辅助梳理、AI归纳、PDF导出与AI导图。对于 AI 辅助作品请提前确认开源授权。",
            ),
            ContentBlock(
                "b003",
                2,
                "paragraph",
                "请在平台报名并上传材料，报名时间为2026年12月29日——2027年1月5日。",
            ),
        ],
    )
    ctx_info = analyze_document_context(doc)
    assert ctx_info["inferred_org_profile"] == "org_ustc_xsh"
    assert ctx_info["inferred_document_kind"] == "event_preview"

    bundle = load_rule_bundle(organization="org_ustc_xsh", document_kind="event_preview")
    ctx = AuditContext(doc=doc, render_report=None, rule_bundle=bundle)
    found, unknown = registry.run(ctx)
    report = build_report(ctx, found, unknown)
    cats = {i.category for i in report.issues}

    assert "timeline_contradiction" in cats
    assert "date_range_dash" in cats
    assert "cjk_latin_spacing_inconsistency" in cats

    dash_issue = next(i for i in report.issues if i.category == "date_range_dash")
    assert dash_issue.after == "2026年12月29日—2027年1月5日"

    # 验证所有分类标签均为中文（含未知英文 snake_case 兜底）
    for issue in report.issues:
        lbl = category_label(issue.category)
        assert not all(ord(ch) < 128 for ch in lbl), f"裸英文分类泄漏: {issue.category} -> {lbl}"
    assert category_label("custom_llm_timeline_check") == "时间线与排期核对"
    assert category_label("custom_unknown_tag") == "语义与文本审校项"


def test_visual_ancestor_overflow_cascade_collapse_and_template_scope():
    doc = NormalizedDocument(
        doc_id="syn_visual_01",
        source_kind="wechat_mp_preview",
        source_ref="wechat_mp://demo/preview#2",
        snapshot_sha256="b" * 64,
        metadata=DocumentMetadata(title="示例活动预告", account_name="中国科学技术大学学生会"),
        blocks=[
            ContentBlock(
                "b001",
                0,
                "paragraph",
                "",
                dom_selector="#js_content > section:nth-of-type(1) > section:nth-of-type(1)",
                asset_ids=["a_header_gif"],
            ),
            ContentBlock(
                "b002",
                1,
                "paragraph",
                "正文首段正常排版内容。",
                dom_selector="#js_content > section:nth-of-type(1) > section:nth-of-type(2) > p:nth-of-type(1)",
            ),
            ContentBlock(
                "b003",
                2,
                "footer",
                "编辑｜甲乙",
                dom_selector="#js_content > section:nth-of-type(1) > section:nth-of-type(25) > section:nth-of-type(1) > p:nth-of-type(1)",
            ),
            ContentBlock(
                "b004",
                3,
                "footer",
                "终审｜丙丁",
                dom_selector="#js_content > section:nth-of-type(1) > section:nth-of-type(25) > section:nth-of-type(1) > p:nth-of-type(2)",
            ),
        ],
        assets=[
            AssetRef(
                asset_id="a_header_gif",
                kind="image",
                original_url="https://mmbiz.qpic.cn/demo_logo.gif",
                url_hash="c" * 64,
                local_path="assets/demo_logo.gif",
                block_ids=["b001"],
            )
        ],
    )
    analyze_document_context(doc)

    cell = RenderCell(
        cell_id="mobile_small_320_light",
        profile_name="mobile_small_320",
        label="小屏浅色",
        width=320,
        height=568,
        dpr=2.0,
        is_mobile=True,
        color_scheme="light",
        status="ok",
        probes={
            "horizontal_overflows": [
                {
                    "selector": "#js_content > section:nth-of-type(1)",
                    "text": "正文首段正常排版内容。",
                    "scroll_width": 330,
                    "client_width": 280,
                },
                {
                    "selector": "#js_content > section:nth-of-type(1) > section:nth-of-type(25) > section:nth-of-type(1)",
                    "text": "编辑｜甲乙终审｜丙丁",
                    "scroll_width": 330,
                    "client_width": 280,
                },
            ],
            "clipped_text": [
                {
                    "selector": "#js_content",
                    "text": "正文首段正常排版内容。",
                    "clipped_x": True,
                    "clipped_y": False,
                    "scroll_width": 330,
                    "client_width": 280,
                },
                {
                    "selector": "#js_content > section:nth-of-type(1) > section:nth-of-type(25)",
                    "text": "编辑｜甲乙终审｜丙丁",
                    "clipped_x": True,
                    "clipped_y": True,
                    "scroll_width": 322,
                    "client_width": 280,
                },
            ],
        },
    )
    rend = RenderReport(
        doc_id=doc.doc_id,
        cells=[cell],
        cross_theme_findings=[
            {
                "kind": "darkmode_white_box_glare",
                "asset_id": "a_header_gif",
                "title": "不透明纯白底素材在深色模式下呈现明显白块",
                "severity": "suggestion",
            }
        ],
    )
    bundle = load_rule_bundle(organization="org_ustc_xsh")
    ctx = AuditContext(doc=doc, render_report=rend, rule_bundle=bundle)
    found, unknown = registry.run(ctx)
    report = build_report(ctx, found, unknown)

    overflow_issues = [i for i in report.issues if i.category in ("horizontal_overflows", "clipped_text")]
    selectors = {i.location.dom_selector for i in overflow_issues}
    # 顶层 #js_content 与 #js_content > section:nth-of-type(1) 的级联重复项已被折叠
    assert "#js_content" not in selectors
    assert "#js_content > section:nth-of-type(1)" not in selectors
    assert len(overflow_issues) == 2

    triage = build_triage_summary(report.to_dict())
    # 页尾溢出与首屏固定账号头图白块均被准确识别为 template_level（账号模板层）
    assert triage["scope_counts"]["template_level"] >= 3


def test_workspace_init_auto_run_apply_semantic_summary_and_mcp(tmp_path, monkeypatch, capsys):
    cfg_dir = tmp_path / "cfg"
    state_dir = tmp_path / "state"
    ws_dir = tmp_path / "team_ws"
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EDITORIAL_STATE_DIR", str(state_dir))
    for key in ("EDITORIAL_WORKSPACE_DIR", "EDITORIAL_RULES_DIR", "EDITORIAL_KB_PATH", "EDITORIAL_ARCHIVE_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)

    # 1. workspace init + 自定义组织创建 + 绑定
    rc = cli.main(
        [
            "workspace",
            "init",
            str(ws_dir),
            "--create-org",
            "org_demo_college",
            "--org-title",
            "示例学院学生会",
            "--bind",
        ]
    )
    assert rc == 0
    init_res = json.loads(capsys.readouterr().out)
    assert init_res["initialized"] is True
    assert init_res["bound"] is True
    assert (ws_dir / ".gitignore").is_file()
    assert (ws_dir / "规范库" / "profiles" / "org_demo_college.json").is_file()

    # 2. doctor 分层检查与 mcp-config 生成
    assert cli.main(["doctor", "--tier", "standalone"]) == 0
    doc_res = json.loads(capsys.readouterr().out)
    assert doc_res["deployment"]["tiers"]["standalone"]["ok"] is True

    assert cli.main(["mcp-config", "--mode", "review-only", "--default-org", "org_demo_college"]) == 0
    mcp_json = json.loads(capsys.readouterr().out)
    assert mcp_json["mcpServers"]["editorial-review"]["args"] == [
        "mcp",
        "--mode",
        "review-only",
        "--default-org",
        "org_demo_college",
    ]

    assert cli.main(["mcp-config", "--mode", "review-only", "--client", "codex"]) == 0
    assert "[mcp_servers.editorial-review]" in capsys.readouterr().out

    # 3. 免填 --out 的 run 自动建目录并应用工作区 default_org
    draft_md = tmp_path / "春季学术讲座预告.md"
    draft_md.write_text(
        "# 春季学术讲座即将开启\n\n本次活动将于2027年3月15日（星期一）举行，欢迎同学们报名参与。\n",
        encoding="utf-8",
    )
    assert cli.main(["run", str(draft_md), "--skip-render", "--no-pdf"]) == 0
    run_res = json.loads(capsys.readouterr().out)
    auto_out = Path(run_res["out_dir"]).resolve()
    assert auto_out.is_dir() and auto_out.parent == (ws_dir / "cases").resolve()
    assert (auto_out / "audit_brief.md").is_file()
    assert run_res["organization"] == "org_demo_college"
    assert run_res["organization_source"] == "workspace_default"
    first_draft_id = run_res["draft_id"]

    # 4. 写入 semantic_findings.json 并通过 apply-semantic 原地续接同一 draft_id
    pkt = json.loads((auto_out / "semantic_review_packet.json").read_text(encoding="utf-8"))
    sem_payload = {
        "doc_id": pkt["doc_id"],
        "snapshot_sha256": pkt["snapshot_sha256"],
        "issues": [
            {
                "rule_id": "editorial.semantic_logic_science_and_prose",
                "category": "missing_contest_essentials",
                "dimension": "fact",
                "severity": "major",
                "state": "confirmed",
                "title": "预告缺少具体地点与报名入口",
                "reason": "未写明讲座教室与报名方式。",
                "suggestion": "补充具体校区教室与报名渠道。",
                "location": {"area": "body", "block_id": "b002", "quote": "欢迎同学们报名参与"},
                "evidence": {"basis": "活动预告要素核查"},
            }
        ],
        "reviews": [],
    }
    (auto_out / "semantic_findings.json").write_text(json.dumps(sem_payload, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["apply-semantic", str(auto_out), "--no-pdf"]) == 0
    sem_res = json.loads(capsys.readouterr().out)
    assert sem_res["draft_id"] == first_draft_id
    assert sem_res["revision_no"] == 2
    assert sem_res["content_verdict"] == "needs_revision"

    # 5. summary 命令与 MCP editorial_review_summary 工具一致性
    assert cli.main(["summary", first_draft_id]) == 0
    sum_txt = capsys.readouterr().out
    assert "修改意见" in sum_txt and "赛事/活动核心要素缺失" in sum_txt
    assert "门禁待办" not in sum_txt and "改稿复审：" not in sum_txt

    srv = EditorialMCPServer(mode="review-only", archive_dir=state_dir)
    mcp_sum = srv.call_tool("editorial_review_summary", {"target": first_draft_id})
    assert mcp_sum["draft_id"] == first_draft_id
    assert mcp_sum["content_verdict"] == "needs_revision"


def test_poetic_lyrical_prose_exemption_and_non_bottleneck(tmp_path):
    from editorial_review.audit.base import make_issue
    from editorial_review.audit.semantic_bridge import export_semantic_review_packet

    doc = NormalizedDocument(
        doc_id="syn_lyrical_01",
        source_kind="wechat_mp_preview",
        source_ref="wechat_mp://demo/lyrical",
        snapshot_sha256="d" * 64,
        metadata=DocumentMetadata(title="春日读书季｜征集开启", account_name="中国科学技术大学学生会"),
        blocks=[
            ContentBlock("b001", 0, "paragraph", "课堂上写下的一行公式，"),
            ContentBlock("b002", 1, "paragraph", "书页旁标注的一个疑问，"),
            ContentBlock("b003", 2, "paragraph", "记录着我们理解一门课的过程。"),
            ContentBlock("b004", 3, "paragraph", "笔记的形式从不拘泥于纸笔，"),
            ContentBlock("b005", 4, "paragraph", "仍然相信手写的温度，"),
            ContentBlock("b006", 5, "paragraph", "但新工具也应有它的位置。"),
            ContentBlock("b007", 6, "heading", "活动简介"),
            ContentBlock(
                "b008",
                7,
                "paragraph",
                "本次征集面向全体在校同学开放，请按赛道要求提交原创学习材料与说明文档。",
            ),
        ],
    )
    ctx_info = analyze_document_context(doc)
    assert ctx_info["lyrical_block_count"] == 6
    assert "b005" in ctx_info["lyrical_block_ids"]
    assert "b008" not in ctx_info["lyrical_block_ids"]

    bundle = load_rule_bundle(organization="org_ustc_xsh")
    pkt_path = tmp_path / "packet.json"
    export_semantic_review_packet(doc, bundle, [], pkt_path)
    pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
    b005_pkt = next(b for b in pkt["blocks"] if b["block_id"] == "b005")
    assert b005_pkt["rhetorical_register"] == "lyrical"
    assert "可改可不改坚决不改" in pkt["instructions"]

    ctx = AuditContext(doc=doc, render_report=None, rule_bundle=bundle)
    rule_obj = next(r for r in bundle.rules if r.rule_id == "editorial.typos_punctuation_and_numbers")
    from editorial_review.audit.base import _calibrate_issue_for_context

    poetic_finding = make_issue(
        ctx,
        rule_obj,
        "grammar_missing_subject",
        "承前省主语",
        "省略主语我们",
        "可保留原诗意节奏",
        block=doc.blocks[4],
        severity="minor",
    )
    calibrated = _calibrate_issue_for_context(ctx, rule_obj, poetic_finding)
    assert calibrated.severity == "suggestion"
    assert calibrated.evidence.get("editorial_boundary") == "preserve_lyrical_voice"

    report = build_report(ctx, [calibrated], [])
    # 诗意导语中的文风/省主语提示降为 P3 后绝不拉低 content_verdict
    assert report.summary["content_verdict"] == "pass"


def test_svg_title_and_footer_contrast_calibration_and_concise_exporters(tmp_path):
    from editorial_review.report import write_markdown_report, write_pdf_report
    from editorial_review.report.pdf_exporter import build_printable_html
    from editorial_review.report.triage import format_human_locations, merge_title_and_reason

    assert merge_title_and_reason("横向溢出", "横向溢出") == "横向溢出"
    assert merge_title_and_reason("横向溢出", "实测宽 300px 超出容器 280px") == "横向溢出：实测宽 300px 超出容器 280px"
    assert (
        format_human_locations(
            {"area": "visual", "viewport": "320x568@2x", "color_scheme": "light"},
            [{"area": "visual", "viewport": "390x844@3x", "color_scheme": "dark"}],
            context_zone="account_template_footer",
        )
        == "[账号模板] 版面元素 · 320/390px(浅·深色)"
    )

    doc = NormalizedDocument(
        doc_id="syn_contrast_01",
        source_kind="wechat_mp_preview",
        source_ref="wechat_mp://demo/contrast",
        snapshot_sha256="e" * 64,
        metadata=DocumentMetadata(title="示例赛事征集", account_name="中国科学技术大学学生会"),
        blocks=[
            ContentBlock(
                "b001",
                0,
                "svg_text",
                "“示例主题”",
                in_svg_foreign_object=True,
                dom_selector="#js_content > section:nth-of-type(1) > svg:nth-of-type(1) > foreignObject:nth-of-type(1) > p:nth-of-type(1)",
            ),
            ContentBlock(
                "b002",
                1,
                "svg_text",
                "新一届征集开启",
                in_svg_foreign_object=True,
                dom_selector="#js_content > section:nth-of-type(1) > svg:nth-of-type(1) > foreignObject:nth-of-type(1) > p:nth-of-type(2)",
            ),
            ContentBlock(
                "b003",
                2,
                "footer",
                "文章部分图文版权归原作者所有",
                dom_selector="#js_content > section:nth-of-type(28) > p:nth-of-type(1)",
            ),
        ],
    )
    analyze_document_context(doc)

    cell = RenderCell(
        cell_id="mobile_std_390_light",
        profile_name="mobile_std_390",
        label="标准浅色",
        width=390,
        height=844,
        dpr=3.0,
        is_mobile=True,
        color_scheme="light",
        status="ok",
        probes={
            "contrast_issues": [
                {
                    "selector": "#js_content > section:nth-of-type(1) > svg:nth-of-type(1) > foreignObject:nth-of-type(1) > p:nth-of-type(1)",
                    "text": "“示例主题”",
                    "ratio": 1.2,
                    "threshold": 3.0,
                },
                {
                    "selector": "#js_content > section:nth-of-type(28) > p:nth-of-type(1)",
                    "text": "文章部分图文版权归原作者所有",
                    "ratio": 3.6,
                    "threshold": 4.5,
                },
            ]
        },
    )
    rend = RenderReport(doc_id=doc.doc_id, cells=[cell])
    bundle = load_rule_bundle(organization="org_ustc_xsh")
    ctx = AuditContext(doc=doc, render_report=rend, rule_bundle=bundle)
    found, unknown = registry.run(ctx)
    report = build_report(
        ctx,
        found,
        unknown,
        semantic_notes={"editorial.attribution_and_credits": "署名姓名核对无误，改稿后走签发即可。"},
    )

    # SVG foreignObject 艺术字不再误报 P2 low_contrast，页尾灰字降为 P3 low_contrast_footer，两个 SVG 文本块聚合为 1 条
    cats = [i.category for i in report.issues]
    assert "low_contrast" not in cats
    assert "low_contrast_footer" in cats
    assert cats.count("svg_foreign_object") == 1
    assert report.summary["content_verdict"] == "pass"

    # 组织专属签发流生效时不再重复叠加通用 ustc.three_review_three_proof_signoff
    gate_rules = {g.rule_id for g in report.human_gates}
    assert "org.ustc_xsh.four_tier_editorial_signoff" in gate_rules
    assert "ustc.three_review_three_proof_signoff" not in gate_rules

    # semantic_notes 具体待核回执替代“语义规则尚未逐条核验”
    credit_unv = next(u for u in report.unverified if u.rule_id == "editorial.attribution_and_credits")
    assert "署名姓名核对无误" in credit_unv.reason
    assert credit_unv.required is False

    md_path = tmp_path / "compact.md"
    write_markdown_report(report, md_path)
    md_txt = md_path.read_text(encoding="utf-8")
    assert "横向溢出。横向溢出" not in md_txt
    assert "foreignObject:nth-of-type(1)" not in md_txt
    assert "Human Gates" not in md_txt and "发布门禁" not in md_txt

    html_str, _ = build_printable_html(report, tmp_path)
    assert "结论勾选" not in html_str and "发布门禁" not in html_str
    from editorial_review.report import build_brief_printable_html, write_brief_markdown

    brief_md = tmp_path / "brief.md"
    write_brief_markdown(report, brief_md)
    brief_md_txt = brief_md.read_text(encoding="utf-8")
    assert "审稿意见单" in brief_md_txt and "- [ ]" not in brief_md_txt
    brief_html, _ = build_brief_printable_html(report, tmp_path)
    assert "一页精简版" in brief_html and "□" not in brief_html
    _ = write_pdf_report  # 确认导入可用
