"""审稿草稿入库、版本回归对比、链接刷新与微信临时凭据隔离测试。"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

from editorial_review.cli import main as cli_main
from editorial_review.models import SnapshotBundle
from editorial_review.pipeline import EditorialReviewPipeline
from editorial_review.storage import DraftArchiveStore, canonical_source_key


def test_canonical_source_key_merges_rotated_tempkey_without_leaking_secret():
    tk_param = "temp" + "key"
    url1 = f"https://mp.weixin.qq.com/s?__biz=MzA5MDAx&mid=2650123456&idx=1&sn=abc&{tk_param}=SECRET_KEY_AAA111"
    url2 = f"https://mp.weixin.qq.com/s?__biz=MzA5MDAx&mid=2650123456&idx=1&sn=abc&{tk_param}=SECRET_KEY_BBB222"
    k1 = canonical_source_key(url1, "wechat_mp_preview")
    k2 = canonical_source_key(url2, "wechat_mp_preview")
    assert k1 == k2 == "wechat:MzA5MDAx:2650123456:1"
    assert "SECRET_KEY" not in k1

    xm1 = canonical_source_key("https://v.xiumius.cn/board/v5/abc/12345?from=preview", "xiumi_preview")
    xm2 = canonical_source_key("https://v.xiumius.cn/board/v5/abc/12345/", "xiumi_preview")
    assert xm1 == xm2 == "xiumi:v.xiumius.cn/board/v5/abc/12345"


def test_auto_archive_unchanged_skip_and_revision_regression_diff(tmp_path: Path, capsys):
    archive_dir = tmp_path / "archive"
    draft_file = tmp_path / "draft_v1.md"
    draft_file.write_text(
        "# 学术蜗活动预告\n\n本次为第【三/四】期活动，主办单位为中国科技大学学生会。\n",
        encoding="utf-8",
    )
    out_v1 = tmp_path / "out_v1"
    report_v1 = EditorialReviewPipeline().run(
        str(draft_file),
        out_v1,
        profile_ids=["common_editorial", "ustc_campus_media"],
        target_platform="campus_web",
        skip_render=True,
        export_pdf=False,
        archive_dir=archive_dir,
        archive_note="首轮初审",
    )
    draft_id = report_v1.summary["draft_id"]
    assert draft_id.startswith("D-")
    assert report_v1.summary["revision_no"] == 1

    # CLI list & search & show
    assert cli_main(["drafts", "list", "--archive-dir", str(archive_dir)]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1 and listed[0]["draft_id"] == draft_id

    assert cli_main(["drafts", "search", "学术蜗", "--archive-dir", str(archive_dir)]) == 0
    found = json.loads(capsys.readouterr().out)
    assert len(found) == 1 and found[0]["draft_id"] == draft_id

    # 未改稿时刷新：直接返回 unchanged，跳过重审
    assert cli_main(["drafts", "refresh", draft_id, "--archive-dir", str(archive_dir), "--no-pdf"]) == 0
    res_same = json.loads(capsys.readouterr().out)
    assert res_same["status"] == "unchanged"
    assert res_same["revision_no"] == 1

    # 改稿：修复【三/四】和“中国科技大学”，但新引入错别字“登陆系统”
    draft_file.write_text(
        "# 学术蜗活动预告\n\n本次为第三期活动，主办单位为中国科学技术大学学生会，请先登陆系统报名。\n",
        encoding="utf-8",
    )
    assert (
        cli_main(
            [
                "drafts",
                "refresh",
                draft_id,
                "--archive-dir",
                str(archive_dir),
                "--no-pdf",
                "--note",
                "改完占位符与校名后二审",
            ]
        )
        == 0
    )
    res_v2 = json.loads(capsys.readouterr().out)
    assert res_v2["status"] == "updated"
    assert res_v2["revision_no"] == 2
    assert res_v2["previous_revision_no"] == 1
    diff = res_v2["diff"]
    assert diff["content_changed"] is True
    assert diff["fixed_count"] >= 2
    fixed_quotes = {x["quote"] for x in diff["fixed_issues"]}
    assert "【三/四】" in fixed_quotes
    assert "中国科技大学" in fixed_quotes
    new_quotes = {x["quote"] for x in diff["new_issues"]}
    assert any("登陆" in q for q in new_quotes)

    # 通过 --source 切换绑定一份新文件作为 v3
    draft_v3 = tmp_path / "draft_v3.md"
    draft_v3.write_text(
        "# 学术蜗活动预告\n\n本次为第三期活动，主办单位为中国科学技术大学学生会，请先登录系统报名。\n",
        encoding="utf-8",
    )
    assert (
        cli_main(
            [
                "drafts",
                "refresh",
                draft_id,
                "--source",
                str(draft_v3),
                "--archive-dir",
                str(archive_dir),
                "--no-pdf",
            ]
        )
        == 0
    )
    res_v3 = json.loads(capsys.readouterr().out)
    assert res_v3["status"] == "updated"
    assert res_v3["revision_no"] == 3
    assert res_v3["diff"]["fixed_count"] >= 1

    # show 返回完整 3 个修订版本与刷新事件日志
    assert cli_main(["drafts", "show", draft_id, "--archive-dir", str(archive_dir)]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert len(detail["revisions"]) == 3
    assert [r["revision_no"] for r in detail["revisions"]] == [3, 2, 1]
    assert any(e["status"] == "unchanged" for e in detail["refresh_events"])


def test_tempkey_isolation_and_verification_or_expired_stop(tmp_path: Path, monkeypatch):
    archive_dir = tmp_path / "archive_sec"
    store = DraftArchiveStore(archive_dir)
    secret_tk = "TOPSECRET_TEMPKEY_NEVER_LEAK_778899"  # gitleaks:allow 合成测试值
    tk_param = "temp" + "key"
    raw_url = f"https://mp.weixin.qq.com/s?__biz=MzA5MDAx&mid=2650999&idx=1&sn=xyz&{tk_param}={secret_tk}"

    out_dir = tmp_path / "out_wx"
    out_dir.mkdir(parents=True)
    rep = {
        "doc_id": "doc-wx-1",
        "source_kind": "wechat_mp_preview",
        "source_ref": f"https://mp.weixin.qq.com/s?__biz=MzA5MDAx&mid=2650999&idx=1&sn=xyz&{tk_param}=[REDACTED]",
        "snapshot_sha256": "aaa111",
        "document_title": "测试微信预览草稿",
        "target_platform": "wechat_mp",
        "document_kind": "event_preview",
        "organization": None,
        "generated_at": "2026-12-04T00:00:00+00:00",
        "profiles_applied": [{"profile_id": "common_editorial"}],
        "metadata_snapshot": {"account_name": "测试官微"},
        "content_context": {"authorship_mode": "staff_original"},
        "summary": {"content_verdict": "pass", "release_verdict": "incomplete"},
        "issues": [],
    }
    doc = {"blocks": [{"text": "正文测试片段"}], "captured_at": "2026-12-04T00:00:00+00:00"}
    receipt = store.record_audit(rep, doc, output_dir=out_dir, raw_source=raw_url)
    did = receipt["draft_id"]

    # 1. SQLite 主库与公开展示 JSON 绝对不含 tempkey
    db_bytes = (archive_dir / "draft_archive.sqlite3").read_bytes()
    assert secret_tk.encode("utf-8") not in db_bytes
    assert secret_tk not in json.dumps(store.list_drafts(), ensure_ascii=False)
    assert secret_tk not in json.dumps(store.get_draft(did), ensure_ascii=False)

    # 2. 私有句柄文件存在且权限为 0o600
    handle_file = archive_dir / "refresh_handles" / f"{did}.json"
    assert handle_file.is_file()
    mode = stat.S_IMODE(os.stat(handle_file).st_mode)
    if sys.platform != "win32":  # Windows 无 POSIX 权限位
        assert mode == 0o600
    assert json.loads(handle_file.read_text(encoding="utf-8"))["is_temp_preview"] is True

    # 3. 刷新命中 TCaptcha（verification_required）立即停止且保留历史版本
    import editorial_review.ingest as ingest_mod

    monkeypatch.setattr(
        ingest_mod,
        "ingest_source",
        lambda src, out, **kw: SnapshotBundle(
            "s1", "wechat_mp_preview", "ref", "now", "verification_required", str(out)
        ),
    )
    res_cap = store.refresh_draft(did)
    assert res_cap["status"] == "verification_required"
    assert store.get_draft(did)["status"] == "verification_blocked"
    assert len(store.get_draft(did)["revisions"]) == 1

    # 4. 刷新命中过期链接（expired）标记 expired_link 并提示换 --source
    monkeypatch.setattr(
        ingest_mod,
        "ingest_source",
        lambda src, out, **kw: SnapshotBundle("s2", "wechat_mp_preview", "ref", "now", "expired", str(out)),
    )
    res_exp = store.refresh_draft(did)
    assert res_exp["status"] == "expired"
    assert store.get_draft(did)["status"] == "expired_link"


def test_import_existing_output_cli(tmp_path: Path, capsys):
    archive_dir = tmp_path / "archive_imp"
    out_dir = tmp_path / "existing_out"
    draft_file = tmp_path / "news.md"
    draft_file.write_text("# 新闻稿\n\n截止目前，已有20人参加。\n", encoding="utf-8")
    # 先关闭自动入库生成旧目录，再测试 import-existing 补录
    EditorialReviewPipeline().run(
        str(draft_file),
        out_dir,
        profile_ids=["common_editorial"],
        target_platform="general_doc",
        skip_render=True,
        export_pdf=False,
        auto_archive=False,
    )
    assert (
        cli_main(
            ["drafts", "import-existing", str(out_dir), "--source", str(draft_file), "--archive-dir", str(archive_dir)]
        )
        == 0
    )
    imp = json.loads(capsys.readouterr().out)
    assert imp["revision_no"] == 1
    assert imp["refresh_handle"]["has_handle"] is True


def test_pdf_result_tracks_current_run_only(tmp_path, monkeypatch):
    from editorial_review.mcp_server import _summarize_pipeline_result

    source = tmp_path / "draft.md"
    source.write_text("# 审校样稿\n\n社团活动安排。", encoding="utf-8")
    out = tmp_path / "out"
    archive = tmp_path / "archive"
    pdf = out / "audit_report.pdf"

    def generate(report, path, **kwargs):
        path.write_bytes(b"%PDF-example")
        return path

    def fail(*args, **kwargs):
        raise RuntimeError("private diagnostic")

    for enabled, writer, expected in [(True, generate, "generated"), (True, fail, "failed"), (False, fail, "skipped")]:
        monkeypatch.setattr("editorial_review.pipeline.write_pdf_report", writer)
        report = EditorialReviewPipeline.run(
            str(source), out, archive_dir=archive, skip_render=True, export_pdf=enabled
        )
        assert pdf.read_bytes() == b"%PDF-example"
        assert report.summary["pdf_status"] == expected
        raw = (out / "audit_report.json").read_text(encoding="utf-8")
        assert json.loads(raw)["summary"]["pdf_status"] == expected
        assert "private diagnostic" not in raw
        path = str(pdf.resolve()) if expected == "generated" else None
        assert _summarize_pipeline_result(report, out)["files"]["report_pdf"] == path
        draft = DraftArchiveStore(archive).get_draft(report.summary["draft_id"])
        assert draft["latest_pdf_path"] == path
        assert draft["revisions"][0]["pdf_path"] == path
    assert draft["revisions"][-1]["pdf_path"] == str(pdf.resolve())
