"""政治规范词库、社团管指委专项与 review-only MCP 模式测试。"""

from __future__ import annotations

import json
from pathlib import Path

from editorial_review.mcp_server import EditorialMCPServer
from editorial_review.pipeline import EditorialReviewPipeline


def test_political_lexicon_and_stgzw_club_checks(tmp_path: Path):
    # 在临时规范库副本中补充测试社团名录，避免污染真实规范库
    import shutil

    from editorial_review.paths import resolve_rules_dir

    rules_copy = tmp_path / "规范库"
    shutil.copytree(resolve_rules_dir(), rules_copy)
    (rules_copy / "knowledge" / "ustc_student_clubs.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "clubs": [
                    {
                        "canonical": "校学生国标舞协会",
                        "category": "表演艺术类",
                        "unit": "艺术教学中心",
                        "avoid_variants": ["国标舞社", "中科大麦穗国标社"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    draft = tmp_path / "draft.md"
    draft.write_text(
        "# 青年风采展示活动预告\n\n"
        "本次活动由校社联与中科大国标舞协会联合主办，深入学习习近平新时代中国特色社会思想，\n"
        "努力成长为有理想、有担当、有追求、有作为、有品质、有修养的六有大学生，践行红专并进，理实交互校训。\n"
        "活动还将促进中国和台湾、大陆与香港青年交流，展现两弹一星精神。\n"
        "错误写法示例：请避免使用「中港关系」等不规范说法。\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "out"
    report = EditorialReviewPipeline().run(
        draft,
        out_dir,
        rules_dir=rules_copy,
        organization="org_ustc_stgzw",
        skip_render=True,
        export_pdf=False,
        auto_archive=False,
    )
    rule_ids = {i.rule_id for i in report.issues}
    categories = {i.category for i in report.issues}
    quotes = {i.location.quote for i in report.issues}

    assert "ustc.political_and_sensitive_offline_screen" in rule_ids
    assert "org.stgzw.club_official_name" in rule_ids
    assert "org.stgzw.org_terminology" in rule_ids
    assert "territorial_term" in categories
    assert "ustc_liuyou_quote" in categories
    assert "ustc_motto" in categories
    assert "student_club_name" in categories
    # 明确纠错示例中的「中港关系」应豁免不误报
    assert "中港关系" not in quotes
    assert "中国和台湾" in quotes
    assert "大陆与香港" in quotes
    assert "中科大国标舞协会" in quotes


def test_review_only_mcp_boundary_and_run(tmp_path: Path):
    srv = EditorialMCPServer(
        archive_dir=tmp_path / "state",
        default_organization="org_ustc_stgzw",
        mode="review-only",
    )
    listed = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    names = [t["name"] for t in listed["result"]["tools"]]
    assert "editorial_review_run" in names
    assert "editorial_review_apply_semantic" in names
    assert "editorial_rules_list" in names
    assert "ustc_kb_search" in names
    assert "draft_search" in names
    assert "wechat_search" not in names
    assert "stage_to_brain_inbox" not in names

    # 越权调用 search 工具必须报错拒绝
    blocked = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "wechat_search", "arguments": {"query": "六有"}},
        }
    )
    assert blocked["result"]["isError"] is True

    # 正常执行本地审稿并查词库
    draft = tmp_path / "sample.md"
    draft.write_text("# 活动通知\n\n中国科技大学社团活动将在2026年12月5日举行。\n", encoding="utf-8")
    res = srv.call_tool(
        "editorial_review_run",
        {
            "source": str(draft),
            "out_dir": str(tmp_path / "audit_out"),
            "skip_render": True,
            "export_pdf": False,
        },
    )
    assert res["ok"] is True
    assert res["issue_count"] >= 1
    assert any("中国科技大学" in (i.get("quote") or "") for i in res["issues"])

    kb_pol = srv.call_tool("ustc_kb_search", {"query": "六有", "category": "political"})
    assert kb_pol.get("political_terms")
