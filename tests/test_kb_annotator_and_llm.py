"""专名知识库、图文圈注证据截图与模型无关语义审校（DeepSeek等）测试。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from editorial_review.cli import main as cli_main
from editorial_review.knowledge import DEFAULT_KB_PATH, EntityKnowledgeBase, validate_kb
from editorial_review.llm import extract_json_object, run_semantic_audit
from editorial_review.models import ContentBlock, NormalizedDocument
from editorial_review.pipeline import EditorialReviewPipeline


def test_default_kb_valid_and_search():
    assert validate_kb(DEFAULT_KB_PATH) == []
    kb = EntityKnowledgeBase.load(DEFAULT_KB_PATH)
    hits = kb.search("华罗庚")
    assert any(e["entity_id"] == "ustc.elite.hualuogeng" for e in hits)
    assert kb.find_by_term("少年班学院") is not None
    assert kb.find_by_term("中国科大计算机科学与技术学院")["entity_id"] == "ustc.college.cs"


def test_ustc_college_hierarchy_and_unverified_queue():
    kb = EntityKnowledgeBase.load(DEFAULT_KB_PATH)
    doc = NormalizedDocument(
        doc_id="doc-kb-test",
        blocks=[
            ContentBlock("b1", 0, "paragraph", "邵帅副教授2014年本科毕业于中国科大少年班学院华罗庚班。"),
            ContentBlock(
                "b2",
                1,
                "paragraph",
                "王某毕业于中国科大少年班学院（数学科学学院华罗庚班），现就职于中国科大计算机科学学院量子智能前沿实验室，聚焦AgentBench与DeepSeek推理评测。",
            ),
        ],
    )
    findings = kb.check_document(doc)
    # 个人履历“少年班学院华罗庚班”不应误报
    assert not any(f["block"].block_id == "b1" for f in findings)
    # 双一级学院括号套写与漏写“与技术”均应精确检出
    cats = {(f["category"], f["matched"]) for f in findings}
    assert ("ustc_college_hierarchy", "少年班学院（数学科学学院华罗庚班）") in cats
    assert ("ustc_entity_term", "中国科大计算机科学学院") in cats
    hierarchy_hit = next(f for f in findings if f["category"] == "ustc_college_hierarchy")
    assert "少年班学院，入选华罗庚数学科技英才班" in hierarchy_hit["replacement"]

    queue = kb.extract_unverified_entities(doc)
    terms = {item["term"] for item in queue}
    assert "邵帅副教授" in terms
    assert any("量子智能前沿实验室" in t for t in terms)
    assert "AgentBench" in terms
    assert "DeepSeek" in terms
    # 已确认词条“计算机科学与技术学院”等不污染未核验队列
    assert "AI" not in terms


def test_kb_upsert_and_cli(tmp_path: Path, capsys):
    kb_file = tmp_path / "kb.json"
    kb_file.write_text(DEFAULT_KB_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    rc = cli_main(
        [
            "kb",
            "add",
            "--kb-path",
            str(kb_file),
            "--entity-id",
            "ustc.lab.demo",
            "--category",
            "lab",
            "--canonical",
            "类脑智能技术及应用国家工程实验室",
            "--short-names",
            "类脑国家工程实验室",
            "--status",
            "confirmed",
            "--source-title",
            "官网介绍",
            "--source-url",
            "https://www.ustc.edu.cn/",
        ]
    )
    assert rc == 0
    added = json.loads(capsys.readouterr().out)
    assert added["entity_id"] == "ustc.lab.demo"
    assert added["status"] == "confirmed"

    # 再次以 candidate 合并时不降级 confirmed
    kb = EntityKnowledgeBase.load(kb_file)
    merged = kb.upsert_entry(
        {
            "entity_id": "ustc.lab.demo",
            "category": "lab",
            "canonical": "类脑智能技术及应用国家工程实验室",
            "short_names": ["类脑实验室"],
            "status": "candidate",
        }
    )
    assert merged["status"] == "confirmed"
    assert set(merged["short_names"]) >= {"类脑国家工程实验室", "类脑实验室"}

    assert cli_main(["kb", "validate", "--kb-path", str(kb_file)]) == 0
    capsys.readouterr()
    assert cli_main(["kb", "search", "类脑", "--kb-path", str(kb_file)]) == 0
    search_out = json.loads(capsys.readouterr().out)
    assert any(x["entity_id"] == "ustc.lab.demo" for x in search_out)


def test_extract_json_object_deepseek_reasoner():
    raw = """<think>
    我先核对一下少年班学院和华罗庚班的关系，输出 {"fake": true} 不应该被误取。
    </think>
    ```json
    {"issues": [], "reviews": [{"rule_id": "r1", "status": "completed", "evidence": "ok"}], "entity_checks": []}
    ```
    """
    parsed = extract_json_object(raw)
    assert parsed["reviews"][0]["rule_id"] == "r1"


def test_evidence_annotator_generates_circled_pngs(tmp_path: Path):
    html_file = tmp_path / "sample.html"
    html_file.write_text(
        """<!doctype html>
        <html lang="zh-CN"><head><meta charset="utf-8"><title>学术蜗样稿</title>
        <style>
          body { margin: 0; padding: 16px; background: #fff; color: #222; font: 16px/1.7 sans-serif; }
          .card { background: #1e3a4c; color: #fff; padding: 14px; margin-top: -12px; position: relative; z-index: 2; }
        </style></head>
        <body>
          <h1 id="activity-name">学术蜗第【三/四】期活动预告</h1>
          <div id="js_content">
            <p><span>本次活动为学术蜗</span><span>【三/四】</span><span>期分享，主讲人为邵帅副教授。</span></p>
            <p><span>嘉宾毕业于中国科大少年班学院（数学科学学院华罗庚班），时间 10:30 ~ 12:00。</span></p>
            <p style="font-size:18px;font-weight:700;margin-bottom:0;">01 活动亮点</p>
            <div class="card">这里是负边距上移遮挡上方标题的卡片正文内容。</div>
          </div>
        </body></html>""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    report = EditorialReviewPipeline().run(
        str(html_file),
        out_dir,
        profile_ids=["common_editorial", "ustc_campus_media", "platform_wechat_mp"],
        matrix_preset="core",
        annotate_evidence=True,
    )
    assert report.stats.get("annotated_evidence_count", 0) >= 2
    annotated = [i for i in report.issues if i.evidence.get("annotated_evidence_path")]
    assert any("【三/四】" in (i.location.quote or "") for i in annotated)
    assert any(i.category == "ustc_college_hierarchy" for i in annotated)

    for issue in annotated[:5]:
        rel = issue.evidence["annotated_evidence_path"]
        assert issue.location.screenshot_ref == rel
        png_path = out_dir / rel
        assert png_path.is_file()
        with Image.open(png_path) as im:
            assert im.width >= 300 and im.height >= 200
            # 验证确实绘制了高饱和红/橙/蓝圈注像素
            pixels = list(im.get_flattened_data()) if hasattr(im, "get_flattened_data") else list(im.getdata())
            has_highlight = any(
                (r > 200 and g < 80) or (r > 210 and 70 <= g <= 130 and b < 40) or (b > 200 and r < 70)
                for r, g, b in pixels[::17]
            )
            assert has_highlight, f"{rel} 缺少圈注框高亮像素"

    md_text = (out_dir / "audit_report.md").read_text(encoding="utf-8")
    assert "## 重点问题图文圈注证据" in md_text
    assert "evidence/F-" in md_text
    assert "## 专名知识库命中与待核专名队列" in md_text

    html_text = (out_dir / "audit_report.html").read_text(encoding="utf-8")
    assert "web_evidence_path" in html_text
    assert "仅看带圈注截图" in html_text
    assert "轻重缓急与种类总览" in html_text

    # 验证默认同步导出 A4 出版级 PDF 审稿单，以及独立 pdf 子命令可用
    pdf_path = out_dir / "audit_report.pdf"
    assert pdf_path.is_file()
    raw_pdf = pdf_path.read_bytes()
    assert raw_pdf.startswith(b"%PDF-") and len(raw_pdf) > 15_000

    re_pdf = tmp_path / "rebuilt.pdf"
    assert cli_main(["pdf", "--report", str(out_dir / "audit_report.json"), "--out", str(re_pdf)]) == 0
    assert re_pdf.is_file() and re_pdf.read_bytes().startswith(b"%PDF-")


def test_triage_taxonomy_and_role_routing():
    from editorial_review.report import build_triage_summary

    sample_report = {
        "issues": [
            {
                "issue_id": "F-001",
                "dimension": "compliance",
                "category": "territorial_term",
                "severity": "blocker",
                "title": "涉港澳台红线",
                "reason": "红线",
                "suggestion": "停发修正",
                "location": {"area": "body", "quote": "示例"},
                "evidence": {},
            },
            {
                "issue_id": "F-002",
                "dimension": "fact",
                "category": "reference_投票频次",
                "severity": "major",
                "title": "通知投票频次冲突",
                "reason": "与正式通知不一致",
                "suggestion": "核对通知",
                "location": {"area": "body", "quote": "每人仅有一次机会"},
                "evidence": {},
            },
            {
                "issue_id": "F-003",
                "dimension": "layout_visual",
                "category": "text_box_occlusions",
                "severity": "major",
                "title": "深色遮挡",
                "reason": "被卡片遮挡",
                "suggestion": "调整负边距",
                "location": {"area": "visual", "quote": "01 嘉宾介绍"},
                "evidence": {},
            },
            {
                "issue_id": "F-004",
                "dimension": "layout_visual",
                "category": "small_fonts_footer",
                "severity": "suggestion",
                "title": "页尾字号小",
                "reason": "11px",
                "suggestion": "调整模板",
                "location": {"area": "visual", "quote": "编辑"},
                "evidence": {"context_zone": "account_template_footer", "editorial_boundary": "account_template_level"},
            },
            {
                "issue_id": "F-005",
                "dimension": "language",
                "category": "school_alias",
                "severity": "suggestion",
                "title": "简称差异",
                "reason": "来稿",
                "suggestion": "按统稿尺度决定",
                "location": {"area": "body", "quote": "中科大"},
                "evidence": {"context_zone": "contributed_entry", "editorial_boundary": "respect_contributor_voice"},
            },
            {
                "issue_id": "F-006",
                "dimension": "layout_visual",
                "category": "miniprogram_code_detected",
                "severity": "info",
                "title": "微信小程序码",
                "reason": "太阳码",
                "suggestion": "真机扫码",
                "location": {"area": "visual", "quote": ""},
                "evidence": {},
            },
        ]
    }
    tri = build_triage_summary(sample_report)
    assert tri["priority_counts"] == {"P0": 1, "P1": 2, "P2": 0, "P3": 2, "Info": 1}
    assert tri["scope_counts"] == {"article_edit": 4, "template_level": 1, "contributor_voice": 1}
    by_id = {x["issue_id"]: x["triage"] for x in tri["enriched_issues"]}
    assert by_id["F-001"]["priority"] == "P0" and by_id["F-001"]["owner_role"] == "主编 / 审核老师"
    assert by_id["F-002"]["category_label"] == "通知对照偏差（投票频次）"
    assert by_id["F-003"]["owner_role"] == "美编 / 排版"
    assert by_id["F-004"]["scope"] == "template_level"
    assert by_id["F-005"]["scope"] == "contributor_voice"
    assert by_id["F-006"]["owner_role"] == "运营 / 发布"


def test_model_agnostic_semantic_runner_with_mock_deepseek_server(tmp_path: Path, monkeypatch):
    # 构建本地 OpenAI/DeepSeek 兼容假服务端
    captured_auth: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            captured_auth.append(self.headers.get("Authorization", ""))
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            # 验证 deepseek-reasoner 未传入 temperature/response_format
            assert "temperature" not in req
            assert "response_format" not in req
            reply_json = {
                "issues": [
                    {
                        "rule_id": "editorial.names_titles_and_orgs_verified",
                        "category": "fact_guest_bio",
                        "dimension": "fact",
                        "severity": "minor",
                        "state": "suspected",
                        "confidence": "medium",
                        "title": "核实嘉宾实验室全称",
                        "reason": "未入库实验室名称须对照官网确认",
                        "suggestion": "核对学院官网确认实验室正式名称",
                        "before": "量子智能前沿实验室",
                        "after": None,
                        "location": {
                            "area": "body",
                            "block_id": "wrong_id_auto_fix",
                            "quote": "量子智能前沿实验室",
                        },
                        "evidence": {"basis": "entity_verification_queue 核查"},
                    },
                    {
                        "rule_id": "editorial.names_titles_and_orgs_verified",
                        "category": "hallucination_test",
                        "dimension": "fact",
                        "severity": "major",
                        "state": "confirmed",
                        "title": "模型编造的原文",
                        "reason": "用于验证反幻觉拦截",
                        "suggestion": "应被拦截",
                        "location": {
                            "area": "body",
                            "block_id": "b1",
                            "quote": "这段原文在稿件里根本不存在",
                        },
                        "evidence": {"basis": "test"},
                    },
                ],
                "reviews": [
                    {
                        "rule_id": "editorial.names_titles_and_orgs_verified",
                        "status": "completed",
                        "evidence": "已核对全文嘉宾姓名与实验室名称",
                    }
                ],
                "entity_checks": [
                    {
                        "term": "量子智能前沿实验室",
                        "entity_type": "college_or_lab",
                        "status": "needs_web_verification",
                        "canonical_suggestion": "量子智能前沿实验室",
                        "reason": "需查官网核实正式挂牌全称",
                        "reusable_for_kb": True,
                        "kb_candidate": {
                            "entity_id": "ustc.lab.quantum_ai_demo",
                            "category": "lab",
                            "canonical": "量子智能前沿实验室",
                            "nuance_note": "由 DeepSeek 初筛登记为候选词条，待官网复核",
                        },
                    }
                ],
            }
            content = "<think>正在核对专名...</think>\n```json\n" + json.dumps(reply_json, ensure_ascii=False) + "\n```"
            body = json.dumps(
                {
                    "id": "chatcmpl-mock",
                    "model": "deepseek-reasoner",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 90},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        secret_key = "sk-test-secret-never-leak-987654321"  # gitleaks:allow 合成测试值
        monkeypatch.setenv("MOCK_DEEPSEEK_KEY", secret_key)

        md_file = tmp_path / "draft.md"
        md_file.write_text(
            "# 学术分享活动\n\n本次邀请邵帅副教授做报告，其所在团队为量子智能前沿实验室。\n",
            encoding="utf-8",
        )
        kb_copy = tmp_path / "kb_copy.json"
        kb_copy.write_text(DEFAULT_KB_PATH.read_text(encoding="utf-8"), encoding="utf-8")

        out_dir = tmp_path / "out_llm"
        # 先跑一次离线审校产出 packet，再测试 standalone semantic + 合并 pipeline
        EditorialReviewPipeline().run(
            str(md_file),
            out_dir,
            profile_ids=["common_editorial", "ustc_campus_media"],
            target_platform="campus_web",
            skip_render=True,
        )
        sem_out = out_dir / "semantic_findings.json"
        sem_res = run_semantic_audit(
            out_dir / "semantic_review_packet.json",
            sem_out,
            provider="custom",
            model="deepseek-reasoner",
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key_env="MOCK_DEEPSEEK_KEY",
            save_kb_candidates=True,
            kb_path=kb_copy,
        )
        assert captured_auth and captured_auth[0] == f"Bearer {secret_key}"
        assert len(sem_res["issues"]) == 1
        assert len(sem_res["rejected_issues"]) == 1
        assert sem_res["rejected_issues"][0]["reason"] == "quote_not_grounded"
        # 验证 wrong_id_auto_fix 被自动纠偏到真实 block_id
        assert sem_res["issues"][0]["location"]["block_id"] != "wrong_id_auto_fix"
        assert "ustc.lab.quantum_ai_demo" in sem_res["saved_kb_candidate_ids"]

        # 确认自动入库的词条固定为 candidate（不越权写 confirmed）
        kb_after = EntityKnowledgeBase.load(kb_copy)
        saved_entry = next(e for e in kb_after.entries if e["entity_id"] == "ustc.lab.quantum_ai_demo")
        assert saved_entry["status"] == "candidate"

        # 端到端通过 --llm-provider 直接驱动 pipeline
        out_dir2 = tmp_path / "out_llm_direct"
        report2 = EditorialReviewPipeline().run(
            str(md_file),
            out_dir2,
            profile_ids=["common_editorial", "ustc_campus_media"],
            target_platform="campus_web",
            skip_render=True,
            llm_provider="custom",
            llm_model="deepseek-reasoner",
            llm_base_url=f"http://127.0.0.1:{port}/v1",
            llm_api_key_env="MOCK_DEEPSEEK_KEY",
        )
        assert any(i.executor == "semantic_llm" and i.category == "fact_guest_bio" for i in report2.issues)
        # editorial.names_titles_and_orgs_verified 已提交 completed 回执，不应继续挂在 unverified
        assert not any(u.rule_id == "editorial.names_titles_and_orgs_verified" for u in report2.unverified)

        # 确认密钥零泄漏
        for fp in (out_dir / "semantic_findings.json", out_dir / "entity_checks.json", out_dir2 / "audit_report.json"):
            assert secret_key not in fp.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
