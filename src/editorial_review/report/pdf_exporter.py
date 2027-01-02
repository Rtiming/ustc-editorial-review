"""出版级 A4 审稿报告 PDF 导出器（基于本地离线 Chromium 矢量排版渲染）。

采用「轻重缓急（P0/P1/P2/P3/Info）× 五大审校域 × 处置角色」成熟分层结构，
在 P0/P1/P2 卡片内嵌高清图文圈注证据图，对 P3 建议按单篇润色/模板级/来稿参考聚合去重，
并在末页附未核验项与可打印三审三校签发单。
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from ..ingest.base import write_private
from ..render.playwright_renderer import _BROWSER_ARGS, _browser_path
from .json_exporter import clean_data
from .triage import (
    COVERAGE_LABELS,
    COVERAGE_STATE_LABELS,
    DOMAIN_META,
    DOMAIN_ORDER,
    PRIORITY_META,
    PRIORITY_ORDER,
    VERDICT_LABELS,
    build_brief_digest,
    build_triage_summary,
    compact_reason_only,
    format_human_locations,
    group_human_gates_for_display,
)

_PDF_ORIGIN = "https://pdf-report.local"
_PDF_CSP = (
    "default-src 'none'; img-src https://pdf-report.local data:; "
    "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
)
_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_CSS = """
@page {
  size: A4 portrait;
  margin: 15mm 12mm 16mm 12mm;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  color: #0F172A;
  background: #FFFFFF;
  font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 9.5pt;
  line-height: 1.5;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}
h1, h2, h3, h4 { margin: 0; font-weight: 700; color: #0F2942; }
h2, h3, .section-head, .domain-bar { break-after: avoid; page-break-after: avoid; }
p { margin: 0.25rem 0; }
code, .mono {
  font-family: "SFMono-Regular", Menlo, Consolas, monospace;
  font-size: 8.5pt;
}

/* 顶部报告头 */
.doc-header {
  border-top: 4px solid #0F2942;
  border-bottom: 1px solid #CBD5E1;
  padding: 10px 0 10px;
  margin-bottom: 10px;
}
.doc-kicker {
  font-size: 8pt;
  letter-spacing: 0.06em;
  color: #475569;
  font-weight: 600;
  margin-bottom: 3px;
}
.doc-title {
  font-size: 15.5pt;
  line-height: 1.28;
  color: #0F2942;
  margin-bottom: 6px;
}
.doc-meta {
  font-size: 8.2pt;
  color: #475569;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

/* 双结论栏 */
.verdict-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: #F8FAFC;
  border: 1px solid #CBD5E1;
  border-radius: 6px;
  padding: 8px 12px;
  margin-bottom: 10px;
  break-inside: avoid;
}
.verdict-badges { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.v-pill {
  display: inline-block;
  padding: 3px 9px;
  border-radius: 4px;
  font-size: 8.8pt;
  font-weight: 700;
  border: 1px solid transparent;
}
.v-pass { background: #ECFDF5; color: #065F46; border-color: #A7F3D0; }
.v-warn { background: #FFF7ED; color: #9A3412; border-color: #FED7AA; }
.v-rev { background: #FFF1F2; color: #BE123C; border-color: #FECDD3; }
.v-block { background: #FEF2F2; color: #991B1B; border-color: #FCA5A5; }
.v-reasons { font-size: 8.2pt; color: #475569; text-align: right; }

/* 五级轻重缓急 KPI 卡片 */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 7px;
  margin-bottom: 11px;
  break-inside: avoid;
}
.kpi-card {
  border-radius: 6px;
  padding: 7px 8px;
  border: 1px solid #E2E8F0;
  border-top-width: 3px;
}
.kpi-top { display: flex; justify-content: space-between; align-items: baseline; }
.kpi-code { font-size: 8.5pt; font-weight: 700; }
.kpi-num { font-size: 16pt; font-weight: 800; line-height: 1.1; }
.kpi-label { font-size: 8.3pt; font-weight: 700; margin-top: 2px; color: #1E293B; }
.kpi-urg { font-size: 7.2pt; color: #475569; margin-top: 2px; line-height: 1.25; }

/* 表格 */
table {
  width: 100%;
  border-collapse: collapse;
  margin: 6px 0 10px;
  font-size: 8.3pt;
}
th, td {
  border: 1px solid #CBD5E1;
  padding: 4.5px 6px;
  text-align: left;
  vertical-align: top;
  word-break: break-word;
}
th {
  background: #F1F5F9;
  color: #0F2942;
  font-weight: 700;
}
tr { break-inside: avoid; }
.num { text-align: center; font-variant-numeric: tabular-nums; white-space: nowrap; }
.zero { color: #94A3B8; }
.nz-p0 { color: #B91C1C; font-weight: 800; background: #FEF2F2; }
.nz-p1 { color: #BE123C; font-weight: 800; background: #FFF1F2; }
.nz-p2 { color: #C2410C; font-weight: 700; background: #FFF7ED; }
.nz-p3 { color: #1D4ED8; font-weight: 600; }
.nz-info { color: #0F766E; font-weight: 600; }

/* 语境与覆盖度 */
.meta-grid {
  display: grid;
  grid-template-columns: 1.3fr 1fr;
  gap: 8px;
  margin-bottom: 10px;
  break-inside: avoid;
}
.info-box {
  background: #F8FAFC;
  border: 1px solid #CBD5E1;
  border-radius: 6px;
  padding: 7px 9px;
  font-size: 8.2pt;
}
.info-box-title { font-weight: 700; color: #0F2942; margin-bottom: 4px; font-size: 8.5pt; }
.cov-list { display: flex; flex-wrap: wrap; gap: 4px; }
.cov-chip {
  font-size: 7.6pt;
  padding: 2px 6px;
  border-radius: 4px;
  border: 1px solid #CBD5E1;
  background: #FFFFFF;
}
.cov-complete { border-color: #86EFAC; background: #F0FDF4; color: #166534; }
.cov-partial { border-color: #FCD34D; background: #FFFBEB; color: #92400E; }
.cov-unavailable { border-color: #FCA5A5; background: #FEF2F2; color: #991B1B; }

/* 章节标题 */
.section-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
  border-bottom: 2px solid #0F2942;
  padding-bottom: 3px;
  margin: 14px 0 8px;
}
.section-head h2 { font-size: 12pt; white-space: nowrap; flex-shrink: 0; }
.section-sub { font-size: 8pt; color: #475569; text-align: right; }
.domain-bar {
  background: #F1F5F9;
  border-left: 4px solid #0F2942;
  padding: 4px 8px;
  margin: 9px 0 6px;
  font-size: 9pt;
  font-weight: 700;
  color: #0F2942;
  display: flex;
  justify-content: space-between;
}
.domain-bar span.ref { font-size: 7.5pt; font-weight: 400; color: #64748B; }

/* 问题精审卡片（左文右图） */
.issue-card {
  border: 1px solid #CBD5E1;
  border-left-width: 4px;
  border-radius: 6px;
  padding: 8px 10px;
  margin-bottom: 8px;
  background: #FFFFFF;
  break-inside: avoid;
  page-break-inside: avoid;
}
.issue-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 5px;
  border-bottom: 1px dashed #E2E8F0;
  padding-bottom: 4px;
}
.issue-title-line { font-size: 9.5pt; font-weight: 700; color: #0F172A; }
.tag {
  display: inline-block;
  font-size: 7.5pt;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 3px;
  margin-right: 4px;
  vertical-align: middle;
}
.tag-role {
  background: #F1F5F9;
  color: #334155;
  border: 1px solid #CBD5E1;
  font-weight: 600;
  white-space: nowrap;
}
.issue-body {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
  align-items: start;
}
.issue-body.with-img {
  grid-template-columns: 1.28fr 0.95fr;
}
.quote-box {
  background: #FFFBEB;
  border-left: 3px solid #D97706;
  padding: 3.5px 7px;
  margin: 3px 0 5px;
  font-size: 8.5pt;
  color: #451A03;
  word-break: break-all;
}
.kv-line { margin: 2.5px 0; font-size: 8.5pt; }
.kv-line b { color: #1E293B; }
.diff-box {
  background: #F8FAFC;
  border: 1px solid #E2E8F0;
  border-radius: 4px;
  padding: 3.5px 7px;
  margin: 4px 0;
  font-size: 8.3pt;
}
.diff-before { color: #B91C1C; text-decoration: line-through; }
.diff-after { color: #047857; font-weight: 700; }
.foot-meta { font-size: 7.5pt; color: #64748B; margin-top: 4px; }
.ev-wrap {
  border: 1px solid #CBD5E1;
  border-radius: 5px;
  padding: 4px;
  background: #F8FAFC;
  text-align: center;
}
.ev-wrap img {
  max-width: 100%;
  max-height: 215px;
  width: auto;
  height: auto;
  object-fit: contain;
  display: block;
  margin: 0 auto;
  border-radius: 3px;
}
.ev-cap { font-size: 7.2pt; color: #475569; margin-top: 3px; }

/* 浅深色对照与动图 */
.pair-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin: 6px 0 10px;
  break-inside: avoid;
}
.pair-card {
  border: 1px solid #CBD5E1;
  border-radius: 6px;
  padding: 6px;
  background: #F8FAFC;
  text-align: center;
}
.pair-card img {
  max-width: 100%;
  max-height: 310px;
  object-fit: contain;
  display: block;
  margin: 4px auto 0;
  border: 1px solid #E2E8F0;
}
.anim-box {
  border: 1px solid #CBD5E1;
  border-radius: 6px;
  padding: 7px;
  margin-bottom: 8px;
  background: #F8FAFC;
  break-inside: avoid;
}
.anim-box img { max-width: 100%; max-height: 210px; object-fit: contain; display: block; margin: 5px auto 0; }

/* 三审签发区 */
.signoff-box {
  border: 1.5px solid #0F2942;
  border-radius: 6px;
  padding: 9px 10px;
  margin-top: 8px;
  background: #FFFFFF;
  break-inside: avoid;
}
.signoff-note { font-size: 8pt; color: #475569; margin-top: 4px; }
.page-break { page-break-before: always; break-before: page; }
.small-note { font-size: 8pt; color: #475569; margin: 4px 0; }
"""


def _esc(value: Any) -> str:
    return escape(str(value if value is not None else "—"))


def _verdict_class(v: str) -> str:
    if v == "pass":
        return "v-pass"
    if v in ("pass_with_warnings", "incomplete"):
        return "v-warn"
    if v == "blocked":
        return "v-block"
    return "v-rev"


def _format_loc(loc: dict[str, Any]) -> str:
    parts = []
    if loc.get("paragraph_index") is not None:
        parts.append(f"第{int(loc['paragraph_index']) + 1}段")
    if loc.get("block_id"):
        parts.append(str(loc["block_id"]))
    if loc.get("field_name"):
        parts.append(str(loc["field_name"]))
    if loc.get("viewport"):
        parts.append(str(loc["viewport"]))
    if loc.get("color_scheme"):
        parts.append("深色模式" if loc["color_scheme"] == "dark" else "浅色模式")
    return " · ".join(parts) or str(loc.get("area") or "正文")


def build_printable_html(
    report: Any,
    base_dir: str | Path,
    *,
    asset_prefix: str = "files/",
) -> tuple[str, dict[str, Path]]:
    """构造带完整分级分类与内嵌图文圈注证据的 A4 打印 HTML 及本地图片映射表。"""
    raw = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    d = clean_data(raw)
    root = Path(base_dir).resolve()
    triage = build_triage_summary(d)
    enriched = triage["enriched_issues"]
    summary = d.get("summary") or {}

    file_map: dict[str, Path] = {}
    rev_map: dict[Path, str] = {}

    def register_img(ref: str | None) -> str | None:
        if not ref:
            return None
        cand = (root / ref).resolve()
        if not cand.is_relative_to(root) or cand.suffix.lower() not in _MIME_BY_EXT or not cand.is_file():
            return None
        if cand in rev_map:
            return f"{asset_prefix}{rev_map[cand]}"
        token = f"img_{len(file_map) + 1:04d}{cand.suffix.lower()}"
        file_map[token] = cand
        rev_map[cand] = token
        return f"{asset_prefix}{token}"

    parts: list[str] = [
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
        f"<title>审稿报告 · {_esc(d.get('document_title') or '未命名文稿')}</title>",
        f"<style>{_CSS}</style></head><body>",
    ]

    # 1. 页头与元信息
    ctx_info = d.get("content_context") or {}
    auth_label = ctx_info.get("authorship_label") or ctx_info.get("authorship_mode") or "未指定"
    gen_time = str(d.get("generated_at") or "")[:19].replace("T", " ")
    sha_short = str(d.get("snapshot_sha256") or "")[:16]
    parts.append(
        "<header class='doc-header'>"
        "<div class='doc-kicker'>中国科学技术大学团学融媒体 · 自动化审稿与质检报告（v2）</div>"
        f"<h1 class='doc-title'>{_esc(d.get('document_title') or '未命名文稿')}</h1>"
        "<div class='doc-meta'>"
        f"<span>发布渠道：<b>{_esc(d.get('target_platform') or '—')}</b></span>"
        f"<span>适用组织：<b>{_esc(d.get('organization') or '通用校级规范')}</b></span>"
        f"<span>稿件形态：<b>{_esc(auth_label)}</b></span>"
        f"<span>快照指纹：<span class='mono'>{_esc(sha_short or '—')}</span></span>"
        f"<span>生成时间：{_esc(gen_time or '—')}</span>"
        "</div></header>"
    )

    # 2. 双结论印章栏
    cv = str(summary.get("content_verdict") or "pass")
    rv = str(summary.get("release_verdict") or "incomplete")
    reasons = summary.get("reasons") or []
    parts.append(
        "<section class='verdict-strip'>"
        "<div class='verdict-badges'>"
        f"<span class='v-pill {_verdict_class(cv)}'>内容审校：{_esc(VERDICT_LABELS.get(cv, cv))}</span>"
        f"<span class='v-pill {_verdict_class(rv)}'>发布门禁：{_esc(VERDICT_LABELS.get(rv, rv))}</span>"
        "</div>"
        f"<div class='v-reasons'>{_esc('；'.join(reasons) if reasons else '无门禁阻断原因')}</div>"
        "</section>"
    )

    # 3. 五级轻重缓急 KPI 卡片
    pcounts = triage["priority_counts"]
    parts.append("<section class='kpi-grid'>")
    for code in PRIORITY_ORDER:
        pm = PRIORITY_META[code]
        cnt = pcounts[code]
        parts.append(
            f"<div class='kpi-card' style='background:{pm['bg']};border-color:{pm['border']};border-top-color:{pm['color']}'>"
            f"<div class='kpi-top'><span class='kpi-code' style='color:{pm['color']}'>{_esc(code)}</span>"
            f"<span class='kpi-num' style='color:{pm['color']}'>{cnt}</span></div>"
            f"<div class='kpi-label'>{_esc(pm['label'])}</div>"
            f"<div class='kpi-urg'>{_esc(pm['urgency'])}</div>"
            "</div>"
        )
    parts.append("</section>")

    # 4. 二维总览表（种类 × 轻重缓急）
    parts.append(
        "<div class='section-head'><h2>一、问题种类 × 轻重缓急总览</h2>"
        "<span class='section-sub'>参考 CY/T 266—2023 差错分级 · 宣字〔2025〕8/9号 · 发版门禁 P0–P3</span></div>"
    )
    parts.append(
        "<table><thead><tr>"
        "<th style='width:18%'>审校种类（域）</th>"
        "<th class='num' style='width:9%'>P0 阻断</th>"
        "<th class='num' style='width:9%'>P1 必改</th>"
        "<th class='num' style='width:9%'>P2 复核</th>"
        "<th class='num' style='width:9%'>P3 优化</th>"
        "<th class='num' style='width:9%'>Info 留痕</th>"
        "<th class='num' style='width:8%'>合计</th>"
        "<th>适用依据</th>"
        "</tr></thead><tbody>"
    )
    for row in triage["matrix"]:
        rc = row["counts"]

        def td_num(code: str, cls: str) -> str:
            v = rc[code]
            return f"<td class='num {cls if v else 'zero'}'>{v}</td>"

        parts.append(
            "<tr>"
            f"<td><b>{_esc(row['label'])}</b></td>"
            f"{td_num('P0', 'nz-p0')}"
            f"{td_num('P1', 'nz-p1')}"
            f"{td_num('P2', 'nz-p2')}"
            f"{td_num('P3', 'nz-p3')}"
            f"{td_num('Info', 'nz-info')}"
            f"<td class='num'><b>{row['total']}</b></td>"
            f"<td>{_esc(row['standard_ref'])}</td>"
            "</tr>"
        )
    parts.append("</tbody></table>")

    # 5. 按责任角色派单表
    parts.append(
        "<table><thead><tr>"
        "<th style='width:22%'>处置责任角色</th>"
        "<th class='num' style='width:11%'>P0 阻断</th>"
        "<th class='num' style='width:11%'>P1 必改</th>"
        "<th class='num' style='width:11%'>P2 复核</th>"
        "<th class='num' style='width:12%'>P3 优化</th>"
        "<th class='num' style='width:14%'>发前必办(P0–P2)</th>"
        "<th>建议处理顺序</th>"
        "</tr></thead><tbody>"
    )
    role_hints = {
        "主编 / 审核老师": "优先拍板红线、通知条款冲突与来稿统稿边界，最后签发三审",
        "文案 / 采编": "先清除未定稿占位符与硬错，再核对专名、标点与摘要",
        "美编 / 排版": "先修深色模式文字遮挡与裁剪溢出，模板白块/页尾字号可统一改模板",
        "运营 / 发布": "补齐微信后台字段，真机扫码验证小程序码、投票与外链入口",
    }
    for ob in triage["owner_breakdown"]:
        oc = ob["counts"]
        act = ob["actionable"]
        parts.append(
            "<tr>"
            f"<td><b>{_esc(ob['role'])}</b></td>"
            f"<td class='num {'nz-p0' if oc['P0'] else 'zero'}'>{oc['P0']}</td>"
            f"<td class='num {'nz-p1' if oc['P1'] else 'zero'}'>{oc['P1']}</td>"
            f"<td class='num {'nz-p2' if oc['P2'] else 'zero'}'>{oc['P2']}</td>"
            f"<td class='num {'nz-p3' if oc['P3'] else 'zero'}'>{oc['P3']}</td>"
            f"<td class='num'><b>{act}</b></td>"
            f"<td>{_esc(role_hints.get(ob['role'], ''))}</td>"
            "</tr>"
        )
    parts.append("</tbody></table>")

    # 6. 语境与覆盖度并排盒
    zc = ctx_info.get("zone_counts") or {}
    sc = triage["scope_counts"]
    cov_chips = []
    for k, v in (d.get("coverage") or {}).items():
        cls = (
            "cov-complete"
            if v == "complete"
            else ("cov-partial" if v == "partial" else ("cov-unavailable" if v == "unavailable" else ""))
        )
        cov_chips.append(
            f"<span class='cov-chip {cls}'>{_esc(COVERAGE_LABELS.get(k, k))}：{_esc(COVERAGE_STATE_LABELS.get(v, v))}</span>"
        )
    parts.append(
        "<div class='meta-grid'>"
        "<div class='info-box'>"
        "<div class='info-box-title'>内容语境与修改作用域</div>"
        f"<p>稿件形态：<b>{_esc(auth_label)}</b>"
        + (f"（识别 {ctx_info['entry_count']} 组来稿/候选条目）" if ctx_info.get("entry_count") else "")
        + f"；区块：编者正文 {zc.get('editorial_frame', 0)} · 来稿 {zc.get('contributed_entry', 0)} · 页尾模板 {zc.get('account_template_footer', 0)}</p>"
        f"<p>问题分布：本篇正文/版面 <b>{sc['article_edit']}</b> 项 · 账号模板级 <b>{sc['template_level']}</b> 项 · 来稿文风参考 <b>{sc['contributor_voice']}</b> 项</p>"
        + (
            f"<p class='small-note'>{_esc(ctx_info['editorial_guidance'])}</p>"
            if ctx_info.get("editorial_guidance")
            else ""
        )
        + "</div>"
        "<div class='info-box'>"
        "<div class='info-box-title'>六维审校覆盖度</div>"
        f"<div class='cov-list'>{''.join(cov_chips)}</div>"
        f"<p class='small-note' style='margin-top:6px'>正文字数：{d.get('stats', {}).get('characters', '—')} 字 · 圈注证据图：{d.get('stats', {}).get('annotated_evidence_count', 0)} 张 · 规则包：{len(d.get('profiles_applied') or [])} 个</p>"
        "</div></div>"
    )

    # 渲染单条问题卡片的辅助函数
    def render_issue_card(item: dict[str, Any]) -> str:
        tr = item["triage"]
        pm = PRIORITY_META[tr["priority"]]
        ev = item.get("evidence") or {}
        loc = item.get("location") or {}
        img_url = register_img(ev.get("annotated_evidence_path") or loc.get("screenshot_ref"))
        quote = str(loc.get("quote") or "").strip()
        before = item.get("before")
        after = item.get("after")
        raw_rules = ev.get("applicable_rules") or [item.get("rule_ref") or item.get("rule_id") or ""]
        short_rules = []
        for r_item in raw_rules:
            tok = str(r_item or "").split("/", 1)[-1].split("@", 1)[0].strip()
            if tok and tok not in short_rules:
                short_rules.append(tok)
        rules_str = "、".join(short_rules)
        clean_r = compact_reason_only(item.get("title"), item.get("reason"))
        sugg = str(item.get("suggestion") or "").strip()

        left_parts = []
        if quote:
            left_parts.append(f"<div class='quote-box'>原文：{_esc(quote[:140])}</div>")
        if clean_r:
            left_parts.append(f"<div class='kv-line'><b>病因：</b>{_esc(clean_r)}</div>")
        skip_redundant_sugg = bool(after and sugg in (f"建议改为「{after}」", f"改为「{after}」"))
        if sugg and not skip_redundant_sugg:
            left_parts.append(f"<div class='kv-line'><b>改法：</b>{_esc(sugg)}</div>")
        if before or after:
            left_parts.append(
                "<div class='diff-box'>对照："
                f"<span class='diff-before'>{_esc(before or '—')}</span> → "
                f"<span class='diff-after'>{_esc(after or '待核实')}</span></div>"
            )
        extra_tags = []
        if tr["scope"] != "article_edit":
            extra_tags.append(tr["scope_label"])
        if ev.get("contributor_label"):
            extra_tags.append(f"来稿：{ev['contributor_label']}")
        human_loc = format_human_locations(loc, item.get("related_locations") or [])
        left_parts.append(
            f"<div class='foot-meta'>定位：{_esc(human_loc)}"
            + (f" ｜ 归属：{_esc(' · '.join(extra_tags))}" if extra_tags else "")
            + f" ｜ 依据：{_esc(rules_str)}</div>"
        )

        right_html = ""
        if img_url:
            scheme_lbl = "深色模式" if ev.get("annotated_color_scheme") == "dark" else "浅色模式"
            vp_lbl = ev.get("annotated_viewport") or ""
            right_html = (
                "<div class='ev-wrap'>"
                f"<img src='{img_url}' alt='{_esc(item.get('issue_id'))}'>"
                f"<div class='ev-cap'>{_esc(item.get('issue_id'))} 图文圈注证据 · {scheme_lbl} {_esc(vp_lbl)}</div>"
                "</div>"
            )

        body_cls = "issue-body with-img" if img_url else "issue-body"
        return (
            f"<article class='issue-card' style='border-left-color:{pm['color']}'>"
            "<div class='issue-head'>"
            "<div class='issue-title-line'>"
            f"<span class='tag' style='background:{pm['bg']};color:{pm['color']};border:1px solid {pm['border']}'>{_esc(tr['priority'])} · {_esc(tr['priority_label'])}</span>"
            f"<span class='mono'>{_esc(item.get('issue_id'))}</span> · {_esc(item.get('title'))}"
            f"<span style='font-size:7.8pt;font-weight:400;color:#475569'>（{_esc(tr['category_label'])}）</span>"
            "</div>"
            f"<span class='tag tag-role'>责任：{_esc(tr['owner_role'])}</span>"
            "</div>"
            f"<div class='{body_cls}'><div>{''.join(left_parts)}</div>{right_html}</div>"
            "</article>"
        )

    # 7. P0 阻断红线 & P1 发前必改（按种类分组，逐条配图文圈注）
    for sec_idx, prio_code in (("二", "P0"), ("三", "P1"), ("四", "P2")):
        pm = PRIORITY_META[prio_code]
        items_p = [i for i in enriched if i["triage"]["priority"] == prio_code]
        if prio_code == "P0" and not items_p:
            parts.append(
                f"<div class='section-head'><h2>{sec_idx}、{pm['short_label']}（0 项）</h2>"
                f"<span class='section-sub'>{_esc(pm['urgency'])}</span></div>"
                "<p class='small-note'>本次未检出阻断发布的红线违规项（仍须完成后续语义复核与人工三审签发）。</p>"
            )
            continue
        parts.append(
            f"<div class='section-head'><h2>{sec_idx}、{pm['short_label']}（{len(items_p)} 项）</h2>"
            f"<span class='section-sub'>{_esc(pm['urgency'])} — {_esc(pm['action'])}</span></div>"
        )
        if not items_p:
            parts.append("<p class='small-note'>无。</p>")
            continue
        for dom in DOMAIN_ORDER:
            dom_items = [i for i in items_p if i["triage"]["domain"] == dom]
            if not dom_items:
                continue
            dm = DOMAIN_META[dom]
            parts.append(
                f"<div class='domain-bar'><span>{_esc(dm['label'])}（{len(dom_items)} 项）</span>"
                f"<span class='ref'>{_esc(dm['standard_ref'])}</span></div>"
            )
            for item in dom_items:
                parts.append(render_issue_card(item))

    # 8. P3 择机优化（聚合为单篇润色 / 账号模板级 / 来稿文风参考三组紧凑表）
    p3_total = pcounts["P3"]
    parts.append(
        f"<div class='section-head'><h2>五、P3 择机优化建议（{p3_total} 项 · 按作用域聚合）</h2>"
        "<span class='section-sub'>不阻断发稿；模板级优化改一次即可惠及后续推送，来稿文风尊重原作者</span></div>"
    )
    if not p3_total:
        parts.append("<p class='small-note'>无。</p>")
    else:
        for group_key, group_title in (
            ("article_edit", "5.1 本篇正文与版式润色建议"),
            ("template_level", "5.2 账号固定模板级优化（建议在公众号/秀米模板中一次性优化）"),
            ("contributor_voice", "5.3 来稿/投稿区块文风参考（避免过度改写来稿原貌）"),
        ):
            grouped = triage["p3_groups"][group_key]
            if not grouped:
                continue
            cnt = sum(len(v) for v in grouped.values())
            parts.append(f"<div class='domain-bar'><span>{group_title}（{cnt} 项）</span></div>")
            parts.append(
                "<table><thead><tr>"
                "<th style='width:20%'>细分类别</th>"
                "<th class='num' style='width:7%'>数量</th>"
                "<th style='width:14%'>责任角色</th>"
                "<th style='width:27%'>涉及编号与代表原文</th>"
                "<th>合并优化建议</th>"
                "</tr></thead><tbody>"
            )
            for cat_lbl, rows in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
                ids = ", ".join(r["issue_id"] for r in rows[:5]) + (" 等" if len(rows) > 5 else "")
                samples = [str((r.get("location") or {}).get("quote") or "").strip()[:28] for r in rows[:2]]
                samples = [s for s in samples if s]
                sample_str = f"{ids}" + (f"（如：{' / '.join(samples)}）" if samples else "")
                parts.append(
                    "<tr>"
                    f"<td><b>{_esc(cat_lbl)}</b></td>"
                    f"<td class='num'>{len(rows)}</td>"
                    f"<td>{_esc(rows[0]['triage']['owner_role'])}</td>"
                    f"<td>{_esc(sample_str)}</td>"
                    f"<td>{_esc(rows[0].get('suggestion'))}</td>"
                    "</tr>"
                )
            parts.append("</tbody></table>")

    # 9. Info 状态留痕
    info_items = [i for i in enriched if i["triage"]["priority"] == "Info"]
    if info_items:
        parts.append(
            f"<div class='section-head'><h2>六、Info 状态留痕与入口检测（{len(info_items)} 项）</h2>"
            "<span class='section-sub'>客观识别记录，供发布前真机扫码复核与归档</span></div>"
        )
        parts.append(
            "<table><thead><tr>"
            "<th style='width:10%'>编号</th><th style='width:22%'>类别</th>"
            "<th style='width:38%'>检测记录</th><th>核验动作</th>"
            "</tr></thead><tbody>"
        )
        for item in info_items:
            clean_r = compact_reason_only(item.get("title"), item.get("reason"))
            rec_txt = f"{_esc(item.get('title'))} — {_esc(clean_r)}" if clean_r else _esc(item.get("title"))
            parts.append(
                "<tr>"
                f"<td class='mono'>{_esc(item.get('issue_id'))}</td>"
                f"<td>{_esc(item['triage']['category_label'])}</td>"
                f"<td>{rec_txt}</td>"
                f"<td>{_esc(item.get('suggestion'))}</td>"
                "</tr>"
            )
        parts.append("</tbody></table>")

    # 10. 专名知识库命中与待核专名队列
    kb_hits = d.get("kb_matches") or []
    ent_queue = d.get("entity_verification_queue") or []
    if kb_hits or ent_queue:
        parts.append(
            "<div class='section-head'><h2>七、中国科大专名知识库核查与待核队列</h2>"
            "<span class='section-sub'>已核实口径自动复用 · 新出现院系/实验室/英才班/嘉宾送AI代理或人工核实</span></div>"
        )
        if kb_hits:
            parts.append(
                "<table><thead><tr>"
                "<th style='width:22%'>标准名称</th><th style='width:10%'>状态</th>"
                "<th style='width:22%'>稿内命中词</th><th>核定口径说明</th>"
                "</tr></thead><tbody>"
            )
            for h in kb_hits:
                parts.append(
                    "<tr>"
                    f"<td><b>{_esc(h.get('canonical'))}</b></td>"
                    f"<td class='num'>{_esc(h.get('status'))}</td>"
                    f"<td>{_esc('、'.join(h.get('matched_terms') or []))}</td>"
                    f"<td>{_esc((h.get('nuance_note') or '')[:110])}</td>"
                    "</tr>"
                )
            parts.append("</tbody></table>")
        if ent_queue:
            parts.append(
                "<table><thead><tr>"
                "<th style='width:24%'>待核新专名</th><th style='width:15%'>类型</th>"
                "<th class='num' style='width:8%'>频次</th><th>核验重点与样例上下文</th>"
                "</tr></thead><tbody>"
            )
            for q in ent_queue[:16]:
                parts.append(
                    "<tr>"
                    f"<td><b>{_esc(q.get('term'))}</b></td>"
                    f"<td>{_esc(q.get('entity_type'))}</td>"
                    f"<td class='num'>{q.get('occurrences', 1)}</td>"
                    f"<td>{_esc(q.get('verify_focus'))}（{_esc((q.get('sample_context') or '')[:46])}）</td>"
                    "</tr>"
                )
            parts.append("</tbody></table>")

    # 11. 浅色 vs 深色首屏视觉复现与动图关键帧
    cells = d.get("render_matrix") or []
    anims = d.get("animation_inspections") or []
    if cells or anims:
        parts.append(
            "<div class='section-head'><h2>八、多端视口、深浅色首屏对照与动图核查</h2>"
            "<span class='section-sub'>离线同源 Chromium + 微信原生 Darkmode 引擎复现</span></div>"
        )
        light_390 = next((c for c in cells if c.get("width") == 390 and c.get("color_scheme") == "light"), None)
        dark_390 = next((c for c in cells if c.get("width") == 390 and c.get("color_scheme") == "dark"), None)
        l_img = register_img((light_390.get("screenshot_paths") or [None])[0]) if light_390 else None
        d_img = register_img((dark_390.get("screenshot_paths") or [None])[0]) if dark_390 else None
        if l_img and d_img:
            parts.append(
                "<div class='pair-grid'>"
                f"<div class='pair-card'><b>浅色模式首屏（390px）</b><img src='{l_img}' alt='浅色首屏'></div>"
                f"<div class='pair-card'><b>深色模式首屏（390px）</b><img src='{d_img}' alt='深色首屏'></div>"
                "</div>"
            )
        if cells:
            parts.append(
                "<table><thead><tr>"
                "<th>视口</th><th>色系</th><th class='num'>状态</th><th class='num'>内容宽(px)</th>"
                "<th class='num'>Darkmode样式数</th><th class='num'>加载图片</th><th class='num'>断图</th>"
                "</tr></thead><tbody>"
            )
            for c in cells:
                parts.append(
                    "<tr>"
                    f"<td>{_esc(c.get('label') or c.get('profile_name'))} ({c.get('width')}px)</td>"
                    f"<td>{'深色' if c.get('color_scheme') == 'dark' else '浅色'}</td>"
                    f"<td class='num'>{_esc(c.get('status'))}</td>"
                    f"<td class='num'>{_esc(c.get('article_content_width'))}</td>"
                    f"<td class='num'>{c.get('darkmode_styles_applied', 0)}</td>"
                    f"<td class='num'>{c.get('loaded_images', 0)}</td>"
                    f"<td class='num'>{c.get('broken_images', 0)}</td>"
                    "</tr>"
                )
            parts.append("</tbody></table>")
        flagged_anim_ids = {
            (i.get("location") or {}).get("asset_id")
            for i in enriched
            if i.get("category") in ("animated_blank_first_frame", "oversized_animation")
        }
        for a in anims:
            if a.get("asset_id") not in flagged_anim_ids:
                continue
            sheet_url = register_img(a.get("keyframe_sheet_path"))
            if sheet_url:
                dur_s = round((a.get("total_duration_ms") or 0) / 1000.0, 2)
                kb_sz = round((a.get("byte_size") or 0) / 1024.0, 1)
                parts.append(
                    "<div class='anim-box'>"
                    f"<b>需关注的动图关键帧对照：{_esc(a.get('asset_id'))}</b>"
                    f"（{_esc(a.get('format'))} {a.get('width')}×{a.get('height')} · {a.get('n_frames')}帧 / {dur_s}s / {kb_sz}KB · 峰值终态帧 #f{a.get('peak_frame_index')}）"
                    f"<img src='{sheet_url}' alt='动图关键帧'></div>"
                )

    # 12. 未核验项与可打印三审三校签发栏
    unverified = d.get("unverified") or []
    gates = d.get("human_gates") or []
    parts.append(
        "<div class='section-head'><h2>九、未核验项与三审三校签发栏</h2>"
        "<span class='section-sub'>依据《中国科学技术大学新闻宣传管理办法》（宣字〔2025〕8号）及《新媒体管理办法》（宣字〔2025〕9号）</span></div>"
    )
    if unverified:
        parts.append(
            "<table><thead><tr>"
            "<th style='width:9%'>编号</th><th style='width:8%' class='num'>必检</th>"
            "<th style='width:34%'>待核原因</th><th>后续补证动作</th>"
            "</tr></thead><tbody>"
        )
        for u in unverified:
            parts.append(
                "<tr>"
                f"<td class='mono'>{_esc(u.get('item_id'))}</td>"
                f"<td class='num'>{'是' if u.get('required') else '否'}</td>"
                f"<td>{_esc(u.get('reason'))}</td>"
                f"<td>{_esc(u.get('next_action'))}</td>"
                "</tr>"
            )
        parts.append("</tbody></table>")

    parts.append("<div class='signoff-box'><b>人工复核与三审三校签发单（打印/归档留痕）</b>")
    parts.append(
        "<table><thead><tr>"
        "<th style='width:8%'>编号</th><th style='width:13%'>审核环节</th>"
        "<th style='width:40%'>把关事项</th><th style='width:17%'>结论勾选</th>"
        "<th style='width:12%'>签字</th><th style='width:10%'>日期</th>"
        "</tr></thead><tbody>"
    )
    for grp in group_human_gates_for_display(gates):
        raw_title = str(grp.get("title") or "").strip()
        gate_desc = raw_title if len(raw_title) <= 96 else (raw_title[:94].rstrip("，、；") + "…")
        items_in_grp = grp["items"]
        span = len(items_in_grp)
        for idx, g in enumerate(items_in_grp):
            desc_cell = f"<td rowspan='{span}'>{_esc(gate_desc)}</td>" if idx == 0 else ""
            parts.append(
                "<tr>"
                f"<td class='mono'>{_esc(g.get('gate_id'))}</td>"
                f"<td><b>{_esc(g.get('role'))}</b></td>"
                f"{desc_cell}"
                "<td style='white-space:nowrap'>□ 同意　□ 修改</td>"
                f"<td>{_esc(g.get('reviewer') or '')}</td>"
                f"<td>{_esc(g.get('decided_at') or '')}</td>"
                "</tr>"
            )
    parts.append("</tbody></table>")
    parts.append(
        "<div class='signoff-note'>注：自动化审校与AI代理核查用于辅助排错与证据留痕，不替代责任编辑与分管领导的三审三校和微信真机预览终验。</div>"
        "</div></body></html>"
    )
    return "".join(parts), file_map


def write_pdf_report(
    report: Any,
    pdf_path: str | Path,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    """将审校报告离线渲染为 A4 出版级 PDF（自动内嵌图文圈注证据截图与页眉页脚页码）。"""
    out_pdf = Path(pdf_path).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    root = Path(base_dir or out_pdf.parent).resolve()

    raw = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    title_short = str(clean_data(raw).get("document_title") or "未命名文稿")[:28]
    html, file_map = build_printable_html(raw, root, asset_prefix=f"{_PDF_ORIGIN}/files/")

    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    page_url = f"{_PDF_ORIGIN}/report.html"
    header_tpl = (
        "<div style='width:100%;font-size:7.5pt;color:#64748B;padding:0 12mm;"
        "display:flex;justify-content:space-between;font-family:PingFang SC,Microsoft YaHei,sans-serif;'>"
        "<span>中国科大团学推文与新闻稿审核报告</span>"
        f"<span>{_esc(title_short)}</span></div>"
    )
    footer_tpl = (
        "<div style='width:100%;font-size:7.5pt;color:#64748B;padding:0 12mm;"
        "display:flex;justify-content:space-between;font-family:PingFang SC,Microsoft YaHei,sans-serif;'>"
        "<span>分级分类依据：CY/T 266—2023 · 宣字〔2025〕8/9号 · P0–P3 处置门禁</span>"
        "<span>第 <span class='pageNumber'></span> / <span class='totalPages'></span> 页</span></div>"
    )

    try:
        _render_pdf(out_pdf, html, file_map, page_url, header_tpl, footer_tpl, sync_playwright)
    except PlaywrightError as exc:
        raise RuntimeError("PDF渲染失败，请检查本机Chromium与Playwright") from exc
    return out_pdf


_BRIEF_CSS = """
@page { size: A4 portrait; margin: 12mm 11mm 13mm 11mm; }
* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0; color: #0F172A; background: #FFFFFF;
  font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  font-size: 9pt; line-height: 1.45;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
.hdr {
  border-top: 3.5px solid #0F2942; border-bottom: 1px solid #CBD5E1;
  padding: 7px 0 8px; margin-bottom: 7px;
  display: flex; justify-content: space-between; align-items: flex-start; gap: 12px;
}
.kicker { font-size: 7.6pt; color: #475569; font-weight: 600; letter-spacing: 0.04em; }
.title { font-size: 13.5pt; font-weight: 800; color: #0F2942; margin: 2px 0 3px; line-height: 1.25; }
.meta { font-size: 7.9pt; color: #475569; }
.badge {
  display: inline-block; padding: 4px 10px; border-radius: 5px;
  font-size: 8.6pt; font-weight: 700; white-space: nowrap;
}
.b-rev { background: #FFF1F2; color: #BE123C; border: 1px solid #FECDD3; }
.b-warn { background: #FFF7ED; color: #9A3412; border: 1px solid #FED7AA; }
.b-pass { background: #ECFDF5; color: #065F46; border: 1px solid #A7F3D0; }
.tone {
  background: #F8FAFC; border-left: 3px solid #0F2942;
  padding: 4.5px 9px; font-size: 8.1pt; color: #334155; margin-bottom: 8px; border-radius: 0 4px 4px 0;
}
.sec {
  font-size: 9.8pt; font-weight: 800; color: #0F2942;
  border-bottom: 1.5px solid #0F2942; padding-bottom: 2px; margin: 8px 0 6px;
  display: flex; justify-content: space-between; align-items: baseline;
}
.sec span { font-size: 7.6pt; font-weight: 500; color: #64748B; }
.card {
  border: 1px solid #CBD5E1; border-left: 3.5px solid #BE123C;
  border-radius: 5px; padding: 6px 8px; margin-bottom: 5.5px;
  break-inside: avoid; page-break-inside: avoid;
}
.card.p2 { border-left-color: #C2410C; }
.card-grid { display: grid; grid-template-columns: 1fr; gap: 8px; align-items: center; }
.card-grid.has-img { grid-template-columns: 1.52fr 0.78fr; }
.ctitle { font-size: 9.1pt; font-weight: 700; color: #0F172A; margin-bottom: 2.5px; }
.pill {
  display: inline-block; font-size: 7.2pt; font-weight: 700;
  padding: 0.5px 5px; border-radius: 3px; margin-right: 5px; vertical-align: 1px;
}
.p-p1 { background: #FFF1F2; color: #BE123C; border: 1px solid #FECDD3; }
.p-p2 { background: #FFF7ED; color: #C2410C; border: 1px solid #FED7AA; }
.loc { font-size: 7.5pt; font-weight: 500; color: #64748B; margin-left: 4px; }
.line { font-size: 8.2pt; color: #1E293B; margin: 1.5px 0; }
.diff {
  background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 4px;
  padding: 2.5px 6px; margin-top: 3px; font-size: 8pt; line-height: 1.38;
}
.del { color: #B91C1C; text-decoration: line-through; }
.ins { color: #047857; font-weight: 700; }
.thumb {
  border: 1px solid #E2E8F0; border-radius: 4px; background: #F8FAFC;
  padding: 2px; text-align: center;
}
.thumb img {
  max-width: 100%; max-height: 98px; width: auto; height: auto;
  object-fit: contain; display: block; margin: 0 auto;
}
.checks {
  background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 5px;
  padding: 6px 9px; margin-top: 7px; break-inside: avoid;
}
.chk-item { font-size: 8.1pt; color: #1E293B; margin: 2px 0; }
"""


def build_brief_printable_html(
    report: Any,
    base_dir: str | Path,
    *,
    asset_prefix: str = "files/",
) -> tuple[str, dict[str, Path]]:
    """构造面向直接转发给作者/美编的一页式极简审稿修改单 HTML。"""
    raw = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    d = clean_data(raw)
    root = Path(base_dir).resolve()
    brief = build_brief_digest(d)
    summary = d.get("summary") or {}
    meta = d.get("metadata_snapshot") or {}

    file_map: dict[str, Path] = {}
    rev_map: dict[Path, str] = {}

    def register_img(ref: str | None) -> str | None:
        if not ref:
            return None
        cand = (root / ref).resolve()
        if not cand.is_relative_to(root) or cand.suffix.lower() not in _MIME_BY_EXT or not cand.is_file():
            return None
        if cand in rev_map:
            return f"{asset_prefix}{rev_map[cand]}"
        token = f"bimg_{len(file_map) + 1:04d}{cand.suffix.lower()}"
        file_map[token] = cand
        rev_map[cand] = token
        return f"{asset_prefix}{token}"

    cv = str(summary.get("content_verdict") or "pass")
    b_cls = "b-pass" if cv == "pass" else ("b-warn" if cv == "pass_with_warnings" else "b-rev")
    acc = meta.get("account_name") or d.get("organization") or "—"
    gen_date = str(d.get("generated_at") or "")[:10]
    c_items = brief["content_items"]
    l_items = brief["layout_items"]

    parts = [
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
        f"<title>审稿修改单 · {_esc(d.get('document_title') or '未命名文稿')}</title>",
        f"<style>{_BRIEF_CSS}</style></head><body>",
        "<header class='hdr'><div>"
        "<div class='kicker'>中国科大团学新媒体 · 审稿修改单（一页精简版）</div>"
        f"<div class='title'>{_esc(d.get('document_title') or '未命名文稿')}</div>"
        f"<div class='meta'>发布账号：<b>{_esc(acc)}</b>　｜　审校日期：{_esc(gen_date)}"
        f"　｜　待办汇总：正文 <b>{len(c_items)}</b> 项 · 版式 <b>{len(l_items)}</b> 项</div>"
        "</div>"
        f"<span class='badge {b_cls}'>{_esc(VERDICT_LABELS.get(cv, cv))}</span>"
        "</header>",
        f"<div class='tone'>{_esc(brief['tone_note'])}</div>",
    ]

    def render_brief_card(idx: int, it: dict[str, Any]) -> str:
        tr = it["triage"]
        ev = it.get("evidence") or {}
        loc = it.get("location") or {}
        prio = tr["priority"]
        p_cls = "p-p2" if prio == "P2" else "p-p1"
        c_cls = "card p2" if prio == "P2" else "card"
        loc_txt = format_human_locations(
            loc,
            it.get("related_locations"),
            context_zone=str(ev.get("context_zone") or ""),
            contributor_label=str(ev.get("contributor_label") or ""),
        )
        img_url = register_img(ev.get("annotated_evidence_path") or loc.get("screenshot_ref"))
        clean_r = compact_reason_only(it.get("title"), it.get("reason"))
        before, after = it.get("before"), it.get("after")
        sugg = str(it.get("suggestion") or "").strip()

        lines_html = [
            "<div class='ctitle'>"
            f"<span class='pill {p_cls}'>{_esc(prio)} {_esc(tr['priority_label'])}</span>"
            f"{idx}. {_esc(it.get('title'))}"
            f"<span class='loc'>（{_esc(loc_txt)}）</span></div>"
        ]
        if clean_r:
            lines_html.append(f"<div class='line'><b>问题：</b>{_esc(clean_r)}</div>")
        if before and after:
            if sugg and str(after) not in sugg:
                lines_html.append(f"<div class='line'><b>改法：</b>{_esc(sugg)}</div>")
            lines_html.append(
                f"<div class='diff'><span class='del'>{_esc(before)}</span> → <span class='ins'>{_esc(after)}</span></div>"
            )
        elif sugg:
            lines_html.append(f"<div class='line'><b>改法：</b>{_esc(sugg)}</div>")

        right = f"<div class='thumb'><img src='{img_url}' alt='圈注'></div>" if img_url else ""
        g_cls = "card-grid has-img" if img_url else "card-grid"
        return f"<div class='{c_cls}'><div class='{g_cls}'><div>{''.join(lines_html)}</div>{right}</div></div>"

    if c_items:
        parts.append(
            f"<div class='sec'><div>一、正文与赛制修改（交文案 · {len(c_items)}项）</div>"
            "<span>核准事实排期与条款自洽</span></div>"
        )
        for idx, item in enumerate(c_items, 1):
            parts.append(render_brief_card(idx, item))

    if l_items:
        parts.append(
            f"<div class='sec'><div>二、版面与模板微调（交美编 · {len(l_items)}项）</div>"
            "<span>模板层改一次即可惠及后续推送</span></div>"
        )
        for idx, item in enumerate(l_items, 1):
            parts.append(render_brief_card(idx, item))

    if not c_items and not l_items:
        parts.append("<div class='checks'><b>正文与版面未检出必改缺陷</b>，完成下方发前勾核即可进入签发。</div>")

    if brief["pre_publish_checks"]:
        parts.append("<div class='sec'><div>三、发前核对与签发（勾选即发）</div><span>真机终验与三审留痕</span></div>")
        parts.append("<div class='checks'>")
        for chk in brief["pre_publish_checks"]:
            parts.append(f"<div class='chk-item'>□ {_esc(chk)}</div>")
        parts.append("</div>")

    parts.append("</body></html>")
    return "".join(parts), file_map


def write_brief_pdf_report(
    report: Any,
    pdf_path: str | Path,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    """将审校结果离线渲染为一页式极简修改单 PDF（方便直接转发给文案与美编）。"""
    out_pdf = Path(pdf_path).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    root = Path(base_dir or out_pdf.parent).resolve()

    raw = report.to_dict() if hasattr(report, "to_dict") else dict(report)
    title_short = str(clean_data(raw).get("document_title") or "未命名文稿")[:28]
    html, file_map = build_brief_printable_html(raw, root, asset_prefix=f"{_PDF_ORIGIN}/files/")

    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    page_url = f"{_PDF_ORIGIN}/brief.html"
    header_tpl = "<div></div>"
    footer_tpl = (
        "<div style='width:100%;font-size:7pt;color:#94A3B8;padding:0 11mm;"
        "display:flex;justify-content:space-between;font-family:PingFang SC,Microsoft YaHei,sans-serif;'>"
        f"<span>审稿修改单（精简版） · {_esc(title_short)}</span>"
        "<span>第 <span class='pageNumber'></span> / <span class='totalPages'></span> 页</span></div>"
    )
    try:
        _render_pdf(out_pdf, html, file_map, page_url, header_tpl, footer_tpl, sync_playwright)
    except PlaywrightError as exc:
        raise RuntimeError("简版PDF渲染失败，请检查本机Chromium与Playwright") from exc
    return out_pdf


def _render_pdf(out_pdf, html, file_map, page_url, header_tpl, footer_tpl, sync_playwright):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=_browser_path(playwright),
            headless=True,
            args=_BROWSER_ARGS,
            proxy={"server": "http://127.0.0.1:0", "bypass": "<-loopback>"},
        )
        try:
            context = browser.new_context(
                viewport={"width": 1024, "height": 1448},
                device_scale_factor=2.0,
                service_workers="block",
                accept_downloads=False,
                offline=True,
            )

            def intercept(route) -> None:
                url = route.request.url
                if route.request.method != "GET":
                    route.abort()
                elif url == page_url:
                    route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body=html,
                        headers={"Content-Security-Policy": _PDF_CSP, "Referrer-Policy": "no-referrer"},
                    )
                elif url.startswith(f"{_PDF_ORIGIN}/files/"):
                    token = url.removeprefix(f"{_PDF_ORIGIN}/files/")
                    local_file = file_map.get(token)
                    if local_file and local_file.is_file():
                        mime = _MIME_BY_EXT.get(local_file.suffix.lower(), "application/octet-stream")
                        route.fulfill(status=200, content_type=mime, body=local_file.read_bytes())
                    else:
                        route.abort()
                else:
                    route.abort()

            try:
                context.route("**/*", intercept)
                page = context.new_page()
                page.set_default_timeout(15000)
                page.goto(page_url, wait_until="load", timeout=20000)
                page.evaluate(
                    """async () => {
                        await Promise.allSettled(Array.from(document.images, im => im.decode()));
                        if (document.fonts && document.fonts.ready) await document.fonts.ready;
                    }"""
                )
                pdf_bytes = page.pdf(
                    format="A4",
                    print_background=True,
                    display_header_footer=True,
                    header_template=header_tpl,
                    footer_template=footer_tpl,
                    margin={"top": "16mm", "right": "11mm", "bottom": "16mm", "left": "11mm"},
                    prefer_css_page_size=False,
                )
                write_private(out_pdf, pdf_bytes)
            finally:
                context.close()
        finally:
            browser.close()
