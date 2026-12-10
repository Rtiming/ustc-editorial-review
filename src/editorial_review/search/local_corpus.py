"""本机已收藏推文库（saved_articles.sqlite3）与草稿库检索适配。

把“读完觉得有用的推文顺手收藏入库”做成独立SQLite表，与未发布审稿草稿严格分库；
全字段脱敏，支持多词检索、按公众号/日期过滤、浏览器HTML手动导入与秒级正文回读。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..ingest.base import safe_url
from ..paths import resolve_state_dir
from ..report.json_exporter import clean_text
from ..storage.archive import DraftArchiveStore, canonical_source_key
from .models import ArticleDocument, SearchHit

_SAVED_SCHEMA = """
CREATE TABLE IF NOT EXISTS saved_articles (
    saved_id TEXT PRIMARY KEY,
    canonical_key TEXT UNIQUE NOT NULL,
    article_id TEXT,
    source_channel TEXT NOT NULL,
    title TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT '',
    publish_time TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    saved_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_saved_account ON saved_articles(account);
CREATE INDEX IF NOT EXISTS idx_saved_pub ON saved_articles(publish_time);
CREATE INDEX IF NOT EXISTS idx_saved_article_id ON saved_articles(article_id);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize_query(query: str) -> list[str]:
    return [tok for tok in re.split(r"[\s,，、;；]+", (query or "").strip()) if tok]


def _make_snippet(text: str, tokens: list[str], max_len: int = 160) -> str:
    body = re.sub(r"\s+", " ", text or "").strip()
    if not body:
        return ""
    for tok in tokens:
        idx = body.lower().find(tok.lower())
        if idx >= 0:
            start = max(0, idx - 36)
            end = min(len(body), idx + len(tok) + 110)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(body) else ""
            return prefix + body[start:end] + suffix
    return body[:max_len] + ("…" if len(body) > max_len else "")


def _in_date_window(publish_time: str, start_date: str | None, end_date: str | None) -> bool:
    if not (start_date or end_date):
        return True
    m = re.search(r"(\d{4})[-/](\d{1,2})(?:[-/](\d{1,2}))?", publish_time or "")
    if not m:
        return False
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    norm = f"{y:04d}-{mo:02d}-{d:02d}"
    if start_date:
        s = start_date.replace("/", "-")
        if len(s) == 4:
            s = f"{s}-01-01"
        elif len(s) == 7:
            s = f"{s}-01"
        if norm < s[:10]:
            return False
    if end_date:
        e = end_date.replace("/", "-")
        if len(e) == 4:
            e = f"{e}-12-31"
        elif len(e) == 7:
            e = f"{e}-31"
        if norm > e[:10]:
            return False
    return True


class LocalArticleStore:
    """本机已收藏推文持久化存储（与草稿审校库分文件存放，同目录管理）。"""

    def __init__(self, archive_dir: str | Path | None = None) -> None:
        self.archive_dir = resolve_state_dir(archive_dir)
        self.archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.archive_dir / "saved_articles.sqlite3"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SAVED_SCHEMA)

    def save_article(
        self,
        article: ArticleDocument | dict[str, Any],
        *,
        tags: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        d = article.to_dict() if isinstance(article, ArticleDocument) else dict(article)
        raw_url = str(d.get("url") or "").strip()
        clean_url = clean_text(safe_url(raw_url) if raw_url.startswith(("http://", "https://")) else raw_url)
        article_id = str(d.get("article_id") or "").strip() or None
        title = clean_text(str(d.get("title") or "未命名文章"))
        account = clean_text(str(d.get("account") or ""))
        pub_time = clean_text(str(d.get("publish_time") or ""))
        content = clean_text(str(d.get("content") or ""))
        sha = str(d.get("content_sha256") or "") or hashlib.sha256(content.encode("utf-8")).hexdigest()
        summary = clean_text(str(d.get("summary") or _make_snippet(content, [], 180)))
        source_channel = str(d.get("source_channel") or "manual_import")

        ckey = canonical_source_key(
            clean_url or article_id or f"{account}:{title}", "wechat_mp_article", article_id or ""
        )
        now = _now_iso()
        tag_list = list(dict.fromkeys(str(t).strip() for t in (tags or []) if str(t).strip()))

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM saved_articles WHERE canonical_key = ? OR (article_id IS NOT NULL AND article_id = ?)",
                (ckey, article_id),
            ).fetchone()
            if existing is None:
                saved_id = "A-" + hashlib.sha256(f"{ckey}:{sha[:12]}".encode("utf-8")).hexdigest()[:10]
                conn.execute(
                    """
                    INSERT INTO saved_articles (
                        saved_id, canonical_key, article_id, source_channel, title, account,
                        publish_time, url, summary, content, content_sha256, tags_json, note,
                        saved_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        saved_id,
                        ckey,
                        article_id,
                        source_channel,
                        title,
                        account,
                        pub_time,
                        clean_url,
                        summary,
                        content,
                        sha,
                        json.dumps(tag_list, ensure_ascii=False),
                        clean_text(note),
                        now,
                        now,
                    ),
                )
                is_new = True
            else:
                saved_id = str(existing["saved_id"])
                old_tags = json.loads(existing["tags_json"] or "[]")
                merged_tags = list(dict.fromkeys([*old_tags, *tag_list]))
                # 保留更完整的正文，避免短摘要覆盖已归档全文
                new_content = content if len(content) >= len(existing["content"] or "") else existing["content"]
                new_sha = sha if new_content == content else existing["content_sha256"]
                conn.execute(
                    """
                    UPDATE saved_articles SET
                        article_id = COALESCE(?, article_id),
                        title = ?, account = COALESCE(NULLIF(?, ''), account),
                        publish_time = COALESCE(NULLIF(?, ''), publish_time),
                        url = COALESCE(NULLIF(?, ''), url),
                        summary = COALESCE(NULLIF(?, ''), summary),
                        content = ?, content_sha256 = ?, tags_json = ?,
                        note = CASE WHEN ? != '' THEN ? ELSE note END,
                        updated_at = ?
                    WHERE saved_id = ?
                    """,
                    (
                        article_id,
                        title,
                        account,
                        pub_time,
                        clean_url,
                        summary,
                        new_content,
                        new_sha,
                        json.dumps(merged_tags, ensure_ascii=False),
                        clean_text(note),
                        clean_text(note),
                        now,
                        saved_id,
                    ),
                )
                is_new = False
        return {"saved_id": saved_id, "is_new": is_new, "title": title, "account": account, "content_sha256": sha}

    def get_article(self, ref: str, *, offset: int = 0, max_chars: int = 12000) -> ArticleDocument | None:
        key = (ref or "").strip()
        if not key:
            return None
        ckey = canonical_source_key(key, "wechat_mp_article", key)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM saved_articles
                WHERE saved_id = ? OR article_id = ? OR canonical_key = ? OR url = ?
                LIMIT 1
                """,
                (key, key, ckey, key),
            ).fetchone()
        if row is None:
            return None
        full = str(row["content"] or "")
        chunk = full[offset : offset + max_chars]
        truncated = offset + max_chars < len(full)
        return ArticleDocument(
            status="ok",
            source_channel="local_saved",
            article_id=str(row["article_id"] or row["saved_id"]),
            title=str(row["title"] or ""),
            account=str(row["account"] or ""),
            publish_time=str(row["publish_time"] or ""),
            url=str(row["url"] or ""),
            content=chunk,
            content_sha256=str(row["content_sha256"] or ""),
            total_chars=len(full),
            truncated=truncated,
            next_offset=(offset + max_chars) if truncated else None,
            saved_id=str(row["saved_id"]),
            note="命中本机已收藏推文库（零网络请求）",
        )

    def search(
        self,
        query: str,
        *,
        queries: list[str] | None = None,
        account: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 15,
    ) -> list[SearchHit]:
        query_list = [q.strip() for q in (queries or ([query] if query else [])) if q and q.strip()]
        with self._connect() as conn:
            if account:
                rows = conn.execute(
                    "SELECT * FROM saved_articles WHERE account LIKE ? ORDER BY publish_time DESC, updated_at DESC LIMIT 300",
                    (f"%{account}%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM saved_articles ORDER BY publish_time DESC, updated_at DESC LIMIT 300"
                ).fetchall()

        hits: list[SearchHit] = []
        for row in rows:
            if not _in_date_window(str(row["publish_time"] or ""), start_date, end_date):
                continue
            title = str(row["title"] or "")
            acc = str(row["account"] or "")
            body = str(row["content"] or "")
            tags = " ".join(json.loads(row["tags_json"] or "[]"))
            hay_title = f"{title} {acc} {tags}".lower()
            hay_full = f"{hay_title} {body}".lower()

            matched_qs: list[str] = []
            score = 0.0
            if not query_list:
                score = 1.0
            else:
                for q in query_list:
                    toks = _tokenize_query(q)
                    if toks and all(t.lower() in hay_full for t in toks):
                        matched_qs.append(q)
                        title_bonus = sum(2.5 for t in toks if t.lower() in hay_title)
                        score += 2.0 + title_bonus
                if not matched_qs:
                    continue

            all_toks = [t for q in (matched_qs or query_list) for t in _tokenize_query(q)]
            hits.append(
                SearchHit(
                    hit_id=str(row["saved_id"]),
                    source_channel="local_saved",
                    title=title,
                    account=acc,
                    publish_time=str(row["publish_time"] or ""),
                    url=str(row["url"] or ""),
                    article_id=str(row["article_id"] or row["saved_id"]),
                    snippet=_make_snippet(body or str(row["summary"] or ""), all_toks),
                    has_full_content=bool(body.strip()),
                    matched_queries=matched_qs,
                    score=score + 0.5,
                )
            )
        hits.sort(key=lambda x: (-x.score, x.publish_time), reverse=False)
        hits.sort(key=lambda x: x.score, reverse=True)
        return hits[:limit]

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT account, COUNT(*) AS cnt, MAX(publish_time) AS latest FROM saved_articles WHERE account != '' GROUP BY account ORDER BY cnt DESC"
            ).fetchall()
        return [{"name": r["account"], "saved_count": r["cnt"], "latest_publish_time": r["latest"]} for r in rows]


def search_local_drafts(
    archive_dir: str | Path | None,
    query: str,
    *,
    queries: list[str] | None = None,
    account: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 10,
) -> list[SearchHit]:
    """将本地草稿审校库（DraftArchiveStore）中的稿件作为一等来源参与统一检索。"""
    store = DraftArchiveStore(archive_dir)
    query_list = [q.strip() for q in (queries or ([query] if query else [])) if q and q.strip()]
    with store._connect() as conn:
        rows = conn.execute(
            """
            SELECT draft_id, source_ref, title, account_name, organization,
                   latest_revision_no, latest_content_verdict,
                   p0_count, p1_count, p2_count, updated_at, full_text_excerpt
            FROM drafts
            ORDER BY updated_at DESC
            LIMIT 200
            """
        ).fetchall()

    hits: list[SearchHit] = []
    for row in rows:
        pub_time = str(row["updated_at"] or "")[:16].replace("T", " ")
        if not _in_date_window(pub_time, start_date, end_date):
            continue
        acc = str(row["account_name"] or row["organization"] or "")
        if account and account.lower() not in acc.lower():
            continue
        title = str(row["title"] or "")
        body = str(row["full_text_excerpt"] or "")
        hay_title = f"{title} {acc}".lower()
        hay_full = f"{hay_title} {body}".lower()
        matched_qs: list[str] = []
        score = 0.0
        if not query_list:
            score = 0.8
        else:
            for q in query_list:
                toks = _tokenize_query(q)
                if toks and all(t.lower() in hay_full for t in toks):
                    matched_qs.append(q)
                    score += 1.8 + sum(2.0 for t in toks if t.lower() in hay_title)
            if not matched_qs:
                continue
        all_toks = [t for q in (matched_qs or query_list) for t in _tokenize_query(q)]
        hits.append(
            SearchHit(
                hit_id=str(row["draft_id"]),
                source_channel="local_drafts",
                title=title,
                account=acc,
                publish_time=str(row["updated_at"] or "")[:16].replace("T", " "),
                url=str(row["source_ref"] or ""),
                draft_id=str(row["draft_id"]),
                snippet=_make_snippet(body, all_toks),
                has_full_content=bool(body.strip()),
                matched_queries=matched_qs,
                score=score,
                extra={
                    "revision_no": row["latest_revision_no"],
                    "content_verdict": row["latest_content_verdict"],
                    "p0": row["p0_count"],
                    "p1": row["p1_count"],
                    "p2": row["p2_count"],
                },
            )
        )
    hits.sort(key=lambda x: x.score, reverse=True)
    return hits[:limit]
