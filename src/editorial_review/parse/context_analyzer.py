"""稿件内容语境与区块来源归属分析器。

解决“脱离体裁与来稿语境、一刀切机械套规则”的问题：
- 识别稿件整体创作/来源形态（本号自采自写、单篇投稿/来稿、多人投稿/候选人风采汇编、授权转载、正式通知）；
- 将正文块切分为编者语境（editorial_frame）、来稿/投稿区块（contributed_entry，附具体投稿人/候选人标签）
  与账号固定页尾模版（account_template_footer）；
- 标注块内直接引语与书名号区间（quoted_spans），供下游检查器区分“硬红线/硬错”与“须尊重来稿原貌的文风建议”。
"""

from __future__ import annotations

import re
from typing import Any

from ..models import ContentBlock, NormalizedDocument

VALID_AUTHORSHIP_MODES = (
    "auto",
    "staff_original",
    "contributed_submission",
    "multi_contributor_compilation",
    "authorized_reprint",
    "official_notice",
)

AUTHORSHIP_LABELS = {
    "staff_original": "本号自采自写",
    "contributed_submission": "单篇投稿/外部供稿",
    "multi_contributor_compilation": "多人投稿/候选人风采汇编",
    "authorized_reprint": "授权转载",
    "official_notice": "正式通知/公示",
}

_KNOWN_ACCOUNTS = {
    "青春科大": "org_ustc_qckd",
    "zgkdtw": "org_ustc_qckd",
    "中国科大研究生支教团": "org_ustc_yzjt",
    "中国科学技术大学研究生支教团": "org_ustc_yzjt",
    "中科大研支团": "org_ustc_yzjt",
    "中国科学技术大学学生会": "org_ustc_xsh",
    "中国科大学生会": "org_ustc_xsh",
    "ustcstunion": "org_ustc_xsh",
    "中国科学技术大学校学生社团管理指导委员会": "org_ustc_stgzw",
    "中国科学技术大学学生社团管指委": "org_ustc_stgzw",
    "中国科大学生社团管指委": "org_ustc_stgzw",
    "校学生社团管理指导委员会": "org_ustc_stgzw",
}
_KNOWN_ACCOUNTS_LOWER = {k.lower(): v for k, v in _KNOWN_ACCOUNTS.items()}

_SHOWCASE_CATEGORIES = {
    "爱国荣校",
    "学习科研",
    "创新创业",
    "社会实践",
    "志愿服务",
    "自强奋斗",
    "文学艺术",
    "体育拓展",
    "精神文明建设",
    "其他",
}

_FOOTER_START_RE = re.compile(
    r"由于微信修改了推送规则|加为[“\"']?星标[”\"']?|不错过每条|"
    r"^\s*[-—–]{1,3}\s*[\u3400-\u9fff]{3,24}(?:中心|团委|协会|支教团|新媒体)\s*[-—–]{1,3}\s*$|"
    r"^\s*(?:编辑|校对|校审|审校|审阅|终审|初审|复审|审核|责编|责任编辑|文案|图文|文字|图片|摄影|排版|美编|制图|声明)\s*[｜|:：丨]|"
    r"文章部分图文版权归|如.{0,4}侵权.{0,10}删除"
)

_REPRINT_RE = re.compile(
    r"(?:本文)?转载自|本文转自|经授权转载|^\s*原题[：:]|^\s*来源\s*[｜|:：丨]\s*(?!本号|青春科大|中国科大)"
)

_SUBMISSION_RE = re.compile(
    r"^\s*(?:供稿|投稿|来稿|撰稿|通讯员|特约撰稿)\s*[｜|:：丨]|"
    r"本文(?:为|系|属)(?:读者|学生|学院|院系|团支部|支教队)?(?:投稿|来稿|供稿)|"
    r"欢迎(?:踊跃)?投稿"
)

_EDITOR_NOTE_RE = re.compile(r"^\s*(?:编者按|按语|编前语|导语)\s*[｜|:：丨]?")
_NAME_TOKEN_RE = re.compile(r"^[\u3400-\u9fff]{2,4}$")
_EXPLICIT_ENTRY_RE = re.compile(
    r"^\s*(?:投稿人|供稿人|作者|候选人|分享人|受访者|讲述人|文)\s*[｜|:：丨]\s*([\u3400-\u9fffA-Za-z0-9·]{2,16})\s*$"
)
_QUOTED_SPAN_RE = re.compile(r"《[^《》\n]{1,60}》|“[^“”\n]{1,120}”|「[^「」\n]{1,120}」")
_CLAUSE_HEAD_RE = re.compile(
    r"^\s*(?:[0-9]{1,2}\s*[.、．）)]|[一二三四五六七八九十]+[、.．）)]|[（(][0-9一二三四五六七八九十]+[)）]|"
    r"(?:PART|Part|Section)\s*\d+|"
    r"(?:时间|日期|地点|对象|主办|承办|协办|报名|方式|联系|咨询|邮箱|附件|要求|赛道|奖项|规则|须知|说明|提示|注意)\s*[：:｜|])"
)
_VERSE_END_RE = re.compile(r"[，。！？；……~～—”」》]$")


def _detect_lyrical_blocks(blocks: list[ContentBlock], footer_start: int) -> list[str]:
    """识别新媒体导语、过渡段或结语中的散文诗式分行短句簇（保护修辞省主语与抒情语感，避免机械判病句）。"""
    non_empty: list[tuple[int, ContentBlock, str]] = []
    for idx in range(min(footer_start, len(blocks))):
        b = blocks[idx]
        txt = (b.text or "").strip()
        if not txt or b.role in ("code", "footer", "caption") or b.extra.get("is_code"):
            continue
        non_empty.append((idx, b, txt))

    def is_verse_line(b: ContentBlock, txt: str) -> bool:
        if b.role in ("heading", "subheading") or b.in_svg_foreign_object or "\n" in txt:
            return False
        n = len(txt)
        if n < 3 or n > 28:
            return False
        if _CLAUSE_HEAD_RE.match(txt) or txt.isdigit():
            return False
        # 无标点的极短词组通常是章节小标题（如“活动简介”“传统纸笔”），不归入散文诗短句
        if n <= 6 and not _VERSE_END_RE.search(txt):
            return False
        return True

    lyrical_ids: list[str] = []
    cluster: list[tuple[int, ContentBlock, str]] = []

    def flush_cluster() -> None:
        if len(cluster) >= 3 and sum(1 for _, _, t in cluster if _VERSE_END_RE.search(t)) >= 2:
            for _, blk, _ in cluster:
                blk.extra["rhetorical_register"] = "lyrical"
                lyrical_ids.append(blk.block_id)
        cluster.clear()

    for idx, b, txt in non_empty:
        if is_verse_line(b, txt) and (not cluster or idx - cluster[-1][0] <= 2):
            cluster.append((idx, b, txt))
        else:
            flush_cluster()
            if is_verse_line(b, txt):
                cluster.append((idx, b, txt))
    flush_cluster()
    return lyrical_ids


def infer_publishing_org(doc: NormalizedDocument) -> str | None:
    for candidate in (doc.metadata.account_name, doc.metadata.account_alias):
        cleaned = (candidate or "").strip()
        if not cleaned:
            continue
        if cleaned in _KNOWN_ACCOUNTS:
            return _KNOWN_ACCOUNTS[cleaned]
        lowered = cleaned.lower()
        if lowered in _KNOWN_ACCOUNTS_LOWER:
            return _KNOWN_ACCOUNTS_LOWER[lowered]
    return None


def _quoted_spans(text: str) -> list[list[int]]:
    return [[m.start(), m.end()] for m in _QUOTED_SPAN_RE.finditer(text)]


def in_quoted_span(block: ContentBlock | None, span: list[int] | tuple[int, int] | None) -> bool:
    if block is None or not span or len(span) < 2:
        return False
    start, end = span[0], span[1]
    for q_start, q_end in block.extra.get("quoted_spans", []):
        if q_start <= start and end <= q_end:
            return True
    return False


def _find_footer_start_index(blocks: list[ContentBlock]) -> int:
    """定位文末账号固定模板（星标引导、中心落款、编校署名与免责声明）起始下标。"""
    n = len(blocks)
    if n == 0:
        return n
    scan_from = max(0, n - 16)
    footer_start = n
    for idx in range(scan_from, n):
        b = blocks[idx]
        text = b.text.strip()
        if b.role == "footer" or (text and _FOOTER_START_RE.search(text)):
            footer_start = idx
            break
    return footer_start


def _detect_contributor_entries(blocks: list[ContentBlock], footer_start: int) -> list[tuple[int, str]]:
    """识别多人风采/候选人/多篇来稿汇编中各条目的起始块与投稿人/候选人标签。"""
    entries: list[tuple[int, str]] = []
    non_empty = [(i, blocks[i].text.strip()) for i in range(footer_start) if blocks[i].text.strip()]

    # 模式A：卡片式候选人/人物简介（独立姓名块 + 紧跟类别块或“姓名，...”开篇简介）
    for pos, (blk_idx, text) in enumerate(non_empty):
        if not _NAME_TOKEN_RE.match(text) or text in _SHOWCASE_CATEGORIES or text in {"编者按", "投票规则", "联系方式"}:
            continue
        lookahead = non_empty[pos + 1 : pos + 4]
        if not lookahead:
            continue
        next_texts = [t for _, t in lookahead]
        has_category_next = next_texts[0] in _SHOWCASE_CATEGORIES
        has_bio_opening = any(t.startswith((text + "，", text + ",", text + "：", text + ":")) for t in next_texts)
        if has_category_next or has_bio_opening:
            entries.append((blk_idx, text))

    if len(entries) >= 2:
        return entries

    # 模式B：显式多人供稿/分篇署名头（文｜XXX、投稿人：XXX 等 >= 2 处）
    explicit: list[tuple[int, str]] = []
    for blk_idx, text in non_empty:
        m = _EXPLICIT_ENTRY_RE.match(text)
        if m:
            explicit.append((blk_idx, m.group(1).strip()))
    if len(explicit) >= 2:
        return explicit

    return []


def analyze_document_context(doc: NormalizedDocument, *, authorship_override: str | None = None) -> dict[str, Any]:
    """分析文档体裁、创作来源形态与块级归属，写入 doc.extra['content_context'] 及每块 extra。"""
    blocks = doc.blocks
    for b in blocks:
        b.extra["quoted_spans"] = _quoted_spans(b.text)

    footer_start = _find_footer_start_index(blocks)
    entries = _detect_contributor_entries(blocks, footer_start)
    full_text = doc.full_text
    title_and_head = doc.metadata.title + "\n" + "\n".join(b.text for b in blocks[:25])
    footer_credits = doc.metadata.footer_credits

    signals: list[str] = []
    # 1. 推断文章体裁与规范 document_kind
    if re.search(r"投票|候选人|最美|十佳|评选", title_and_head) and (len(entries) >= 2 or "公示" in full_text):
        article_genre = "voting_showcase"
        inferred_document_kind = "public_notice"
        signals.append("检出公开评选/投票公示及多候选人展示结构")
    elif re.search(r"关于.{2,40}的通知|公示期|现予以公示", title_and_head):
        article_genre = "public_notice"
        inferred_document_kind = "public_notice"
    elif re.search(r"招募|纳新|招新", doc.metadata.title):
        article_genre = "recruitment"
        inferred_document_kind = "recruitment"
    elif re.search(
        r"即将开启|即将开始|活动预告|讲座预告|赛事预告|征集开启|作品征集|等你参加|等你报名",
        title_and_head,
    ) or ("报名方式" in full_text and ("参赛须知" in full_text or "活动简介" in full_text)):
        article_genre = "event_preview"
        inferred_document_kind = "event_preview"
        signals.append("检出赛事/活动预告与报名征集结构")
    elif re.search(r"圆满落幕|圆满结束|顺利举行|成功举办|顺利开展", title_and_head):
        article_genre = "event_news"
        inferred_document_kind = "event_news"
    else:
        article_genre = "general"
        inferred_document_kind = "general"

    # 2. 推断创作/来稿形态（支持显式覆盖）
    override = (authorship_override or "").strip().lower()
    if override and override != "auto" and override in AUTHORSHIP_LABELS:
        authorship_mode = override
        signals.append(f"人工/调用方显式指定稿件来源形态：{AUTHORSHIP_LABELS[override]}")
    elif len(entries) >= 2:
        authorship_mode = "multi_contributor_compilation"
        signals.append(f"检出 {len(entries)} 组独立候选人/投稿人风采卡片")
    elif _REPRINT_RE.search(full_text) or any(k in footer_credits for k in ("转载", "来源")):
        authorship_mode = "authorized_reprint"
        signals.append("检出转载/外部来源标记")
    elif _SUBMISSION_RE.search(full_text) or any(k in footer_credits for k in ("供稿", "投稿", "来稿")):
        authorship_mode = "contributed_submission"
        signals.append("检出供稿/投稿/外部来稿署名特征")
    elif article_genre == "public_notice":
        authorship_mode = "official_notice"
        signals.append("检出正式通知/公示文体特征")
    else:
        authorship_mode = "staff_original"

    if footer_start < len(blocks):
        signals.append(f"文末第 {footer_start + 1}–{len(blocks)} 块为账号固定页尾/署名模版区")

    # 3. 逐块标注 provenance（editorial_frame | contributed_entry | account_template_footer）
    contributor_names: list[str] = []
    if entries:
        entry_starts = [idx for idx, _ in entries]
        contributor_names = [label for _, label in entries]
        first_entry = entry_starts[0]
        cur_label = ""
        entry_map = dict(entries)
        for idx, b in enumerate(blocks):
            if idx >= footer_start:
                b.extra["provenance"] = "account_template_footer"
                b.extra.pop("contributor_label", None)
            elif idx < first_entry:
                b.extra["provenance"] = "editorial_frame"
                b.extra.pop("contributor_label", None)
            else:
                if idx in entry_map:
                    cur_label = entry_map[idx]
                b.extra["provenance"] = "contributed_entry"
                b.extra["contributor_label"] = cur_label
    elif authorship_mode in ("contributed_submission", "authorized_reprint"):
        # 单篇投稿/转载：编者按归 editorial_frame，其余正文归 contributed_entry，尾栏归 account_template_footer
        label = (
            footer_credits.get("供稿")
            or footer_credits.get("投稿")
            or doc.metadata.author.strip()
            or ("转载原文" if authorship_mode == "authorized_reprint" else "外部来稿")
        )
        contributor_names = [label]
        for idx, b in enumerate(blocks):
            if idx >= footer_start:
                b.extra["provenance"] = "account_template_footer"
                b.extra.pop("contributor_label", None)
            elif idx < 4 and _EDITOR_NOTE_RE.match(b.text.strip()):
                b.extra["provenance"] = "editorial_frame"
                b.extra.pop("contributor_label", None)
            else:
                b.extra["provenance"] = "contributed_entry"
                b.extra["contributor_label"] = label
    else:
        for idx, b in enumerate(blocks):
            b.extra["provenance"] = "account_template_footer" if idx >= footer_start else "editorial_frame"
            b.extra.pop("contributor_label", None)

    lyrical_ids = _detect_lyrical_blocks(blocks, footer_start)
    if lyrical_ids:
        signals.append(f"检出 {len(lyrical_ids)} 处散文诗式分行抒情短句（按“可改可不改不改”保护修辞与语感）")

    zone_counts = {
        "editorial_frame": sum(1 for b in blocks if b.extra.get("provenance") == "editorial_frame"),
        "contributed_entry": sum(1 for b in blocks if b.extra.get("provenance") == "contributed_entry"),
        "account_template_footer": sum(1 for b in blocks if b.extra.get("provenance") == "account_template_footer"),
    }

    if authorship_mode == "multi_contributor_compilation":
        guidance = (
            f"多人投稿/候选人汇编（{len(entries)}组）：编者导语与规则严格核对；"
            "个人简介仅改红线与硬错，文风习惯尊重原貌。"
        )
    elif authorship_mode == "contributed_submission":
        guidance = "外部投稿：红线、错字与事实硬伤必改；个人文风与习惯表达尊重来稿原貌。"
    elif authorship_mode == "authorized_reprint":
        guidance = "授权转载：核查授权、来源与禁勾原创声明；正文不随意改写文风。"
    else:
        guidance = "本号自采自写：严查事实时间线、条款自洽与红线；导语结语的诗意修辞遵循“可改可不改坚决不改”，页尾模板问题单独归类。"

    context = {
        "authorship_mode": authorship_mode,
        "authorship_label": AUTHORSHIP_LABELS[authorship_mode],
        "article_genre": article_genre,
        "inferred_document_kind": inferred_document_kind,
        "publishing_account": doc.metadata.account_name or "",
        "inferred_org_profile": infer_publishing_org(doc),
        "entry_count": len(entries),
        "contributor_names": contributor_names[:40],
        "lyrical_block_count": len(lyrical_ids),
        "lyrical_block_ids": lyrical_ids[:40],
        "zone_counts": zone_counts,
        "signals": signals,
        "editorial_guidance": guidance,
    }
    doc.extra["content_context"] = context
    return context
