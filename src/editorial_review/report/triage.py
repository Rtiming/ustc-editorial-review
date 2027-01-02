"""成熟审校分级分类与处置分流体系（对标 CY/T 266—2023、高校三审三校及发布门禁实践）。

作为 JSON、Markdown、HTML 工作台与 PDF 审稿单的唯一分级分类口径：
1. 轻重缓急（Priority）：P0 阻断红线 → P1 发前必改 → P2 发前复核 → P3 择机优化（含模板级） → Info 状态留痕；
2. 问题种类（Domain × Subcategory）：五大审校域与全中文细分问题名，不向非技术编辑暴露英文代码标识；
3. 处置角色（Owner Role）：主编/审核老师、文案/采编、美编/排版、运营/发布。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

# 五级轻重缓急定义（参考 CY/T 266—2023 差错分级、政务新媒体一票否决与发版门禁 P0-P3）
PRIORITY_ORDER: tuple[str, ...] = ("P0", "P1", "P2", "P3", "Info")

PRIORITY_META: dict[str, dict[str, str]] = {
    "P0": {
        "code": "P0",
        "severity": "blocker",
        "label": "阻断红线",
        "short_label": "P0 阻断红线",
        "urgency": "立即停发 · 必须清零",
        "action": "实行一票否决，未彻底消除并复检通过前严禁推送或签发",
        "color": "#B91C1C",
        "bg": "#FEF2F2",
        "border": "#FECACA",
    },
    "P1": {
        "code": "P1",
        "severity": "major",
        "label": "发前必改",
        "short_label": "P1 发前必改",
        "urgency": "高优紧急 · 本版修完复检",
        "action": "影响事实准确、核心条款、正文可读性或入口可用性，须在本版修正后再推送",
        "color": "#BE123C",
        "bg": "#FFF1F2",
        "border": "#FECDD3",
    },
    "P2": {
        "code": "P2",
        "severity": "minor",
        "label": "发前复核",
        "short_label": "P2 发前复核",
        "urgency": "中优重要 · 责编逐项拍板",
        "action": "存在规范偏差、专名层级疑点、标点错用或深色退化，须人工核实修正或确认保留",
        "color": "#C2410C",
        "bg": "#FFF7ED",
        "border": "#FED7AA",
    },
    "P3": {
        "code": "P3",
        "severity": "suggestion",
        "label": "择机优化",
        "short_label": "P3 择机优化",
        "urgency": "低优建议 · 视档期润色",
        "action": "用于提升阅读体验或沉淀账号模板，单篇发稿不强制阻断",
        "color": "#1D4ED8",
        "bg": "#EFF6FF",
        "border": "#BFDBFE",
    },
    "Info": {
        "code": "Info",
        "severity": "info",
        "label": "状态留痕",
        "short_label": "Info 状态留痕",
        "urgency": "只读归档 · 无需改稿",
        "action": "记录二维码解码、小程序码识别与动效盘点等客观检测留痕",
        "color": "#0F766E",
        "bg": "#F0FDFA",
        "border": "#99F6E4",
    },
}

SEVERITY_TO_PRIORITY: dict[str, str] = {
    "blocker": "P0",
    "major": "P1",
    "minor": "P2",
    "suggestion": "P3",
    "info": "Info",
}

DOMAIN_ORDER: tuple[str, ...] = (
    "compliance",
    "fact",
    "language",
    "layout_visual",
    "release_readiness",
)

DOMAIN_META: dict[str, dict[str, str]] = {
    "compliance": {
        "key": "compliance",
        "label": "合规与红线",
        "standard_ref": "宣字〔2025〕8/9号 · 政务新媒体错敏与平台红线",
        "description": "政治导向、涉港澳台/涉外称谓、保密、版权授权、平台诱导/违规引流、原创与AIGC声明",
    },
    "fact": {
        "key": "fact",
        "label": "事实与逻辑",
        "standard_ref": "CY/T 266—2023 知识性/逻辑性差错 · 本期官方原件核对",
        "description": "未定稿占位符、旧稿残留、通知条款冲突、日期星期校验、候选人排序与人名职务事实",
    },
    "language": {
        "key": "language",
        "label": "语言与专名",
        "standard_ref": "GB/T 15834/15835 · 校章程与科大专名知识库",
        "description": "校名简称、院系与科技英才班专名、错别字与语病、标点符号、数字单位、期刊体例与可读性",
    },
    "layout_visual": {
        "key": "layout_visual",
        "label": "版式与视觉",
        "standard_ref": "微信多端视口 × 浅/深色模式离线像素复现",
        "description": "深色遮挡、文字重叠/裁剪、横向溢出、对比度退化、数字拆行、字号层级、白块/透明图、动图与二维码",
    },
    "release_readiness": {
        "key": "release_readiness",
        "label": "发布与流程",
        "standard_ref": "微信公众号发布规范 · 宣字〔2025〕8/9号三审三校",
        "description": "标题摘要、封面与作者、可执行入口与外链、文末署名声明、账号备案与三审签发留痕",
    },
}

CATEGORY_LABELS: dict[str, str] = {
    # 合规与红线
    "political_term": "政治表述规范",
    "political_watch": "重要政治/政策表述复核提醒",
    "territorial_term": "涉港澳台/涉外表述",
    "preview_safety": "预览敏感参数外泄",
    "induced": "平台诱导分享/关注风险",
    "inducement": "平台诱导分享/关注风险",
    "contact": "文内联系方式与外链风险",
    "external_link": "外链合规与跳转风险",
    "copyright_notice_text": "版权与转载声明",
    "original_statement": "原创声明核验",
    "copyright_stat": "原创声明状态",
    "aigc": "AI生成内容标识",
    "aigc_type": "AI生成合成内容标识",
    # 事实与逻辑
    "unresolved_choice_placeholder": "未定稿占位符",
    "residual_template_brackets": "模板括号残留",
    "placeholder": "占位符或旧稿残留",
    "stale_template": "疑似旧年模板残留",
    "date_weekday": "日期与星期不一致",
    "weekday": "日期与星期不一致",
    "invalid_date": "无效日历日期",
    "date_order": "起止日期顺序倒置",
    "name_order": "承诺排序与实际顺序不符",
    "campus_alias_inconsistency": "同篇校区简称不统一",
    "time_range_inconsistency": "同篇时段连接符不统一",
    "anonymous_direct_quote": "匿名直接引语待核",
    "fabricated_quote": "疑似虚构/矛盾直接引语",
    "direct_quote_verification": "直接引语出处与真实性",
    "enumerated_count_mismatch": "声称数目与列举项数不符",
    "yzjt_exhaustive_dengdi": "服务地已穷尽误加“等地”",
    "exhaustive_list_dengdi": "列举已尽误加“等/等地”",
    "yzjt_stage_timeline": "支教队阶段与时间线偏差",
    "fact_guest_bio": "嘉宾履历与头衔核实",
    "fact_entity": "实体与事实核查",
    "fact_physics_error": "科普与物理原理错误",
    "fact_science_error": "科普与专业常识错误",
    "fact_physics_expression": "实验描写与语病搭配",
    "logic_gap": "上下文逻辑漏洞",
    "text_image_cohesion": "正文与配图/图注衔接",
    "title_subtitle_consistency": "标题/副标题/摘要一致性",
    "title_and_entity_consistency": "标题与活动专名一致性",
    "title_mismatch": "标题与正文不一致",
    "timeline_contradiction": "发稿时间与活动时段矛盾",
    "expired_activity_window": "报名或活动截止日期已过",
    "internal_rule_conflict": "前后条款或门槛自相矛盾",
    "missing_contest_essentials": "赛事/活动核心要素缺失",
    "historical_frequency_and_season": "办赛周期与历史记录偏差",
    "stgzw_event_and_commercial": "社团活动要素与商业风控",
    "stgzw_political_and_ideology": "校园意识形态与安全边界",
    "xsh_brand_and_contest": "学生会品牌与赛事要素核对",
    "semantic_review": "语义综合审校",
    # 语言与专名
    "school_name": "校名拼写错误",
    "school_alias": "校名简称不统一",
    "ustc_college_hierarchy": "并列学院括号套写/英才班层级",
    "ustc_entity_term": "校内院系/专名规范",
    "student_club_name": "学生社团注册全称",
    "org_term": "组织专名规范",
    "org_terminology": "组织机构规范称谓",
    "mixed_terms": "同篇专名混用",
    "cohort": "支教队届次称谓",
    "plan_name": "全国项目全称补全",
    "project_quotes": "项目名引号规范",
    "yzjt_term": "研支团专名拼写",
    "yzjt_place": "服务地行政区划名称",
    "award_name": "评选奖项规范写法",
    "application_category": "申报类别一致性",
    "time_colon": "时刻全角冒号",
    "halfwidth": "中文混用半角标点",
    "spacing": "中文语段多余空格",
    "cjk_latin_spacing_inconsistency": "同篇中英文间距不统一",
    "range": "数值范围连接符",
    "date_range_dash": "起止时间误用破折号",
    "unpaired": "标点配对缺失",
    "leading": "段首孤立标点",
    "units": "数字与计量单位",
    "ratio": "比例与分数写法",
    "typo": "高频错别字",
    "word_usage": "词语搭配与语义重复",
    "collocation_error": "词语搭配与语病",
    "grammar_and_collocation": "语病与词语搭配",
    "grammar_missing_subject": "复句暗换主语/主语残缺",
    "ai_cliche_prose": "AI套话与失真升华",
    "wordiness": "冗余措辞",
    "long_paragraph": "长段可读性",
    "publication_style": "书名号与期刊体例",
    # 版式与视觉
    "text_box_occlusions": "色块/卡片遮挡文字",
    "text_overlaps": "文字重叠",
    "clipped_text": "文本被容器裁剪",
    "horizontal_overflows": "内容横向溢出",
    "low_contrast": "文字对比度不足",
    "low_contrast_footer": "页尾声明文字对比度",
    "fixed_light_background": "深色模式浅底低对比",
    "darkmode_white_box_glare": "深色模式纯白底块",
    "darkmode_white_bg_containers": "深色背景图容器白底",
    "transparent_png_contrast_loss": "透明图深色可见度退化",
    "darkmode_risks": "深色模式兼容风险",
    "cross_theme": "深浅色模式跨主题异常",
    "mid_token_wraps": "年份/数字行尾折断",
    "small_fonts": "正文字号偏小",
    "small_fonts_footer": "页尾署名/声明字号偏小",
    "font_levels": "全文字号档位过多",
    "broken_images": "图片加载失败/断图",
    "distorted_images": "图片宽高比拉伸失真",
    "missing_alt": "图片缺少替代文本(alt)",
    "uncaptioned_images": "连续多图缺少图注",
    "ingest_image_unavailable": "远程图片未拉取",
    "whitespace_bands": "版面大段异常留白",
    "animated_blank_first_frame": "动图首帧空白/渐入",
    "oversized_animation": "动图帧数或体积偏大",
    "interactive_svg_smil": "点击展开交互式SVG",
    "auto_svg_smil": "自动播放SVG动效",
    "scroll_carousel_container": "内滚滑动/轮播容器",
    "hidden_animated_content": "初始隐藏/折叠内容层",
    "embedded_media_widgets": "嵌入音视频/富媒体组件",
    "svg_foreign_object": "SVG内嵌正文兼容核对",
    "miniprogram_code_detected": "微信小程序码(太阳码)",
    "qr_decoded": "二维码已离线解码",
    # 发布与流程
    "title": "标题长度与可读性",
    "title_sources": "多处标题来源不一致",
    "digest": "推送摘要缺失/字数",
    "author": "作者字段配置",
    "cover": "封面图配置",
    "cover_url": "封面图配置",
    "is_temp_preview": "微信临时预览状态",
    "source_url": "预览凭据安全/原文链接",
    "missing_action": "正文承诺入口缺失",
    "hidden_link": "隐藏或极小链接",
    "footer_credits": "文末编校署名栏",
    "credits_and_format_check": "文末分工与署名核对",
    "credits_and_signoff_check": "三审署名与签发核对",
    "stgzw_signoff": "社团三审三校签发",
    "xsh_signoff": "学生会四级审校签发",
}

OWNER_ROLES: tuple[str, ...] = (
    "主编 / 审核老师",
    "文案 / 采编",
    "美编 / 排版",
    "运营 / 发布",
)

VERDICT_LABELS: dict[str, str] = {
    "pass": "通过",
    "pass_with_warnings": "通过（有待复核项）",
    "needs_revision": "待修改",
    "blocked": "阻断发布",
    "incomplete": "发布未就绪（待补证/签发）",
}

COVERAGE_LABELS: dict[str, str] = {
    "body": "正文提取",
    "metadata": "元数据",
    "images": "图片素材",
    "stylesheets": "样式表",
    "links": "链接与入口",
    "mobile_layout": "移动端排版",
    "dark_mode": "深色模式",
}

COVERAGE_STATE_LABELS: dict[str, str] = {
    "complete": "完整覆盖",
    "partial": "部分覆盖",
    "unavailable": "未覆盖",
    "not_applicable": "不适用",
}


def category_label(category: str) -> str:
    if not category:
        return "一般审校项"
    if category in CATEGORY_LABELS:
        return CATEGORY_LABELS[category]
    if category.startswith("reference_"):
        return f"通知对照偏差（{category.removeprefix('reference_')}）"
    # 避免外部模型自定义英文 snake_case 分类直接暴露给非技术编辑
    if all(ord(ch) < 128 for ch in category):
        low = category.lower()
        for token, zh in (
            ("timeline", "时间线与排期核对"),
            ("date", "日期与时刻核对"),
            ("quote", "引语真实性核对"),
            ("grammar", "语法与搭配审校"),
            ("title", "标题与摘要一致性"),
            ("credit", "署名与签发核对"),
            ("signoff", "三审签发核对"),
            ("fact", "事实与口径核对"),
            ("logic", "上下文逻辑审校"),
            ("visual", "版式与视觉核对"),
            ("qr", "二维码与入口核验"),
        ):
            if token in low:
                return zh
        return "语义与文本审校项"
    return category


def domain_label(dimension: str) -> str:
    return DOMAIN_META.get(dimension, {}).get("label", dimension)


def compact_reason_only(title: str | None, reason: str | None) -> str:
    """剥离 reason 中与 title 完全重复或重复起首的前缀，保持校对短批注精炼。"""
    t = str(title or "").strip().rstrip("。；")
    r = str(reason or "").strip()
    if not r or r.rstrip("。；") == t:
        return ""
    if t and r.startswith(t):
        rest = r[len(t) :].lstrip("。：:—- 　")
        return rest
    return r


def merge_title_and_reason(title: str | None, reason: str | None, target: Any = None) -> str:
    """合并标题与原因为不重复的紧凑校对批注。"""
    t = str(title or "").strip().rstrip("。；")
    r = compact_reason_only(t, reason).rstrip("。")
    if t and r and t not in r:
        base = f"{t}：{r}"
    else:
        base = r or t or "—"
    if target:
        base = f"{base}（目标：{target}）"
    return base


def format_human_locations(
    primary_loc: dict[str, Any] | None,
    related_locs: list[dict[str, Any]] | None = None,
    *,
    context_zone: str = "",
    contributor_label: str = "",
) -> str:
    """将多视口与块定位压缩为面向人工编辑的简明定位短语（隐藏冗长 CSS 选择器与浮点坐标）。"""
    loc = primary_loc or {}
    all_locs = [loc, *(related_locs or [])]

    prefix = ""
    if context_zone == "contributed_entry":
        prefix = f"[来稿·{contributor_label}] " if contributor_label else "[来稿区] "
    elif context_zone in ("account_template_footer", "account_template_chrome"):
        prefix = "[账号模板] "

    p_idx = loc.get("paragraph_index")
    blk = loc.get("block_id")
    fld = loc.get("field_name")
    aid = loc.get("asset_id")
    area = str(loc.get("area") or "")

    if p_idx is not None and blk:
        anchor = f"第{int(p_idx) + 1}段({blk})"
    elif p_idx is not None:
        anchor = f"第{int(p_idx) + 1}段"
    elif blk:
        anchor = str(blk)
    elif fld == "title" or area == "title":
        anchor = "外标题"
    elif fld == "digest":
        anchor = "摘要"
    elif fld:
        anchor = f"元数据·{fld}"
    elif aid:
        anchor = f"素材·{aid}"
    elif area == "footer":
        anchor = "页尾区"
    elif area == "image":
        anchor = "正文配图"
    elif area == "metadata":
        anchor = "元数据"
    else:
        anchor = "版面元素"

    widths: list[str] = []
    custom_vps: list[str] = []
    schemes: set[str] = set()
    for item in all_locs:
        vp = str(item.get("viewport") or "").strip()
        if vp:
            head = vp.split("x", 1)[0]
            if head.isdigit():
                if head not in widths:
                    widths.append(head)
            elif vp not in custom_vps:
                custom_vps.append(vp)
        cs = item.get("color_scheme")
        if cs in ("light", "dark"):
            schemes.add(cs)

    widths.sort(key=int)
    vp_parts: list[str] = []
    if widths:
        vp_parts.append("/".join(widths) + "px")
    if custom_vps:
        vp_parts.extend(custom_vps)
    vp_str = "·".join(vp_parts)
    if schemes == {"light", "dark"}:
        theme_str = "浅·深色"
    elif schemes == {"dark"}:
        theme_str = "深色"
    elif schemes == {"light"}:
        theme_str = "浅色"
    else:
        theme_str = ""

    if vp_str and theme_str:
        suffix = f"{vp_str}({theme_str})"
    else:
        suffix = vp_str or theme_str

    body = f"{anchor} · {suffix}" if suffix else anchor
    return prefix + body


def group_human_gates_for_display(gates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将同一规则下的连续多角色签发项按组聚合，避免在报告表格中重复三遍相同的制度长文。"""
    groups: list[dict[str, Any]] = []
    for g in gates or []:
        key = (
            g.get("rule_id") or "",
            g.get("title") or "",
            g.get("status") or "",
            g.get("reviewer") or "",
            g.get("decided_at") or "",
        )
        if groups and groups[-1]["_key"] == key:
            grp = groups[-1]
            grp["items"].append(g)
            grp["gate_ids"].append(str(g.get("gate_id") or ""))
            grp["roles"].append(str(g.get("role") or ""))
        else:
            groups.append(
                {
                    "_key": key,
                    "rule_id": g.get("rule_id") or "",
                    "title": g.get("title") or "",
                    "status": g.get("status") or "",
                    "reviewer": g.get("reviewer"),
                    "decided_at": g.get("decided_at"),
                    "items": [g],
                    "gate_ids": [str(g.get("gate_id") or "")],
                    "roles": [str(g.get("role") or "")],
                }
            )
    for grp in groups:
        gids = [x for x in grp["gate_ids"] if x]
        grp["gate_id_label"] = f"{gids[0]}~{gids[-1]}" if len(gids) > 1 else (gids[0] if gids else "—")
        grp["role_label"] = " / ".join(x for x in grp["roles"] if x) or "—"
        grp.pop("_key", None)
    return groups


def build_brief_digest(report_dict: dict[str, Any]) -> dict[str, Any]:
    """提炼面向作者、美编直接转发的一页式极简修改单数据（合并同组件版式告警，去重发前核验清单）。"""
    triage = build_triage_summary(report_dict)
    enriched = triage["enriched_issues"]
    content_items: list[dict[str, Any]] = []
    raw_layout: list[dict[str, Any]] = []

    for item in enriched:
        if item["triage"]["priority"] not in ("P0", "P1", "P2"):
            continue
        if item["triage"]["domain"] == "layout_visual":
            raw_layout.append(item)
        else:
            content_items.append(item)

    # 同一文字块同时触发“横向溢出”与“文本被裁剪”时合并为1条版式修改项，避免给美编发多张重复截图
    layout_items: list[dict[str, Any]] = []
    by_quote: dict[str, dict[str, Any]] = {}
    for item in raw_layout:
        q = str((item.get("location") or {}).get("quote") or "").strip()
        cat = item.get("category") or ""
        if len(q) >= 6 and cat in ("horizontal_overflows", "clipped_text"):
            if q in by_quote:
                existing = by_quote[q]
                r1 = compact_reason_only(existing.get("title"), existing.get("reason"))
                r2 = compact_reason_only(item.get("title"), item.get("reason"))
                merged_r = "；".join(x.rstrip("。") for x in (r1, r2) if x)
                if existing.get("title") != item.get("title"):
                    existing["title"] = f"{existing['title']}与{item['title']}"
                if merged_r:
                    existing["reason"] = merged_r
                existing["suggestion"] = "放宽容器自适应高度并收敛横向宽度，避免文字被裁切或溢出底卡。"
                for loc in [item.get("location"), *(item.get("related_locations") or [])]:
                    if loc and loc not in existing["related_locations"]:
                        existing["related_locations"].append(loc)
                continue
            cloned = {**item, "related_locations": list(item.get("related_locations") or [])}
            by_quote[q] = cloned
            layout_items.append(cloned)
        else:
            layout_items.append(item)

    checks: list[str] = []
    has_miniprogram = any(i.get("category") == "miniprogram_code_detected" for i in enriched)
    if has_miniprogram:
        checks.append("微信真机长按识别小程序码（太阳码），确认活动已开放且报名时段、附件限制与正文一致。")
    missing_author = any(i.get("category") == "author" for i in enriched)
    if missing_author:
        checks.append("按账号发布惯例在微信公众平台后台补填作者栏，并确认原创/素材授权状态。")
    for u in report_dict.get("unverified") or []:
        if not u.get("required"):
            continue
        r_txt = str(u.get("reason") or "").strip()
        if not r_txt or "太阳码" in r_txt or "复杂背景" in r_txt or "尚未逐条核验" in r_txt:
            continue
        if len(checks) < 4 and r_txt not in checks:
            checks.append(r_txt.rstrip("。") + "。")

    gate_groups = group_human_gates_for_display(report_dict.get("human_gates") or [])
    req_groups = [g for g in gate_groups if any(it.get("required", True) for it in g["items"])]
    if req_groups:
        roles_chain = req_groups[-1]["role_label"].replace(" / ", " → ")
        checks.append(f"改稿定版后履行审校签发流程（{roles_chain}）。")

    ctx_info = report_dict.get("content_context") or {}
    lyrical_cnt = int(ctx_info.get("lyrical_block_count") or 0)
    tone_note = (
        f"开篇/过渡共{lyrical_cnt}行抒情短句语感自然，按“可改可不改坚决不改”保留原貌；以下仅列需处理的实质事项。"
        if lyrical_cnt > 0
        else "遵循三审三校“错必改、可改可不改不改”原则，以下仅列发前需处理的实质事项。"
    )

    return {
        "triage": triage,
        "content_items": content_items,
        "layout_items": layout_items,
        "pre_publish_checks": checks[:4],
        "tone_note": tone_note,
    }


def issue_priority(issue: dict[str, Any]) -> str:
    sev = str(issue.get("severity") or "info").lower()
    return SEVERITY_TO_PRIORITY.get(sev, "Info")


def issue_scope(issue: dict[str, Any]) -> str:
    """区分单稿修改、账号模板级优化与投稿来稿参考。"""
    ev = issue.get("evidence") or {}
    boundary = ev.get("editorial_boundary") or ""
    zone = ev.get("context_zone") or ""
    if boundary == "account_template_level" or zone in ("account_template_footer", "account_template_chrome"):
        return "template_level"
    if zone == "contributed_entry" and boundary in ("respect_contributor_voice", "cross_org_contributor_reference"):
        return "contributor_voice"
    return "article_edit"


def issue_owner_role(issue: dict[str, Any]) -> str:
    """按问题性质分流到团学编辑部对应角色。"""
    dim = str(issue.get("dimension") or "")
    cat = str(issue.get("category") or "")
    sev = str(issue.get("severity") or "")
    if sev == "blocker" or dim == "compliance":
        return "主编 / 审核老师"
    if cat.startswith("reference_"):
        return "主编 / 审核老师"
    if dim == "layout_visual":
        if cat in ("miniprogram_code_detected", "qr_decoded", "embedded_media_widgets"):
            return "运营 / 发布"
        return "美编 / 排版"
    if dim == "release_readiness":
        if cat in (
            "title",
            "digest",
            "unresolved_choice_placeholder",
            "residual_template_brackets",
            "placeholder",
        ):
            return "文案 / 采编"
        if cat in ("copyright_notice_text", "footer_credits"):
            return "主编 / 审核老师"
        return "运营 / 发布"
    return "文案 / 采编"


def enrich_issue_triage(issue: dict[str, Any]) -> dict[str, Any]:
    """返回附带统一优先级、中文分类与责任角色的视图字典（不破坏原数据契约）。"""
    prio = issue_priority(issue)
    pmeta = PRIORITY_META[prio]
    dim = str(issue.get("dimension") or "language")
    cat = str(issue.get("category") or "")
    scope = issue_scope(issue)
    scope_label = {
        "template_level": "账号模板级（改一次惠及后续推文）",
        "contributor_voice": "来稿/投稿参考（尊重作者原貌）",
        "article_edit": "本篇正文/版面改动",
    }[scope]
    return {
        **issue,
        "triage": {
            "priority": prio,
            "priority_label": pmeta["label"],
            "priority_short": pmeta["short_label"],
            "urgency": pmeta["urgency"],
            "domain": dim,
            "domain_label": domain_label(dim),
            "category_label": category_label(cat),
            "owner_role": issue_owner_role(issue),
            "scope": scope,
            "scope_label": scope_label,
        },
    }


def build_triage_summary(report_dict: dict[str, Any]) -> dict[str, Any]:
    """汇总整篇稿件的「轻重缓急 × 种类 × 角色 × 作用域」结构化看板数据。"""
    raw_issues = report_dict.get("issues") or []
    enriched = [enrich_issue_triage(i) for i in raw_issues]

    priority_counts = Counter(i["triage"]["priority"] for i in enriched)
    domain_counts = Counter(i["triage"]["domain"] for i in enriched)
    owner_counts = Counter(i["triage"]["owner_role"] for i in enriched)
    scope_counts = Counter(i["triage"]["scope"] for i in enriched)

    # 二维矩阵：五大审校域 × 五级轻重缓急
    matrix: list[dict[str, Any]] = []
    for dom in DOMAIN_ORDER:
        row_counts = {p: 0 for p in PRIORITY_ORDER}
        for i in enriched:
            if i["triage"]["domain"] == dom:
                row_counts[i["triage"]["priority"]] += 1
        matrix.append(
            {
                "domain": dom,
                "label": DOMAIN_META[dom]["label"],
                "standard_ref": DOMAIN_META[dom]["standard_ref"],
                "counts": row_counts,
                "total": sum(row_counts.values()),
            }
        )

    # 按处置角色拆解 P0/P1/P2/P3 任务量
    owner_breakdown: list[dict[str, Any]] = []
    for role in OWNER_ROLES:
        role_items = [i for i in enriched if i["triage"]["owner_role"] == role]
        rc = Counter(i["triage"]["priority"] for i in role_items)
        owner_breakdown.append(
            {
                "role": role,
                "total": len(role_items),
                "actionable": rc["P0"] + rc["P1"] + rc["P2"],
                "counts": {p: rc[p] for p in PRIORITY_ORDER},
            }
        )

    # 聚合 P3 择机优化：拆分单篇润色与模板级/来稿级，避免低优先级项刷屏
    p3_article: dict[str, list[dict[str, Any]]] = {}
    p3_template: dict[str, list[dict[str, Any]]] = {}
    p3_contributor: dict[str, list[dict[str, Any]]] = {}
    for item in enriched:
        if item["triage"]["priority"] != "P3":
            continue
        key = item["triage"]["category_label"]
        sc = item["triage"]["scope"]
        if sc == "template_level":
            p3_template.setdefault(key, []).append(item)
        elif sc == "contributor_voice":
            p3_contributor.setdefault(key, []).append(item)
        else:
            p3_article.setdefault(key, []).append(item)

    return {
        "enriched_issues": enriched,
        "priority_counts": {p: priority_counts[p] for p in PRIORITY_ORDER},
        "domain_counts": {d: domain_counts[d] for d in DOMAIN_ORDER},
        "owner_counts": {r: owner_counts[r] for r in OWNER_ROLES},
        "scope_counts": {
            "article_edit": scope_counts["article_edit"],
            "template_level": scope_counts["template_level"],
            "contributor_voice": scope_counts["contributor_voice"],
        },
        "matrix": matrix,
        "owner_breakdown": owner_breakdown,
        "p3_groups": {
            "article_edit": p3_article,
            "template_level": p3_template,
            "contributor_voice": p3_contributor,
        },
    }
