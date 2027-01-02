"""Markdown 审稿单导出器（采用统一 P0–P3/Info 轻重缓急、五大审校域与角色分流体系）。"""

from html import escape

from .json_exporter import clean_data, save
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
    merge_title_and_reason,
)


def position(loc):
    return format_human_locations(loc)


def _short_rule_refs(ev, rule_ref):
    raw_rules = ev.get("applicable_rules") or [rule_ref]
    short = []
    for item in raw_rules:
        token = str(item or "").split("/", 1)[-1].split("@", 1)[0].strip()
        if token and token not in short:
            short.append(token)
    return "、".join(short) or "—"


def cell(value):
    text = escape(str(value if value is not None else "—"), quote=False)
    for ch in ("\\", "|", "[", "]", "*", "_", "<", ">", chr(96)):
        text = text.replace(ch, "\\" + ch)
    return " ".join(text.splitlines())


def table(headers, rows):
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "---|" * len(headers),
        *["| " + " | ".join(cell(x) for x in row) + " |" for row in rows],
        "",
    ]


def write_markdown_report(report, path):
    d = clean_data(report.to_dict())
    s = d["summary"]
    triage = build_triage_summary(d)
    enriched = triage["enriched_issues"]
    pcounts = triage["priority_counts"]

    cv = s["content_verdict"]
    rv = s["release_verdict"]
    lines = [
        "# 审稿单 · " + cell(d["document_title"]),
        "",
        f"渠道 {cell(d['target_platform'])} · 组织 {cell(d['organization'])} · 快照 {cell(d['snapshot_sha256'])}",
        "",
        f"**内容审校：{cell(VERDICT_LABELS.get(cv, cv))}（{cell(cv)}）　｜　发布门禁：{cell(VERDICT_LABELS.get(rv, rv))}（{cell(rv)}）**",
        "",
        "　".join(f"{PRIORITY_META[p]['short_label']} {pcounts[p]}" for p in PRIORITY_ORDER),
        "",
        "；".join(cell(x) for x in s["reasons"]),
        "",
        "## 一、问题种类 × 轻重缓急总览",
        "",
    ]
    lines += table(
        ["审校种类（域）", "P0 阻断红线", "P1 发前必改", "P2 发前复核", "P3 择机优化", "Info 留痕", "合计", "参考依据"],
        [
            (
                row["label"],
                row["counts"]["P0"],
                row["counts"]["P1"],
                row["counts"]["P2"],
                row["counts"]["P3"],
                row["counts"]["Info"],
                row["total"],
                row["standard_ref"],
            )
            for row in triage["matrix"]
        ],
    )
    lines += ["### 按处置角色分工", ""]
    lines += table(
        ["处置角色", "P0 阻断", "P1 必改", "P2 复核", "P3 优化", "发前必办(P0–P2)", "合计"],
        [
            (
                ob["role"],
                ob["counts"]["P0"],
                ob["counts"]["P1"],
                ob["counts"]["P2"],
                ob["counts"]["P3"],
                ob["actionable"],
                ob["total"],
            )
            for ob in triage["owner_breakdown"]
        ],
    )
    lines += ["## 审核覆盖度", ""]
    lines += table(
        ["项目", "状态"],
        [(COVERAGE_LABELS.get(k, k), f"{COVERAGE_STATE_LABELS.get(v, v)}（{v}）") for k, v in d["coverage"].items()],
    )
    ctx_info = d.get("content_context") or {}
    if ctx_info:
        zc = ctx_info.get("zone_counts") or {}
        sc = triage["scope_counts"]
        lines += [
            "## 内容语境与修改作用域",
            "",
            f"- 稿件形态：{cell(ctx_info.get('authorship_label') or ctx_info.get('authorship_mode'))}"
            f"（体裁 `{cell(ctx_info.get('article_genre'))}`"
            + (f"，识别投稿/候选条目 {ctx_info.get('entry_count')} 组" if ctx_info.get("entry_count") else "")
            + "）",
            f"- 区块划分：编者正文 {zc.get('editorial_frame', 0)} 块 · 来稿/投稿区块 {zc.get('contributed_entry', 0)} 块 · 账号固定页尾 {zc.get('account_template_footer', 0)} 块",
            f"- 修改作用域：本篇正文/版面 {sc['article_edit']} 项 · 账号模板级 {sc['template_level']} 项 · 来稿文风参考 {sc['contributor_voice']} 项",
            f"- 编校原则：{cell(ctx_info.get('editorial_guidance') or '')}",
            "",
        ]
    lines += ["## 渲染复现矩阵", ""]
    lines += table(
        ["视口", "色系", "状态", "实测内容宽", "Darkmode 引擎 / 样式数", "加载图片", "问题数"],
        [
            (
                c["width"],
                c["color_scheme"],
                c["status"],
                c["article_content_width"],
                f"{c['darkmode_engine_detected']} / {c['darkmode_styles_applied']}",
                c["loaded_images"],
                sum(
                    any(
                        loc.get("viewport") == f"{c['width']}x{c['height']}@{c['dpr']}x"
                        and loc.get("color_scheme") == c["color_scheme"]
                        for loc in [i["location"], *i["related_locations"]]
                    )
                    for i in d["issues"]
                ),
            )
            for c in d["render_matrix"]
        ],
    )
    if d.get("animation_inspections") or d.get("dynamic_component_findings"):
        lines += ["## 动图与动态组件核查", ""]
        if d.get("animation_inspections"):
            lines += table(
                ["素材编号", "格式 / 尺寸", "帧数 / 时长", "体积", "首帧空白/渐入", "终态峰值帧", "关键帧对照图"],
                [
                    (
                        a["asset_id"],
                        f"{a.get('format', '')} {a.get('width', '')}x{a.get('height', '')}",
                        f"{a.get('n_frames', 1)} 帧 / {(a.get('total_duration_ms') or 0) / 1000:.2f}s",
                        f"{(a.get('byte_size') or 0) / 1024:.1f}KB",
                        "是" if a.get("blank_or_sparse_first_frame") else "否",
                        f"#f{a.get('peak_frame_index', 0)}",
                        a.get("keyframe_sheet_path") or "—",
                    )
                    for a in d["animation_inspections"]
                ],
            )
        if d.get("dynamic_component_findings"):
            lines += table(
                ["类型", "视口", "选择器", "初始态截图", "触发/滚动后态截图"],
                [
                    (
                        item.get("kind"),
                        item.get("cell_id"),
                        item.get("selector"),
                        item.get("before_screenshot") or "—",
                        item.get("after_screenshot") or "—",
                    )
                    for item in d["dynamic_component_findings"]
                ],
            )

    # 按轻重缓急（P0→Info）分层，每层内按五大审校域归类
    for prio in PRIORITY_ORDER:
        pm = PRIORITY_META[prio]
        sev = pm["severity"]
        items_p = [i for i in enriched if i["triage"]["priority"] == prio]
        lines += [f"## {pm['short_label']}（{sev} · {pm['urgency']}）", ""]
        if not items_p:
            lines += ["无。", ""]
            continue
        for dom in DOMAIN_ORDER:
            dom_items = [i for i in items_p if i["triage"]["domain"] == dom]
            if not dom_items:
                continue
            lines += [f"### {DOMAIN_META[dom]['label']}（{len(dom_items)} 项）", ""]
            rows = []
            for i in dom_items:
                ev = i.get("evidence") or {}
                tr = i["triage"]
                loc_str = format_human_locations(
                    i["location"],
                    i["related_locations"],
                    context_zone=str(ev.get("context_zone") or ""),
                    contributor_label=str(ev.get("contributor_label") or ""),
                )
                rows.append(
                    (
                        i["issue_id"],
                        tr["category_label"],
                        tr["owner_role"],
                        loc_str,
                        i["location"]["quote"],
                        merge_title_and_reason(i["title"], i["reason"], ev.get("target")),
                        _short_rule_refs(ev, i["rule_ref"]),
                        i["suggestion"],
                        f"{i['before'] or '—'} → {i['after'] or '—'}" if (i["before"] or i["after"]) else "—",
                    )
                )
            lines += table(
                [
                    "编号",
                    "细分种类",
                    "处置角色",
                    "位置",
                    "原文",
                    "原因",
                    "规则来源",
                    "修改建议",
                    "Before → After",
                ],
                rows,
            )

    annotated_key_issues = [
        i
        for i in enriched
        if i["triage"]["priority"] in ("P0", "P1", "P2") and (i.get("evidence") or {}).get("annotated_evidence_path")
    ]
    if annotated_key_issues:
        lines += ["## 重点问题图文圈注证据", ""]
        for i in annotated_key_issues[:24]:
            ev = i.get("evidence") or {}
            tr = i["triage"]
            img_ref = ev["annotated_evidence_path"]
            scheme_tag = "深色" if ev.get("annotated_color_scheme") == "dark" else "浅色"
            vp_tag = ev.get("annotated_viewport") or ""
            clean_r = compact_reason_only(i["title"], i["reason"])
            lines += [
                f"### {cell(tr['priority_short'])} · {cell(i['issue_id'])} · {cell(i['title'])}（{cell(tr['domain_label'])} / {cell(tr['category_label'])}）",
                "",
                f"- 责任角色：{cell(tr['owner_role'])} ｜ 作用域：{cell(tr['scope_label'])}",
                f"- 原文：`{cell(i['location'].get('quote') or '—')}`",
                *([f"- 原因：{cell(clean_r)}"] if clean_r else []),
                f"- 建议：{cell(i['suggestion'])}（圈注视图：{scheme_tag} {cell(vp_tag)}）",
                "",
                f"![{cell(i['issue_id'])} 圈注证据]({img_ref})",
                "",
            ]
    kb_hits = d.get("kb_matches") or []
    ent_queue = d.get("entity_verification_queue") or []
    if kb_hits or ent_queue:
        lines += ["## 专名知识库命中与待核专名队列", ""]
        if kb_hits:
            lines += ["### 已命中本地专名知识库", ""]
            lines += table(
                ["实体编号", "标准名称", "状态", "命中词", "口径说明"],
                [
                    (
                        h.get("entity_id"),
                        h.get("canonical"),
                        h.get("status"),
                        "、".join(h.get("matched_terms") or []),
                        (h.get("nuance_note") or "")[:90],
                    )
                    for h in kb_hits
                ],
            )
        if ent_queue:
            lines += ["### 待AI代理/人工核验的新专名", ""]
            lines += table(
                ["词条", "类型", "出现次数", "样例上下文", "核验重点"],
                [
                    (
                        q.get("term"),
                        q.get("entity_type"),
                        q.get("occurrences"),
                        (q.get("sample_context") or "")[:50],
                        q.get("verify_focus"),
                    )
                    for q in ent_queue
                ],
            )
    lines += ["## 未核验项清单（Unverified）", ""]
    lines += table(
        ["编号", "规则", "必检", "原因", "核对动作"],
        [(u["item_id"], u["check_ref"], u["required"], u["reason"], u["next_action"]) for u in d["unverified"]],
    )
    lines += ["## 人工复核及三审签发栏（Human Gates）", ""]
    lines += table(
        ["编号", "角色", "事项", "状态", "审核人", "时间"],
        [
            (
                grp["gate_id_label"],
                grp["role_label"],
                grp["title"],
                grp["status"],
                grp["reviewer"],
                grp["decided_at"],
            )
            for grp in group_human_gates_for_display(d["human_gates"])
        ],
    )
    save(path, "\n".join(lines))


def write_brief_markdown(report, path):
    """生成可直接转发给作者与美编的一页式极简 Markdown 修改单。"""
    d = clean_data(report.to_dict() if hasattr(report, "to_dict") else dict(report))
    s = d.get("summary") or {}
    meta = d.get("metadata_snapshot") or {}
    brief = build_brief_digest(d)
    cv = s.get("content_verdict") or "pass"
    acc = meta.get("account_name") or d.get("organization") or "—"
    c_items = brief["content_items"]
    l_items = brief["layout_items"]

    lines = [
        f"# 审稿修改单 · {d.get('document_title') or '未命名文稿'}",
        "",
        f"发布账号：{acc} ｜ 结论：{VERDICT_LABELS.get(cv, cv)}（正文 {len(c_items)} 项 · 版式 {len(l_items)} 项）",
        f"审校说明：{brief['tone_note']}",
        "",
    ]

    def append_section(heading: str, items: list[dict]) -> None:
        if not items:
            return
        lines.extend([f"## {heading}", ""])
        for idx, it in enumerate(items, 1):
            tr = it["triage"]
            ev = it.get("evidence") or {}
            loc_txt = format_human_locations(
                it.get("location"),
                it.get("related_locations"),
                context_zone=str(ev.get("context_zone") or ""),
                contributor_label=str(ev.get("contributor_label") or ""),
            )
            clean_r = compact_reason_only(it.get("title"), it.get("reason"))
            lines.append(f"{idx}. **[{tr['priority']}{tr['priority_label']} · {loc_txt}] {it.get('title')}**")
            if clean_r:
                lines.append(f"   - 问题：{clean_r}")
            if it.get("before") and it.get("after"):
                lines.append(f"   - 改写：`{it['before']}` → `{it['after']}`")
                if it.get("suggestion") and it["after"] not in str(it["suggestion"]):
                    lines.append(f"   - 提示：{it['suggestion']}")
            elif it.get("suggestion"):
                lines.append(f"   - 改法：{it['suggestion']}")
        lines.append("")

    append_section("一、正文与赛制修改（交文案）", c_items)
    append_section("二、版面与模板微调（交美编）", l_items)
    if not c_items and not l_items:
        lines.extend(["本次未检出需强制修改的正文或版式缺陷。", ""])

    if brief["pre_publish_checks"]:
        lines.extend(["## 三、发前核对清单", ""])
        for chk in brief["pre_publish_checks"]:
            lines.append(f"- [ ] {chk}")
        lines.append("")

    save(path, "\n".join(lines))
