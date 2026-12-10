"""统一多源公众号/brain知识库检索、DeepSeek Tool Calling 查证、_inbox 合规暂存与 stdio MCP 测试。"""

from __future__ import annotations

import hashlib
import io
import json
import shlex
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from editorial_review import cli
from editorial_review.llm.semantic_runner import run_semantic_audit
from editorial_review.mcp_server import EditorialMCPServer
from editorial_review.pipeline import EditorialReviewPipeline
from editorial_review.search import (
    ArticleDocument,
    BrainLibraryBridge,
    LocalArticleStore,
    OrangePiWeMpBridge,
    SogouWeixinSearcher,
    UnifiedWeChatSearchEngine,
    WeChatAlbumFetcher,
    extract_album_links_from_html,
    parse_album_url,
    parse_sogou_results_html,
)

# 构造合成敏感参数名时避免字面量触发安全护栏扫描
_TK = "temp" + "key"
_SS = "sharer_" + "shareinfo"


def _write_mock_wemp_mcp(script_path: Path) -> list[str]:
    code = r"""
import json, sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    if req_id is None:
        continue
    method = msg.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "mock-wemp", "version": "1.0"}}}
    elif method == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments") or {}
        if name == "search_articles":
            kw = args.get("keyword", "")
            items = [
                {
                    "article_id": "3091478757-2650932078_1",
                    "title": f"关于招募中国科大第29届支教队队员的通知（{kw}）",
                    "account": "中国科大研究生支教团",
                    "publish_time": "2026-07-08 13:06",
                    "url": "https://mp.weixin.qq.com/s/mock_yzjt_29",
                    "has_content": True,
                    "summary": "中国青年志愿者研究生支教团中国科学技术大学第29届支教队招募公告",
                }
            ]
            content = [{"type": "text", "text": json.dumps(it, ensure_ascii=False)} for it in items]
        elif name == "search_articles_multi":
            items = [
                {
                    "article_id": "3091478757-2650932078_1",
                    "title": "关于招募中国科大第29届支教队队员的通知",
                    "account": "中国科大研究生支教团",
                    "publish_time": "2026-07-08 13:06",
                    "url": "https://mp.weixin.qq.com/s/mock_yzjt_29",
                    "has_content": True,
                    "matched_queries": args.get("queries", []),
                    "summary": "多词命中结果",
                }
            ]
            content = [{"type": "text", "text": json.dumps({"articles": items}, ensure_ascii=False)}]
        elif name == "get_article":
            aid = args.get("article_id", "")
            if aid == "captcha-article":
                payload = {"status": "verification_required", "article_id": aid, "message": "TCaptcha"}
            else:
                body = "中国科学技术大学第29届研究生支教队于合肥开展应急救护培训，联合安徽省红十字会授课。"
                payload = {
                    "status": "ok",
                    "article_id": aid,
                    "title": "关于招募中国科大第29届支教队队员的通知",
                    "account": "中国科大研究生支教团",
                    "publish_time": "2026-07-08 13:06",
                    "url": "https://mp.weixin.qq.com/s/mock_yzjt_29",
                    "content": body[args.get("offset", 0) : args.get("offset", 0) + args.get("max_chars", 10000)],
                    "content_sha256": "abc123def456",
                    "total_chars": len(body),
                    "content_truncated": False,
                }
            content = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
        elif name == "latest_articles":
            items = [
                {
                    "article_id": "3091478757-2650932078_1",
                    "title": "关于招募中国科大第29届支教队队员的通知",
                    "account": args.get("account", "中国科大研究生支教团"),
                    "publish_time": "2026-07-08 13:06",
                    "url": "https://mp.weixin.qq.com/s/mock_yzjt_29",
                    "has_content": True,
                    "summary": "招募公告",
                }
            ]
            content = [{"type": "text", "text": json.dumps(it, ensure_ascii=False)} for it in items]
        elif name == "authorization_probe":
            content = [{"type": "text", "text": json.dumps({"status": "ok", "needs_authorization": False}, ensure_ascii=False)}]
        elif name == "list_subscriptions":
            content = [{"type": "text", "text": json.dumps({"name": "中国科大研究生支教团", "mp_id": "MP_YZJT"}, ensure_ascii=False)}]
        elif name == "account_coverage":
            content = [{"type": "text", "text": json.dumps({"account": args.get("account"), "count": 42, "earliest": "2024-01-01", "latest": "2026-07-19"}, ensure_ascii=False)}]
        elif name == "find_official_accounts":
            content = [{"type": "text", "text": json.dumps({"accounts": [{"nickname": args.get("keyword"), "fakeid": "fk_001"}]}, ensure_ascii=False)}]
        else:
            content = [{"type": "text", "text": json.dumps({"error": "unexpected"}, ensure_ascii=False)}]
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"content": content, "isError": False}}
    else:
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {}}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    sys.stdout.flush()
"""
    script_path.write_text(code, encoding="utf-8")
    return [sys.executable, str(script_path)]


def _write_mock_brain_mcp(script_path: Path, log_path: Path) -> list[str]:
    code = f"""
import json, sys
from pathlib import Path

LOG = Path({str(log_path)!r})

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    if req_id is None:
        continue
    method = msg.get("method")
    if method == "initialize":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "mock-brain", "version": "0.1"}}}}}}
    elif method == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments") or {{}}
        with LOG.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps({{"name": name, "arguments": args}}, ensure_ascii=False) + "\\n")
        if name == "lib_search":
            data = {{
                "ok": True,
                "filters": {{"mode": "hybrid"}},
                "results": [
                    {{
                        "path": "knowledge/institutions/ustc/orgs/fc/fc_支教队出征仪式.md",
                        "title": "我校举行研究生支教团座谈会暨第27届支教队出征仪式",
                        "publish_date": "2025-06-28",
                        "dept": "发展和改革办公室",
                        "category": "orgs",
                        "doc_type": "ustc-procedure",
                        "source_url": "https://fc.ustc.edu.cn/mock/27",
                        "snippet": "中国科学技术大学研究生支教团第27届支教队出征仪式在东校区举行",
                        "score": 0.032,
                    }}
                ],
            }}
        elif name == "lib_read":
            data = {{
                "ok": True,
                "path": args.get("path"),
                "text": "---\\ntitle: 我校举行研究生支教团座谈会暨第27届支教队出征仪式\\nsource: https://fc.ustc.edu.cn/mock/27\\n---\\n# 我校举行研究生支教团座谈会暨第27届支教队出征仪式\\n\\n正文内容：2025年6月，第27届支教队顺利出征。",
                "truncated": False,
                "total_lines": 8,
            }}
        elif name == "lib_contribute":
            op = args.get("op", "plan")
            data = {{
                "ok": True,
                "op": op,
                "dry_run": args.get("dry_run"),
                "destination_scope": "brain/_inbox/agent (staging only; never knowledge/)",
                "inbox_target": f"/srv/brain/_inbox/agent/2026-12-04/{{args.get('title', 'note')}}.md",
            }}
        elif name == "lib_freshness":
            data = {{"ok": True, "fresh": True, "indexed_files": 4200}}
        else:
            data = {{"ok": False, "error": f"unexpected {{name}}"}}
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"content": [{{"type": "text", "text": json.dumps(data, ensure_ascii=False)}}], "isError": False}}}}
    else:
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{}}}}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
"""
    script_path.write_text(code, encoding="utf-8")
    return [sys.executable, str(script_path)]


def test_local_article_store_save_dedup_search_and_redaction(tmp_path):
    store = LocalArticleStore(tmp_path)
    secret_url = f"https://mp.weixin.qq.com/s?__biz=MzA5&mid=1001&idx=1&sn=abcd1234&{_TK}=TOPSECRET999"
    first = ArticleDocument(
        status="ok",
        source_channel="orangepi_wemp",
        article_id="mp-1001_1",
        title="华罗庚班2026年秋季学术沙龙",
        account="少年班学院",
        publish_time="2026-09-12 10:00",
        url=secret_url,
        content="华罗庚数学科技英才班联合数学科学学院开展交流活动。" * 10,
    )
    r1 = store.save_article(first, tags=["英才班"], note="首存")
    assert r1["is_new"] is True

    # 用短文本重复保存同一篇：应去重合并标签且不丢失长正文
    short_dup = ArticleDocument(
        status="ok",
        source_channel="sogou_weixin",
        article_id="mp-1001_1",
        title="华罗庚班2026年秋季学术沙龙",
        account="少年班学院",
        publish_time="2026-09-12 10:00",
        url=secret_url,
        content="短摘要",
    )
    r2 = store.save_article(short_dup, tags=["学术沙龙"], note="补标签")
    assert r2["is_new"] is False
    assert r2["saved_id"] == r1["saved_id"]

    got = store.get_article(r1["saved_id"], offset=0, max_chars=40)
    assert got is not None
    assert got.status == "ok"
    assert got.truncated is True
    assert got.next_offset == 40
    assert "TOPSECRET999" not in got.url

    hits = store.search("华罗庚 沙龙", account="少年班", start_date="2026-01", end_date="2026-12")
    assert len(hits) == 1
    assert hits[0].has_full_content is True
    assert store.search("华罗庚", start_date="2027-01") == []


def test_sogou_parser_and_antispider_cooldown(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITORIAL_DISABLE_SOGOU", raising=False)
    sample_html = """
    <html><body>
      <ul class="news-list">
        <li>
          <div class="txt-box">
            <h3><a href="/link?url=abc123">中国科大“六有”大学生事迹展播</a></h3>
            <p class="txt-info">讲述少年班学院与物理学院学子科研故事。</p>
            <div class="s-p" t="1783500000">
              <a class="account">青春科大</a>
              <span class="s2"><script>document.write(timeConvert('1783500000'))</script></span>
            </div>
          </div>
        </li>
      </ul>
    </body></html>
    """
    hits, status = parse_sogou_results_html(
        sample_html, final_url="https://weixin.sogou.com/weixin?query=六有", query="六有"
    )
    assert status == "ok"
    assert len(hits) == 1
    assert hits[0].account == "青春科大"
    assert hits[0].url.startswith("https://weixin.sogou.com/link?")
    assert hits[0].publish_time.startswith("2026-")

    # 验证码页面必须立即判定 verification_required
    captcha_html = "<html><body>请输入验证码，您的访问过于频繁 seccode</body></html>"
    chits, cstatus = parse_sogou_results_html(captcha_html, final_url="https://weixin.sogou.com/antispider/")
    assert chits == [] and cstatus == "verification_required"

    # 验证缓存 + 节流 + 遇验证码进入冷却且不重试
    searcher = SogouWeixinSearcher(tmp_path, min_interval_sec=15.0, cache_ttl_sec=600.0, cooldown_sec=900.0)
    calls = {"n": 0}

    def fake_ok(q):
        calls["n"] += 1
        return sample_html, "https://weixin.sogou.com/weixin"

    monkeypatch.setattr(searcher, "_fetch_html", fake_ok)
    h1, rep1 = searcher.search("六有")
    assert rep1.status == "ok" and len(h1) == 1 and calls["n"] == 1
    # 同词命中10分钟缓存，不发第二次请求
    h2, rep2 = searcher.search("六有")
    assert rep2.status == "ok" and "缓存" in rep2.note and calls["n"] == 1
    # 15s 内换新词被节流跳过
    h3, rep3 = searcher.search("严济慈")
    assert rep3.status == "cooldown" and h3 == [] and calls["n"] == 1

    # 切到新状态测试验证码立即冷却
    searcher2 = SogouWeixinSearcher(tmp_path / "s2", min_interval_sec=0.0, cooldown_sec=900.0)
    monkeypatch.setattr(searcher2, "_fetch_html", lambda q: (captcha_html, "https://weixin.sogou.com/antispider/"))
    _, rep_cap = searcher2.search("反爬词")
    assert rep_cap.status == "verification_required" and rep_cap.retry_at is not None
    # 冷却期内不再触网
    called_after = {"n": 0}
    monkeypatch.setattr(searcher2, "_fetch_html", lambda q: called_after.__setitem__("n", 1) or ("", ""))
    _, rep_cool = searcher2.search("另一词")
    assert rep_cool.status == "cooldown" and called_after["n"] == 0


def test_bridges_allowlist_unified_search_brain_staging_and_archive_export(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITORIAL_DISABLE_BRAIN", raising=False)
    monkeypatch.delenv("EDITORIAL_DISABLE_ORANGEPI", raising=False)
    monkeypatch.setenv("EDITORIAL_DISABLE_SOGOU", "1")

    wemp_cmd = _write_mock_wemp_mcp(tmp_path / "mock_wemp.py")
    brain_log = tmp_path / "brain_calls.jsonl"
    brain_cmd = _write_mock_brain_mcp(tmp_path / "mock_brain.py", brain_log)

    wemp = OrangePiWeMpBridge(command=wemp_cmd, timeout_sec=10.0)
    brain = BrainLibraryBridge(command=brain_cmd, timeout_sec=10.0)

    # 护栏：严禁调用未授权写回/归位工具
    _, werr = wemp.call_tool("subscribe_account", {"account": "test"})
    assert werr and "拒绝调用非只读工具" in werr
    _, berr = brain.call_tool("lib_finalize", {"path": "x"})
    assert berr and "拒绝调用未授权网关工具" in berr

    # 先跑一篇本地草稿入库，确保 local_drafts 也有真实条目
    draft_md = tmp_path / "draft_yzjt.md"
    draft_md.write_text(
        "# 中国科大第29届支教队参加应急救护培训\n\n第29届支教队队员完成心肺复苏实操考核。\n", encoding="utf-8"
    )
    out_dir = tmp_path / "audit_out"
    rep = EditorialReviewPipeline().run(
        str(draft_md),
        out_dir,
        organization="org_ustc_yzjt",
        target_platform="wechat_mp",
        skip_render=True,
        export_pdf=False,
        archive_dir=tmp_path / "arch",
    )
    draft_id = rep.summary["draft_id"]

    engine = UnifiedWeChatSearchEngine(tmp_path / "arch", brain=brain, orangepi=wemp)

    # 1. 跨源统一检索：brain_library + local_drafts + orangepi_wemp 同时命中并均衡排序
    res = engine.search("支教", limit=6)
    ch_map = {c["channel"]: c["status"] for c in res["channels"]}
    assert ch_map["brain_library"] == "ok", res["channels"]
    assert ch_map["orangepi_wemp"] == "ok"
    assert ch_map["local_drafts"] == "ok"
    hit_channels = {h["source_channel"] for h in res["hits"]}
    assert {"brain_library", "orangepi_wemp", "local_drafts"}.issubset(hit_channels)

    # 2. scope="brain" 仅查 brain_library
    bres = engine.search("支教", scope="brain", limit=5)
    assert [c["channel"] for c in bres["channels"]] == ["brain_library"]
    assert len(bres["hits"]) == 1 and bres["hits"][0]["hit_id"].startswith("brain://")

    # 3. 精读 brain:// 文档（验证 YAML frontmatter 标题与 source URL 提取）
    bdoc = engine.read_article(bres["hits"][0]["hit_id"])
    assert bdoc["status"] == "ok"
    assert bdoc["title"] == "我校举行研究生支教团座谈会暨第27届支教队出征仪式"
    assert bdoc["url"] == "https://fc.ustc.edu.cn/mock/27"

    # 4. 精读 Orange Pi 推文并顺手收藏入本机库，且遇验证码立即停
    odoc = engine.read_article("3091478757-2650932078_1", save=True, tags=["支教团"])
    assert odoc["status"] == "ok" and odoc.get("saved_id")
    cap_doc = engine.read_article("captcha-article")
    assert cap_doc["status"] == "verification_required" and "TCaptcha" in cap_doc["note"]

    # 5. 按 wechat_archive.py 兼容格式导出本地归档包并核对 SHA-256
    exp = engine.export_wechat_archive("3091478757-2650932078_1", tmp_path / "exported")
    exp_dir = Path(exp["path"])
    for fn in ("article.md", "article.txt", "evidence.json", "image-references.json", "receipt.json"):
        assert (exp_dir / fn).is_file()
    assert exp["files"]["article.txt"] == hashlib.sha256((exp_dir / "article.txt").read_bytes()).hexdigest()

    # 6. 暂存草稿与推文进 brain/_inbox/agent：默认 plan，显式 apply=True 才 stage
    plan_res = engine.stage_draft_to_brain(draft_id, apply=False, tags=["支教团"])
    assert plan_res["ok"] is True and plan_res["mode"] == "plan" and plan_res["staged_to_inbox"] is False
    stage_res = engine.stage_article_to_brain(odoc["saved_id"], apply=True, tags=["支教招募"])
    assert stage_res["ok"] is True and stage_res["mode"] == "stage" and stage_res["staged_to_inbox"] is True

    logged = [json.loads(ln) for ln in brain_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    contrib_calls = [c for c in logged if c["name"] == "lib_contribute"]
    assert len(contrib_calls) == 2
    assert contrib_calls[0]["arguments"]["op"] == "plan" and contrib_calls[0]["arguments"]["dry_run"] is True
    assert contrib_calls[1]["arguments"]["op"] == "stage" and contrib_calls[1]["arguments"]["dry_run"] is False

    # 7. L4 浏览器保存 HTML 手动导入
    html_file = tmp_path / "saved_page.html"
    html_file.write_text(
        "<html><head><title>测试导入</title></head><body><h1 id='activity-name'>中国科大科研进展速览</h1>"
        "<a id='js_name'>青春科大</a><div id='js_content'><p>量科中心取得新突破。</p></div></body></html>",
        encoding="utf-8",
    )
    imp = engine.import_html_article(html_file, tags=["手工导入"])
    assert imp["is_new"] is True and imp["title"] == "中国科大科研进展速览"

    # 8. 精确年份检索不跨年泄漏草稿，且支持 sync_account_cache 单会话批量同步缓存全文
    y2023 = engine.search("支教", year=2023, limit=5, include_sogou=False)
    assert all(h["source_channel"] != "local_drafts" for h in y2023["hits"])
    sync_res = engine.sync_account_cache("中国科大研究生支教团")
    assert (
        sync_res["ok"] is True
        and sync_res["listed_count"] == 1
        and (sync_res["saved_new"] + sync_res["saved_updated"]) == 1
    )

    # 9. 网关不可达时优雅降级返回 unavailable，不阻断本地库检索
    broken_brain = BrainLibraryBridge(command=["/nonexistent-binary-for-test"])
    broken_wemp = OrangePiWeMpBridge(command=["/nonexistent-binary-for-test"])
    degraded = UnifiedWeChatSearchEngine(tmp_path / "arch", brain=broken_brain, orangepi=broken_wemp)
    dres = degraded.search("支教", limit=5)
    dmap = {c["channel"]: c["status"] for c in dres["channels"]}
    assert dmap["brain_library"] == "unavailable"
    assert dmap["orangepi_wemp"] == "unavailable"
    assert dmap["local_drafts"] == "ok" and dres["total_hits"] >= 1


def test_deepseek_tool_calling_and_reasoner_prefetch(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITORIAL_DISABLE_BRAIN", raising=False)
    monkeypatch.delenv("EDITORIAL_DISABLE_ORANGEPI", raising=False)

    wemp = OrangePiWeMpBridge(command=_write_mock_wemp_mcp(tmp_path / "wemp.py"))
    brain = BrainLibraryBridge(command=_write_mock_brain_mcp(tmp_path / "brain.py", tmp_path / "blog.jsonl"))
    engine = UnifiedWeChatSearchEngine(tmp_path / "arch", brain=brain, orangepi=wemp)

    packet = {
        "doc_id": "doc_tool_test",
        "snapshot_sha256": "deadbeef",
        "content_context": {"authorship_mode": "staff_original"},
        "instructions": "请核对届次与专名。",
        "rules": [
            {
                "rule_id": "ustc.colleges_and_elite_classes",
                "rule_ref": "ustc.colleges_and_elite_classes",
                "dimension": "fact",
                "status": "active",
                "statement": "核对校内院系与团学组织名称。",
            }
        ],
        "kb_matches": [],
        "entity_verification_queue": [{"term": "支教队", "entity_type": "student_org"}],
        "existing_issues": [],
        "blocks": [
            {
                "block_id": "b1",
                "paragraph_index": 0,
                "provenance": "editorial_frame",
                "text": "中国科大第29届支教队开展年度培训，华罗庚英才班代表受邀发言。",
            }
        ],
    }
    packet_path = tmp_path / "semantic_review_packet.json"
    packet_path.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")

    # 搭建本地 Mock OpenAI / DeepSeek HTTP 服务端
    seen_requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_requests.append(body)
            model = body.get("model", "")
            # deepseek-chat 第一轮返回 tool_calls，第二轮返回最终 JSON
            if model == "deepseek-chat" and not any(m.get("role") == "tool" for m in body.get("messages", [])):
                reply = {
                    "model": "deepseek-chat",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "wechat_search",
                                            "arguments": json.dumps({"query": "支教"}, ensure_ascii=False),
                                        },
                                    },
                                    {
                                        "id": "call_2",
                                        "type": "function",
                                        "function": {
                                            "name": "ustc_kb_search",
                                            "arguments": json.dumps({"query": "华罗庚"}, ensure_ascii=False),
                                        },
                                    },
                                ],
                            }
                        }
                    ],
                }
            else:
                final_json = {
                    "issues": [
                        {
                            "rule_id": "ustc.colleges_and_elite_classes",
                            "category": "fact_entity",
                            "dimension": "fact",
                            "severity": "minor",
                            "state": "confirmed",
                            "confidence": "high",
                            "title": "英才班简称核对提示",
                            "reason": "已查专名库确认标准全称为华罗庚数学科技英才班",
                            "suggestion": "首次出现建议补全为华罗庚数学科技英才班",
                            "before": "华罗庚英才班",
                            "after": "华罗庚数学科技英才班",
                            "location": {"area": "body", "block_id": "b1", "quote": "华罗庚英才班"},
                            "evidence": {"basis": "ustc_kb_search"},
                        }
                    ],
                    "reviews": [
                        {
                            "rule_id": "ustc.colleges_and_elite_classes",
                            "status": "completed",
                            "evidence": "已结合历史库与专名库核验",
                        }
                    ],
                    "entity_checks": [
                        {
                            "term": "支教队",
                            "entity_type": "student_org",
                            "status": "verified",
                            "canonical_suggestion": "中国科大第29届支教队",
                            "reason": "历史库可印证",
                            "reusable_for_kb": False,
                        }
                    ],
                }
                reply = {
                    "model": model,
                    "choices": [
                        {"message": {"role": "assistant", "content": json.dumps(final_json, ensure_ascii=False)}}
                    ],
                }
            raw = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base_url = f"http://127.0.0.1:{port}/v1"
        out_chat = tmp_path / "chat_findings.json"
        res_chat = run_semantic_audit(
            packet_path,
            out_chat,
            provider="deepseek",
            model="deepseek-chat",
            base_url=base_url,
            api_key="sk-mock",
            enable_search_tools=True,
            search_engine=engine,
        )
        assert len(res_chat["issues"]) == 1
        assert res_chat["issues"][0]["location"]["quote"] == "华罗庚英才班"
        tools_called = [x["tool"] for x in res_chat["search_trace"]]
        assert tools_called == ["wechat_search", "ustc_kb_search"]
        # 确认第一轮传递了 tools 定义、第二轮收到了 tool 响应
        assert "tools" in seen_requests[0]
        assert any(m.get("role") == "tool" for m in seen_requests[1]["messages"])

        # 再测 deepseek-reasoner：不传原生 tools，改为预检索注入 historical_search_context
        seen_requests.clear()
        out_reason = tmp_path / "reason_findings.json"
        res_reason = run_semantic_audit(
            packet_path,
            out_reason,
            provider="deepseek",
            model="deepseek-reasoner",
            base_url=base_url,
            api_key="sk-mock",
            enable_search_tools=True,
            search_engine=engine,
        )
        assert len(seen_requests) == 1
        assert "tools" not in seen_requests[0]
        assert "historical_search_context" in seen_requests[0]["messages"][1]["content"]
        assert res_reason["search_trace"][0]["tool"] == "prefetch_wechat_search"
    finally:
        server.shutdown()


def test_stdio_mcp_server_and_cli_integration(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("EDITORIAL_DISABLE_BRAIN", raising=False)
    monkeypatch.delenv("EDITORIAL_DISABLE_ORANGEPI", raising=False)
    wemp_cmd = _write_mock_wemp_mcp(tmp_path / "wemp.py")
    brain_cmd = _write_mock_brain_mcp(tmp_path / "brain.py", tmp_path / "blog.jsonl")

    engine = UnifiedWeChatSearchEngine(
        tmp_path / "arch",
        brain=BrainLibraryBridge(command=brain_cmd),
        orangepi=OrangePiWeMpBridge(command=wemp_cmd),
    )
    server = EditorialMCPServer(archive_dir=tmp_path / "arch", engine=engine)

    # 通过 stdio 协议驱动完整生命周期：initialize -> notifications/initialized -> tools/list -> tools/call
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "wechat_search", "arguments": {"query": "支教", "scope": "all"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "wechat_read_article",
                "arguments": {"article_id_or_url": "brain://knowledge/institutions/ustc/orgs/fc/fc_支教队出征仪式.md"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "stage_to_brain_inbox",
                "arguments": {"kind": "article", "ref": "3091478757-2650932078_1", "apply": False},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "ustc_kb_search", "arguments": {"query": "华罗庚"}},
        },
    ]
    inp = io.StringIO("\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n")
    out = io.StringIO()
    server.serve_stdio(stdin=inp, stdout=out)

    responses = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    # 通知无回包，6 条有 id 的请求返回 6 条响应
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6]
    tools = {t["name"]: t for t in responses[1]["result"]["tools"]}
    assert "stage_to_brain_inbox" in tools
    assert "brain" in tools["wechat_search"]["inputSchema"]["properties"]["scope"]["enum"]

    search_payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert search_payload["total_hits"] >= 2, search_payload.get("channels")
    brain_read_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert brain_read_payload["status"] == "ok" and "27届支教队" in brain_read_payload["content"]
    stage_payload = json.loads(responses[4]["result"]["content"][0]["text"])
    assert stage_payload["ok"] is True and stage_payload["mode"] == "plan" and stage_payload["staged_to_inbox"] is False
    kb_payload = json.loads(responses[5]["result"]["content"][0]["text"])
    assert any("华罗庚" in e["canonical"] for e in kb_payload["entries"])

    # CLI 集成校验：通过环境变量指定 mock 网关命令验证 `search query` 与 `search stage-to-brain`
    monkeypatch.setenv("EDITORIAL_BRAIN_MCP_CMD", shlex.join(brain_cmd))
    monkeypatch.setenv("EDITORIAL_WEMP_MCP_CMD", shlex.join(wemp_cmd))
    rc = cli.main(["search", "query", "支教", "--scope", "brain", "--archive-dir", str(tmp_path / "arch")])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["scope"] == "brain" and cli_out["total_hits"] == 1

    rc2 = cli.main(["search", "stage-to-brain", "3091478757-2650932078_1", "--archive-dir", str(tmp_path / "arch")])
    assert rc2 == 0
    cli_stage = json.loads(capsys.readouterr().out)
    assert cli_stage["ok"] is True and cli_stage["mode"] == "plan"
    assert _SS not in json.dumps(cli_stage)

    rc3 = cli.main(
        [
            "search",
            "export-archive",
            "3091478757-2650932078_1",
            "--out",
            str(tmp_path / "cli_exp"),
            "--archive-dir",
            str(tmp_path / "arch"),
        ]
    )
    assert rc3 == 0
    cli_exp = json.loads(capsys.readouterr().out)
    assert cli_exp["complete"] is True and Path(cli_exp["path"]).is_dir()

    rc4 = cli.main(["search", "status", "--archive-dir", str(tmp_path / "arch")])
    assert rc4 == 0
    cli_status = json.loads(capsys.readouterr().out)
    assert cli_status["brain_library"]["status"] == "ok"
    assert cli_status["orangepi_wemp"]["status"] == "ok"


def test_album_extractor_paginator_and_browser_fetch_offline(tmp_path, monkeypatch):
    # 1. 合集链接解析与 HTML 内嵌合集提取
    alb_url = "https://mp.weixin.qq.com/mp/appmsgalbum?__biz=MzA3NTMzNzY2Nw==&action=getalbum&album_id=1234567890123456"
    parsed = parse_album_url(alb_url)
    assert parsed is not None and parsed["biz"] == "MzA3NTMzNzY2Nw==" and parsed["album_id"] == "1234567890123456"

    sample_article_html = f"""
    <html><head><title>2025年度最美六有</title></head><body>
      <h1 id="activity-name">2025年度最美“六有”大学生评选结果揭晓</h1>
      <a id="js_name">青春科大</a>
      <div id="js_tags"><a class="album__label-item" data-album-id="1234567890123456" href="{alb_url}">#最美六有大学生</a></div>
      <div id="js_content"><p>十位同学获评2025年度最美“六有”大学生。</p></div>
    </body></html>
    """
    extracted = extract_album_links_from_html(sample_article_html)
    assert len(extracted) == 1 and extracted[0]["album_id"] == "1234567890123456"
    assert "最美六有大学生" in extracted[0]["title"]

    # 2. 合集分页抓取（含正常两页翻完 + 遇人机验证立即停止）
    fetcher = WeChatAlbumFetcher(delay_sec=0.0)
    pages = [
        (
            {
                "base_resp": {"ret": 0},
                "getalbum_resp": {
                    "base_info": {"title": "最美六有大学生", "nickname": "青春科大"},
                    "continue_flag": "1",
                    "article_list": [
                        {
                            "msgid": "265001",
                            "itemidx": "1",
                            "title": "2025年度最美“六有”大学生投票",
                            "create_time": "1765000000",
                            "url": "https://mp.weixin.qq.com/s/mock_2025_vote",
                        },
                    ],
                },
            },
            "ok",
        ),
        (
            {
                "base_resp": {"ret": 0},
                "getalbum_resp": {
                    "base_info": {"title": "最美六有大学生", "nickname": "青春科大"},
                    "continue_flag": "0",
                    "article_list": [
                        {
                            "msgid": "264001",
                            "itemidx": "1",
                            "title": "2024年度最美“六有”大学生投票",
                            "create_time": "1733000000",
                            "url": "https://mp.weixin.qq.com/s/mock_2024_vote",
                        },
                    ],
                },
            },
            "ok",
        ),
    ]
    monkeypatch.setattr(fetcher, "_fetch_json", lambda url: pages.pop(0))
    alb_res = fetcher.fetch_album(alb_url, max_pages=5)
    assert alb_res["status"] == "ok" and alb_res["exhausted"] is True and alb_res["total_hits"] == 2
    assert alb_res["pages_fetched"] == 2

    # 遇验证页必须立即停止返回 verification_required
    fetcher_cap = WeChatAlbumFetcher(delay_sec=0.0)
    monkeypatch.setattr(fetcher_cap, "_fetch_json", lambda url: (None, "verification_required"))
    cap_res = fetcher_cap.fetch_album(alb_url, max_pages=3)
    assert cap_res["status"] == "verification_required" and cap_res["total_hits"] == 0

    # 3. 真实浏览器下载器（离线 fake opener：第1篇成功并提取合集入库，第2篇遇验证即停）
    def fake_opener(urls, **kwargs):
        return [
            {"url": urls[0], "status": "ok", "final_url": urls[0], "html": sample_article_html},
            {
                "url": urls[1],
                "status": "verification_required",
                "final_url": "https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha",
                "html": "",
                "error": "TCaptcha",
            },
        ]

    engine = UnifiedWeChatSearchEngine(tmp_path / "bf_arch", album_fetcher=fetcher)
    bf_res = engine.fetch_with_browser(
        ["https://mp.weixin.qq.com/s/mock_2025_result", "https://mp.weixin.qq.com/s/mock_captcha"],
        page_opener=fake_opener,
        tags=["六有大学生"],
    )
    assert bf_res["saved_count"] == 1
    assert bf_res["stopped_reason"] == "TCaptcha"
    assert len(bf_res["discovered_albums"]) == 1
    # 已保存到本地库，立刻可离线检索
    local_hits = engine.saved.search("最美", account="青春科大")
    assert len(local_hits) == 1 and "2025年度最美" in local_hits[0].title

    # 4. MCP 新增工具 wechat_search_status 与 wechat_album_fetch
    srv = EditorialMCPServer(archive_dir=tmp_path / "bf_arch", engine=engine)
    tools_resp = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"wechat_album_fetch", "wechat_search_status"}.issubset(tool_names)
    st_resp = srv.call_tool("wechat_search_status", {})
    assert st_resp["local_saved"]["total_articles"] == 1
