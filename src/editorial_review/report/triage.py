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
    "title_mismatch": "标题与正文不一致",
    "semantic_review": "语义综合审校",
    # 语言与专名
    "school_name": "校名拼写错误",
    "school_alias": "校名简称不统一",
    "ustc_college_hierarchy": "并列学院括号套写/英才班层级",
    "ustc_entity_term": "校内院系/专名规范",
    "student_club_name": "学生社团注册全称",
    "org_term": "组织专名规范",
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
    "range": "数值范围连接符",
    "unpaired": "标点配对缺失",
    "leading": "段首孤立标点",
    "units": "数字与计量单位",
    "ratio": "比例与分数写法",
    "typo": "高频错别字",
    "word_usage": "词语搭配与语义重复",
    "collocation_error": "词语搭配与语病",
    "grammar_and_collocation": "语病与词语搭配",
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
    return category


def domain_label(dimension: str) -> str:
    return DOMAIN_META.get(dimension, {}).get("label", dimension)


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
