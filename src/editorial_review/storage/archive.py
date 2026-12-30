"""审稿草稿推文入库、版本回归对比与链接刷新存储层。

设计原则：
1. SQLite 主库（draft_archive.sqlite3）仅存脱敏后的 source_ref、正文摘要与历次修订记录，绝不落盘微信 tempkey 等短期凭据；
2. 需要“刷新同一链接”的原始句柄单独存放在 0o600 私有目录（.local/draft_archive/refresh_handles/），不进入报告、日志或跨机同步；
3. 微信临时预览链接支持：① 有效期内直接按句柄刷新；② 后台重保存换新 tempkey 后通过 --source 绑定到同一 draft_id 生成 v2/v3 修订并自动计算「已修复 / 仍存在 / 新引入」回归差异；
4. 刷新遇微信 TCaptcha（verification_required）或链接过期（expired）时立即停止，不重试、不绕过，并完整保留历史版本。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ..ingest.base import safe_url, write_private
from ..models import AuditReport, NormalizedDocument
from ..paths import resolve_state_dir
from ..report.json_exporter import clean_text
from ..report.triage import build_triage_summary

DEFAULT_ARCHIVE_DIR = resolve_state_dir()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS drafts (
    draft_id TEXT PRIMARY KEY,
    canonical_key TEXT UNIQUE NOT NULL,
    source_kind TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    title TEXT NOT NULL,
    account_name TEXT NOT NULL DEFAULT '',
    organization TEXT,
    target_platform TEXT NOT NULL DEFAULT 'wechat_mp',
    document_kind TEXT NOT NULL DEFAULT 'general',
    authorship_mode TEXT NOT NULL DEFAULT '',
    profiles_json TEXT NOT NULL DEFAULT '[]',
    reference_doc TEXT,
    matrix_preset TEXT NOT NULL DEFAULT 'core',
    latest_revision_no INTEGER NOT NULL DEFAULT 0,
    latest_snapshot_sha256 TEXT NOT NULL DEFAULT '',
    latest_content_verdict TEXT NOT NULL DEFAULT '',
    latest_release_verdict TEXT NOT NULL DEFAULT '',
    p0_count INTEGER NOT NULL DEFAULT 0,
    p1_count INTEGER NOT NULL DEFAULT 0,
    p2_count INTEGER NOT NULL DEFAULT 0,
    p3_count INTEGER NOT NULL DEFAULT 0,
    info_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    latest_output_dir TEXT,
    latest_pdf_path TEXT,
    latest_html_path TEXT,
    full_text_excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_refreshed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id TEXT NOT NULL REFERENCES drafts(draft_id),
    revision_no INTEGER NOT NULL,
    captured_at TEXT NOT NULL,
    audited_at TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    snapshot_dir TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    pdf_path TEXT,
    html_path TEXT,
    content_verdict TEXT NOT NULL,
    release_verdict TEXT NOT NULL,
    p0_count INTEGER NOT NULL DEFAULT 0,
    p1_count INTEGER NOT NULL DEFAULT 0,
    p2_count INTEGER NOT NULL DEFAULT 0,
    p3_count INTEGER NOT NULL DEFAULT 0,
    info_count INTEGER NOT NULL DEFAULT 0,
    issues_json TEXT NOT NULL,
    diff_json TEXT NOT NULL,
    refresh_status TEXT NOT NULL DEFAULT 'ok',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE(draft_id, revision_no)
);

CREATE TABLE IF NOT EXISTS refresh_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id TEXT NOT NULL REFERENCES drafts(draft_id),
    attempted_at TEXT NOT NULL,
    status TEXT NOT NULL,
    snapshot_sha256 TEXT,
    revision_no INTEGER,
    message TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_revisions_draft ON revisions(draft_id, revision_no);
CREATE INDEX IF NOT EXISTS idx_refresh_draft ON refresh_events(draft_id, attempted_at);
CREATE INDEX IF NOT EXISTS idx_drafts_updated ON drafts(updated_at);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_web_url(source: str | None) -> bool:
    return bool(source and source.strip().lower().startswith(("http://", "https://")))


def canonical_source_key(source: str | None, source_kind: str = "", doc_id: str = "") -> str:
    """将不同形态的稿源归一化为不含敏感参数的稳定草稿主键，用于跨修订自动归并同一草稿。"""
    raw = (source or "").strip()
    if _is_web_url(raw):
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        qs = parse_qs(parts.query)
        if host == "mp.weixin.qq.com":
            biz = (qs.get("__biz") or [""])[0]
            mid = (qs.get("mid") or qs.get("appmsgid") or [""])[0]
            idx = (qs.get("idx") or qs.get("itemidx") or ["1"])[0]
            if biz and mid:
                return f"wechat:{biz}:{mid}:{idx}"
            if parts.path.startswith("/s/") and len(parts.path) > 3:
                return f"wechat:short:{parts.path.removeprefix('/s/').strip('/')}"
            # 缺 mid 时退化为脱敏 URL 哈希，避免把 tempkey 拼进主键
            cleaned = safe_url(raw)
            return f"wechat:url:{hashlib.sha256(cleaned.encode('utf-8')).hexdigest()[:16]}"
        if host.endswith(("xiumius.cn", "xiumi.us")):
            return f"xiumi:{host}{parts.path.rstrip('/')}"
        cleaned = safe_url(raw)
        return f"web:{hashlib.sha256(cleaned.encode('utf-8')).hexdigest()[:16]}"

    if raw and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        return f"uri:{raw}"

    if raw and not raw.startswith("snapshot:"):
        try:
            resolved = Path(raw).expanduser().resolve()
            if resolved.exists() or raw.startswith(("/", "~", "./", "../")):
                return f"file:{resolved.as_posix()}"
        except OSError:
            pass

    fallback = doc_id or raw or source_kind or "unknown"
    return f"doc:{hashlib.sha256(fallback.encode('utf-8')).hexdigest()[:16]}"


def _compact_issues(report_dict: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    triage = build_triage_summary(report_dict)
    compact = [
        {
            "fingerprint": item.get("fingerprint", ""),
            "issue_id": item.get("issue_id", ""),
            "priority": item["triage"]["priority"],
            "domain": item["triage"]["domain"],
            "domain_label": item["triage"]["domain_label"],
            "category_label": item["triage"]["category_label"],
            "title": item.get("title", ""),
            "quote": str((item.get("location") or {}).get("quote") or "")[:80],
        }
        for item in triage["enriched_issues"]
    ]
    return compact, triage["priority_counts"]


def _compute_revision_diff(
    prev_rev: dict[str, Any] | None,
    curr_sha: str,
    curr_issues: list[dict[str, Any]],
) -> dict[str, Any]:
    if prev_rev is None:
        return {
            "is_first_revision": True,
            "content_changed": True,
            "previous_revision_no": None,
            "fixed_count": 0,
            "new_count": len(curr_issues),
            "persisting_count": 0,
            "fixed_issues": [],
            "new_issues": [
                {"issue_id": i["issue_id"], "priority": i["priority"], "title": i["title"], "quote": i["quote"]}
                for i in curr_issues[:20]
            ],
        }

    prev_issues = json.loads(prev_rev.get("issues_json") or "[]")
    prev_by_fp = {i["fingerprint"]: i for i in prev_issues if i.get("fingerprint")}
    curr_by_fp = {i["fingerprint"]: i for i in curr_issues if i.get("fingerprint")}

    fixed_fps = [fp for fp in prev_by_fp if fp not in curr_by_fp]
    new_fps = [fp for fp in curr_by_fp if fp not in prev_by_fp]
    persisting_fps = [fp for fp in curr_by_fp if fp in prev_by_fp]

    return {
        "is_first_revision": False,
        "content_changed": prev_rev.get("snapshot_sha256") != curr_sha,
        "previous_revision_no": prev_rev.get("revision_no"),
        "fixed_count": len(fixed_fps),
        "new_count": len(new_fps),
        "persisting_count": len(persisting_fps),
        "fixed_issues": [
            {
                "issue_id": prev_by_fp[fp]["issue_id"],
                "priority": prev_by_fp[fp]["priority"],
                "title": prev_by_fp[fp]["title"],
                "quote": prev_by_fp[fp]["quote"],
            }
            for fp in fixed_fps[:30]
        ],
        "new_issues": [
            {
                "issue_id": curr_by_fp[fp]["issue_id"],
                "priority": curr_by_fp[fp]["priority"],
                "title": curr_by_fp[fp]["title"],
                "quote": curr_by_fp[fp]["quote"],
            }
            for fp in new_fps[:30]
        ],
    }


class DraftArchiveStore:
    """本地审稿草稿推文库（SQLite 索引 + 0o600 私有刷新句柄 + 多版本快照）。"""

    def __init__(self, archive_dir: str | Path | None = None) -> None:
        self.archive_dir = resolve_state_dir(archive_dir)
        self.archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.archive_dir / "draft_archive.sqlite3"
        self.handles_dir = self.archive_dir / "refresh_handles"
        self.handles_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.handles_dir, 0o700)
        except OSError:
            pass
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    def _handle_path(self, draft_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", draft_id)
        return self.handles_dir / f"{safe_id}.json"

    def _save_refresh_handle(self, draft_id: str, raw_source: str, source_kind: str) -> None:
        raw = raw_source.strip()
        if not raw:
            return
        is_temp = source_kind == "wechat_mp_preview" or bool(
            re.search(r"(?:[?&]tempkey=|[?&]is_temp_url=1)", raw, re.I)
        )
        now = datetime.now(timezone.utc)
        payload = {
            "draft_id": draft_id,
            "source_url_or_path": raw,
            "source_kind": source_kind,
            "is_temp_preview": is_temp,
            "updated_at": now.isoformat(),
            "expires_hint_iso": (now + timedelta(hours=12)).isoformat() if is_temp else None,
        }
        write_private(
            self._handle_path(draft_id),
            (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )

    def _read_refresh_handle(self, draft_id: str) -> dict[str, Any] | None:
        hp = self._handle_path(draft_id)
        if not hp.is_file():
            return None
        try:
            return json.loads(hp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _public_handle_info(self, draft_id: str) -> dict[str, Any]:
        """返回脱敏后的句柄状态（绝不返回含 tempkey 的原始 URL）。"""
        h = self._read_refresh_handle(draft_id)
        if not h:
            return {"has_handle": False, "is_temp_preview": False, "expires_hint_iso": None, "updated_at": None}
        return {
            "has_handle": True,
            "is_temp_preview": bool(h.get("is_temp_preview")),
            "expires_hint_iso": h.get("expires_hint_iso"),
            "updated_at": h.get("updated_at"),
        }

    def record_audit(
        self,
        report: AuditReport | dict[str, Any],
        doc: NormalizedDocument | dict[str, Any] | None,
        *,
        output_dir: str | Path,
        snapshot_dir: str | Path | None = None,
        raw_source: str | None = None,
        draft_id: str | None = None,
        profiles_requested: list[str] | None = None,
        reference_doc: str | None = None,
        matrix_preset: str = "core",
        note: str = "",
    ) -> dict[str, Any]:
        """将单次审校结果及修订版本写入本地草稿库，并计算与上一版的回归差异。"""
        rep_d = report.to_dict() if hasattr(report, "to_dict") else dict(report)
        doc_d = doc.to_dict() if (doc is not None and hasattr(doc, "to_dict")) else (dict(doc) if doc else {})

        source_kind = str(rep_d.get("source_kind") or doc_d.get("source_kind") or "unknown")
        raw_ref = str(rep_d.get("source_ref") or doc_d.get("source_ref") or "")
        safe_ref = clean_text(safe_url(raw_ref) if _is_web_url(raw_ref) else raw_ref)
        ckey = canonical_source_key(raw_source or raw_ref, source_kind, str(rep_d.get("doc_id") or ""))

        title = clean_text(
            str(rep_d.get("document_title") or (doc_d.get("metadata") or {}).get("title") or "未命名文稿")
        )
        account_name = clean_text(
            str(
                (rep_d.get("metadata_snapshot") or {}).get("account_name")
                or (doc_d.get("metadata") or {}).get("account_name")
                or ""
            )
        )
        organization = rep_d.get("organization")
        target_platform = str(rep_d.get("target_platform") or "wechat_mp")
        document_kind = str(rep_d.get("document_kind") or "general")
        authorship_mode = str((rep_d.get("content_context") or {}).get("authorship_mode") or "")
        snap_sha = str(rep_d.get("snapshot_sha256") or doc_d.get("snapshot_sha256") or "")
        captured_at = str(doc_d.get("captured_at") or rep_d.get("generated_at") or _now_iso())
        audited_at = str(rep_d.get("generated_at") or _now_iso())

        out_resolved = str(Path(output_dir).resolve())
        snap_resolved = (
            str(Path(snapshot_dir).resolve()) if snapshot_dir else str((Path(output_dir) / "snapshot").resolve())
        )
        pdf_candidate = Path(output_dir) / "audit_report.pdf"
        html_candidate = Path(output_dir) / "audit_report.html"
        # 兼容没有pdf_status的旧报告。新报告以本轮导出结果为准。
        pdf_status = (rep_d.get("summary") or {}).get("pdf_status", "generated")
        pdf_path = str(pdf_candidate.resolve()) if pdf_status == "generated" and pdf_candidate.is_file() else None
        html_path = str(html_candidate.resolve()) if html_candidate.is_file() else None

        # 供全文检索使用的脱敏正文摘要
        blocks = doc_d.get("blocks") or []
        excerpt = clean_text("\n".join(str(b.get("text") or "") for b in blocks if b.get("text")))[:8000]

        compact_issues, pcounts = _compact_issues(rep_d)
        summary = rep_d.get("summary") or {}
        content_verdict = str(summary.get("content_verdict") or "pass")
        release_verdict = str(summary.get("release_verdict") or "incomplete")

        profiles_list = (
            list(profiles_requested)
            if profiles_requested
            else [p.get("profile_id") for p in (rep_d.get("profiles_applied") or []) if p.get("profile_id")]
        )
        now = _now_iso()

        with self._connect() as conn:
            existing = None
            if draft_id:
                existing = conn.execute("SELECT * FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
            if existing is None:
                existing = conn.execute("SELECT * FROM drafts WHERE canonical_key = ?", (ckey,)).fetchone()

            is_new = existing is None
            if existing is None:
                date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
                short_hash = hashlib.sha256(f"{ckey}:{snap_sha}".encode("utf-8")).hexdigest()[:8]
                resolved_id = draft_id or f"D-{date_tag}-{short_hash}"
                # 防止同一天极低概率哈希撞车
                while conn.execute("SELECT 1 FROM drafts WHERE draft_id = ?", (resolved_id,)).fetchone():
                    short_hash = hashlib.sha256(f"{resolved_id}:{now}".encode("utf-8")).hexdigest()[:8]
                    resolved_id = f"D-{date_tag}-{short_hash}"
                prev_rev = None
                rev_no = 1
                conn.execute(
                    """
                    INSERT INTO drafts (
                        draft_id, canonical_key, source_kind, source_ref, title, account_name,
                        organization, target_platform, document_kind, authorship_mode,
                        profiles_json, reference_doc, matrix_preset,
                        latest_revision_no, latest_snapshot_sha256,
                        latest_content_verdict, latest_release_verdict,
                        p0_count, p1_count, p2_count, p3_count, info_count,
                        status, latest_output_dir, latest_pdf_path, latest_html_path,
                        full_text_excerpt, created_at, updated_at, last_refreshed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        resolved_id,
                        ckey,
                        source_kind,
                        safe_ref,
                        title,
                        account_name,
                        organization,
                        target_platform,
                        document_kind,
                        authorship_mode,
                        json.dumps(profiles_list, ensure_ascii=False),
                        str(Path(reference_doc).resolve()) if reference_doc else None,
                        matrix_preset,
                        rev_no,
                        snap_sha,
                        content_verdict,
                        release_verdict,
                        pcounts["P0"],
                        pcounts["P1"],
                        pcounts["P2"],
                        pcounts["P3"],
                        pcounts["Info"],
                        "active",
                        out_resolved,
                        pdf_path,
                        html_path,
                        excerpt,
                        now,
                        now,
                        now,
                    ),
                )
            else:
                resolved_id = str(existing["draft_id"])
                prev_row = conn.execute(
                    "SELECT * FROM revisions WHERE draft_id = ? ORDER BY revision_no DESC LIMIT 1",
                    (resolved_id,),
                ).fetchone()
                prev_rev = dict(prev_row) if prev_row else None
                rev_no = int(existing["latest_revision_no"] or 0) + 1
                conn.execute(
                    """
                    UPDATE drafts SET
                        source_kind = ?, source_ref = ?, title = ?, account_name = ?,
                        organization = ?, target_platform = ?, document_kind = ?, authorship_mode = ?,
                        profiles_json = ?, reference_doc = COALESCE(?, reference_doc), matrix_preset = ?,
                        latest_revision_no = ?, latest_snapshot_sha256 = ?,
                        latest_content_verdict = ?, latest_release_verdict = ?,
                        p0_count = ?, p1_count = ?, p2_count = ?, p3_count = ?, info_count = ?,
                        status = 'active', latest_output_dir = ?, latest_pdf_path = ?, latest_html_path = ?,
                        full_text_excerpt = CASE WHEN ? != '' THEN ? ELSE full_text_excerpt END,
                        updated_at = ?, last_refreshed_at = ?
                    WHERE draft_id = ?
                    """,
                    (
                        source_kind,
                        safe_ref,
                        title,
                        account_name,
                        organization,
                        target_platform,
                        document_kind,
                        authorship_mode,
                        json.dumps(profiles_list, ensure_ascii=False),
                        str(Path(reference_doc).resolve()) if reference_doc else None,
                        matrix_preset,
                        rev_no,
                        snap_sha,
                        content_verdict,
                        release_verdict,
                        pcounts["P0"],
                        pcounts["P1"],
                        pcounts["P2"],
                        pcounts["P3"],
                        pcounts["Info"],
                        out_resolved,
                        pdf_path,
                        html_path,
                        excerpt,
                        excerpt,
                        now,
                        now,
                        resolved_id,
                    ),
                )

            diff = _compute_revision_diff(prev_rev, snap_sha, compact_issues)
            conn.execute(
                """
                INSERT INTO revisions (
                    draft_id, revision_no, captured_at, audited_at,
                    snapshot_sha256, snapshot_dir, output_dir, pdf_path, html_path,
                    content_verdict, release_verdict,
                    p0_count, p1_count, p2_count, p3_count, info_count,
                    issues_json, diff_json, refresh_status, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', ?)
                """,
                (
                    resolved_id,
                    rev_no,
                    captured_at,
                    audited_at,
                    snap_sha,
                    snap_resolved,
                    out_resolved,
                    pdf_path,
                    html_path,
                    content_verdict,
                    release_verdict,
                    pcounts["P0"],
                    pcounts["P1"],
                    pcounts["P2"],
                    pcounts["P3"],
                    pcounts["Info"],
                    json.dumps(compact_issues, ensure_ascii=False),
                    json.dumps(diff, ensure_ascii=False),
                    clean_text(note),
                ),
            )
            conn.execute(
                "INSERT INTO refresh_events (draft_id, attempted_at, status, snapshot_sha256, revision_no, message) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    resolved_id,
                    now,
                    "created" if is_new else "updated",
                    snap_sha,
                    rev_no,
                    clean_text(note) or ("首次入库" if is_new else f"新增修订 v{rev_no}"),
                ),
            )

        # 仅当明确拿到可刷新原始链接或本地文件路径时保存 0o600 私有刷新句柄
        if raw_source and (_is_web_url(raw_source) or Path(raw_source).expanduser().exists()):
            self._save_refresh_handle(resolved_id, raw_source, source_kind)
        elif _is_web_url(safe_ref) and "REDACTED" not in safe_ref and source_kind != "wechat_mp_preview":
            self._save_refresh_handle(resolved_id, safe_ref, source_kind)
        elif (
            safe_ref and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", safe_ref) and Path(safe_ref).expanduser().exists()
        ):
            self._save_refresh_handle(resolved_id, safe_ref, source_kind)

        return {
            "draft_id": resolved_id,
            "revision_no": rev_no,
            "is_new_draft": is_new,
            "canonical_key": ckey,
            "diff": diff,
            "refresh_handle": self._public_handle_info(resolved_id),
        }

    def list_drafts(
        self,
        *,
        status: str | None = None,
        account: str | None = None,
        query: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if account:
            clauses.append("(account_name LIKE ? OR organization LIKE ?)")
            params.extend([f"%{account}%", f"%{account}%"])
        if query:
            clauses.append("(title LIKE ? OR account_name LIKE ? OR full_text_excerpt LIKE ? OR draft_id LIKE ?)")
            params.extend([f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%"])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT draft_id, source_kind, source_ref, title, account_name, organization,
                   target_platform, document_kind, authorship_mode,
                   latest_revision_no, latest_snapshot_sha256,
                   latest_content_verdict, latest_release_verdict,
                   p0_count, p1_count, p2_count, p3_count, info_count,
                   status, latest_output_dir, latest_pdf_path, latest_html_path,
                   created_at, updated_at, last_refreshed_at
            FROM drafts {where}
            ORDER BY updated_at DESC
            LIMIT ?
        """
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["refresh_handle"] = self._public_handle_info(item["draft_id"])
            out.append(item)
        return out

    def search_drafts(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return self.list_drafts(query=query, limit=limit)

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
            if row is None:
                return None
            revs = conn.execute(
                """
                SELECT revision_no, captured_at, audited_at, snapshot_sha256, snapshot_dir,
                       output_dir, pdf_path, html_path, content_verdict, release_verdict,
                       p0_count, p1_count, p2_count, p3_count, info_count,
                       diff_json, refresh_status, note
                FROM revisions WHERE draft_id = ? ORDER BY revision_no DESC
                """,
                (draft_id,),
            ).fetchall()
            events = conn.execute(
                """
                SELECT attempted_at, status, snapshot_sha256, revision_no, message
                FROM refresh_events WHERE draft_id = ? ORDER BY id DESC LIMIT 20
                """,
                (draft_id,),
            ).fetchall()
        data = dict(row)
        data.pop("full_text_excerpt", None)
        data["profiles"] = json.loads(data.pop("profiles_json", "[]") or "[]")
        data["refresh_handle"] = self._public_handle_info(draft_id)
        data["revisions"] = [{**dict(r), "diff": json.loads(r["diff_json"] or "{}")} for r in revs]
        for r in data["revisions"]:
            r.pop("diff_json", None)
        data["refresh_events"] = [dict(e) for e in events]
        return data

    def set_status(self, draft_id: str, status: str) -> dict[str, Any]:
        allowed = ("active", "published", "archived", "expired_link", "verification_blocked")
        if status not in allowed:
            raise ValueError(f"无效草稿状态 {status}（可选：{', '.join(allowed)}）")
        now = _now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE drafts SET status = ?, updated_at = ? WHERE draft_id = ?",
                (status, now, draft_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"未找到草稿 {draft_id}")
        return {"draft_id": draft_id, "status": status, "updated_at": now}

    def import_existing_output(
        self,
        output_dir: str | Path,
        *,
        raw_source: str | None = None,
        draft_id: str | None = None,
        note: str = "从已有审校目录入库",
    ) -> dict[str, Any]:
        """将此前已跑完的审校目录（含 audit_report.json 与 normalized_doc.json）补录入草稿库。"""
        out = Path(output_dir).resolve()
        rep_path = out / "audit_report.json"
        if not rep_path.is_file():
            raise ValueError(f"目录缺少 audit_report.json：{out}")
        rep = json.loads(rep_path.read_text(encoding="utf-8"))
        doc_path = out / "normalized_doc.json"
        doc = json.loads(doc_path.read_text(encoding="utf-8")) if doc_path.is_file() else {}
        snap_dir = doc.get("snapshot_dir") or (str(out / "snapshot") if (out / "snapshot").is_dir() else None)
        return self.record_audit(
            rep,
            doc,
            output_dir=out,
            snapshot_dir=snap_dir,
            raw_source=raw_source,
            draft_id=draft_id,
            note=note,
        )

    def refresh_draft(
        self,
        draft_id: str,
        *,
        new_source: str | None = None,
        force: bool = False,
        out_dir: str | Path | None = None,
        matrix_preset: str | None = None,
        download_assets: bool = True,
        llm_provider: str | None = None,
        llm_model: str | None = None,
        llm_base_url: str | None = None,
        llm_api_key_env: str | None = None,
        enable_search_tools: bool = False,
        annotate_evidence: bool = True,
        export_pdf: bool = True,
        save_kb_candidates: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        """刷新已入库草稿链接或绑定新链接，检测变化并在变动时自动重审并生成回归对比。"""
        draft = self.get_draft(draft_id)
        if draft is None:
            raise ValueError(f"草稿库中未找到 {draft_id}")

        handle = self._read_refresh_handle(draft_id)
        refresh_source = (new_source or "").strip()
        if not refresh_source and handle:
            refresh_source = str(handle.get("source_url_or_path") or "").strip()
        if not refresh_source:
            ref = str(draft.get("source_ref") or "").strip()
            if _is_web_url(ref) and "REDACTED" not in ref and draft.get("source_kind") != "wechat_mp_preview":
                refresh_source = ref
            elif ref and Path(ref).expanduser().exists():
                refresh_source = ref

        if not refresh_source:
            raise ValueError(
                f"草稿 {draft_id} 缺少可直接刷新的有效源（微信临时链接未存句柄或已脱敏）；"
                f"请传入 --source <最新预览链接/秀米链接/本地文件> 刷新并续接版本"
            )

        next_rev = int(draft["latest_revision_no"] or 0) + 1
        target_out = (
            Path(out_dir).resolve()
            if out_dir is not None
            else (self.archive_dir / "revisions" / draft_id / f"rev_{next_rev:03d}").resolve()
        )
        snap_stage = target_out / "snapshot"

        from ..ingest import ingest_source
        from ..pipeline import EditorialReviewPipeline

        snap = ingest_source(refresh_source, snap_stage, download_assets=download_assets)
        now = _now_iso()

        if snap.status != "ok":
            status_map = {
                "verification_required": (
                    "verification_blocked",
                    "命中微信人机验证（TCaptcha），已遵守合规红线立即停止；请在浏览器确认或改传秀米/本地文件",
                ),
                "expired": (
                    "expired_link",
                    "原预览链接已过期或失效（微信临时链接约12小时失效或重保存作废），请通过 --source 传入最新预览链接",
                ),
                "permission_required": ("active", "目标链接缺少访问权限，请先开放只读访问后重试"),
            }
            new_draft_status, msg = status_map.get(
                snap.status,
                ("active", f"刷新抓取失败（status={snap.status}, error={snap.error_message or '未知'}）"),
            )
            with self._connect() as conn:
                conn.execute(
                    "UPDATE drafts SET status = ?, last_refreshed_at = ?, updated_at = ? WHERE draft_id = ?",
                    (new_draft_status, now, now, draft_id),
                )
                conn.execute(
                    "INSERT INTO refresh_events (draft_id, attempted_at, status, snapshot_sha256, revision_no, message) VALUES (?, ?, ?, ?, ?, ?)",
                    (draft_id, now, snap.status, snap.sanitized_sha256 or None, draft["latest_revision_no"], msg),
                )
            return {
                "status": snap.status,
                "draft_id": draft_id,
                "latest_revision_no": draft["latest_revision_no"],
                "message": msg,
            }

        # 新链接抓通后更新私有句柄（即使内容未变，也把新 tempkey 句柄刷新到最新）
        self._save_refresh_handle(draft_id, refresh_source, snap.source_kind)

        # 内容指纹完全一致且未要求强制重审：跳过重渲染与重审，记录本次刷新成功
        if not force and snap.sanitized_sha256 and snap.sanitized_sha256 == draft.get("latest_snapshot_sha256"):
            with self._connect() as conn:
                conn.execute(
                    "UPDATE drafts SET status = 'active', last_refreshed_at = ? WHERE draft_id = ?",
                    (now, draft_id),
                )
                conn.execute(
                    "INSERT INTO refresh_events (draft_id, attempted_at, status, snapshot_sha256, revision_no, message) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        draft_id,
                        now,
                        "unchanged",
                        snap.sanitized_sha256,
                        draft["latest_revision_no"],
                        "内容指纹未变，跳过重复审校",
                    ),
                )
            if out_dir is None and target_out.exists():
                shutil.rmtree(target_out, ignore_errors=True)
            return {
                "status": "unchanged",
                "draft_id": draft_id,
                "revision_no": draft["latest_revision_no"],
                "snapshot_sha256": snap.sanitized_sha256,
                "latest_output_dir": draft.get("latest_output_dir"),
                "latest_pdf_path": draft.get("latest_pdf_path"),
                "message": "链接刷新成功，稿件正文与结构指纹未变化（如需强制重审请加 --force）",
            }

        # 内容发生变化或强制重审：沿用原草稿规则组合重跑完整审校并入库为下一修订版
        saved_profiles = draft.get("profiles") or None
        saved_ref = draft.get("reference_doc")
        if saved_ref and not Path(saved_ref).is_file():
            saved_ref = None
        report = EditorialReviewPipeline().run(
            None,
            target_out,
            snapshot_dir=snap_stage,
            profile_ids=saved_profiles,
            organization=draft.get("organization"),
            target_platform=draft.get("target_platform") or "wechat_mp",
            document_kind=draft.get("document_kind") or "general",
            matrix_preset=matrix_preset or draft.get("matrix_preset") or "core",
            reference_doc=saved_ref,
            authorship=draft.get("authorship_mode") or "auto",
            llm_provider=llm_provider,
            llm_model=llm_model,
            llm_base_url=llm_base_url,
            llm_api_key_env=llm_api_key_env,
            enable_search_tools=enable_search_tools,
            annotate_evidence=annotate_evidence,
            save_kb_candidates=save_kb_candidates,
            export_pdf=export_pdf,
            auto_archive=True,
            archive_dir=self.archive_dir,
            draft_id=draft_id,
            raw_source_for_archive=refresh_source,
            archive_note=note or ("强制重审刷新" if force else "链接内容更新触发重审"),
        )
        updated = self.get_draft(draft_id)
        latest_rev = (updated.get("revisions") or [{}])[0] if updated else {}
        return {
            "status": "updated",
            "draft_id": draft_id,
            "revision_no": updated["latest_revision_no"] if updated else next_rev,
            "previous_revision_no": draft["latest_revision_no"],
            "snapshot_sha256": report.snapshot_sha256,
            "output_dir": str(target_out),
            "pdf_path": latest_rev.get("pdf_path"),
            "html_path": str(target_out / "audit_report.html"),
            "diff": latest_rev.get("diff") or {},
            "summary": report.summary,
        }
