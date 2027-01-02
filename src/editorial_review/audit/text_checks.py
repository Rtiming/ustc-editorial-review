import re

from .base import make_issue, registry

# 在原字符串上留等长空位，保留 Unicode 偏移，网址及代码中的符号不参与统计。
PROTECTED = re.compile(r"https?://[^\s，。；！？<>]+|" + chr(96) + r"[^" + chr(96) + r"\n]*" + chr(96))
HAN = r"\u3400-\u9fff"


def editable_blocks(ctx, *, include_quotes: bool = True):
    # 微信与秀米排版常以 blockquote 作为重点摘录或导语卡片，默认纳入检查；
    # 引号内纯文风差异由 _calibrate_issue_for_context 依 quoted_spans 降级保护。
    skip_roles = ("code",) if include_quotes else ("code", "quote")
    for b in ctx.doc.blocks:
        if b.role not in skip_roles and not b.extra.get("is_code"):
            yield b, PROTECTED.sub(lambda m: " " * len(m[0]), b.text)


def emit(ctx, r, b, m, cat, title, after=None, **kwargs):
    return make_issue(
        ctx,
        r,
        cat,
        title,
        kwargs.pop("reason", title),
        kwargs.pop("suggestion", None) or (f"建议改为「{after}」" if after is not None else "结合上下文核对此处"),
        block=b,
        span=m.span(),
        before=m[0],
        after=after,
        severity=kwargs.pop("severity", "minor"),
        **kwargs,
    )


@registry.register("offline.text.punctuation_gbt15834")
def punctuation(ctx, r):
    out = []
    for b, t in editable_blocks(ctx):
        for m in re.finditer(r"(?<!\d)(?:[01]?\d|2[0-3])：[0-5]\d(?!\d)", t):
            out.append(emit(ctx, r, b, m, "time_colon", "时分之间使用半角冒号", m[0].replace("：", ":")))
        for m in re.finditer(r"[,;?!]", t):
            if re.search(f"[{HAN}]", t[max(0, m.start() - 1) : m.start()] + t[m.end() : m.end() + 1]):
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        m,
                        "halfwidth",
                        "中文语段混入半角标点",
                        m[0].translate(str.maketrans(",;?!", "，；？！")),
                    )
                )
        for m in re.finditer(
            r"(?<=[。，；！？])[ \t]+(?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff\d])[ \t]+(?=[。，；！？])|(?<=[\u3400-\u9fff]) +\d{4} +(?=级)",
            t,
        ):
            out.append(emit(ctx, r, b, m, "spacing", "核对中文语段多余空格", m[0].strip(), severity="suggestion"))
        for m in re.finditer(
            r"(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|(?:19|20)\d{2}年|(?:[01]?\d|2[0-3]):[0-5]\d)\s*——\s*"
            r"(?:(?:\d{4}年)?\d{1,2}月\d{1,2}日|(?:19|20)\d{2}年|(?:[01]?\d|2[0-3]):[0-5]\d)",
            t,
        ):
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "date_range_dash",
                    "起止时间连接号误用破折号",
                    re.sub(r"\s*——\s*", "—", m[0]),
                    severity="minor",
                    reason="按 GB/T 15834—2011 规定，连接起止日期、年份或时刻应使用一字线连接号「—」（或浪纹线「～」、汉字「至」），不应使用二字线破折号「——」",
                )
            )
        for m in re.finditer(
            r"(?<![\w.-])\d+-\d+(?=位|人|票|名|天|年)|(?<![\d-])(?:19|20)\d\d-(?:19|20)\d\d(?![\d-])|(?<=[\u3400-\u9fff])\d+-\d+(?=[位人票名天])",
            t,
        ):
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "range",
                    "统一数值范围连接符",
                    m[0].replace("-", "至"),
                    severity="suggestion",
                )
            )
        stack = []
        pairs = dict(zip("（(《“‘【", "）)》”’】"))
        for m in re.finditer(r"[（(《“‘【）)》”’】]", t):
            if m[0] in pairs:
                stack.append(m)
            elif stack and pairs[stack[-1][0]] == m[0]:
                stack.pop()
            else:
                out.append(emit(ctx, r, b, m, "unpaired", "缺少对应的起始符号"))
        out.extend(emit(ctx, r, b, m, "unpaired", "缺少对应的闭合符号") for m in stack)
        m = re.match(r"[，。；！？、]", t.lstrip()) if t == t.lstrip() else None
        if m:
            out.append(emit(ctx, r, b, m, "leading", "段首孤立标点"))
        if b.html_snippet and "<span" in b.html_snippet.lower():
            from bs4 import BeautifulSoup

            fragment = BeautifulSoup(b.html_snippet, "html.parser")
            for node in fragment.select("span"):
                value = node.get_text()
                if value and value[0] in "，。；！？、" and t.count(value) == 1:
                    start = t.index(value)
                    if start and (
                        t[start - 1].isspace() or node.get("style", "").replace(" ", "").startswith("display:block")
                    ):
                        out.append(
                            make_issue(
                                ctx,
                                r,
                                "leading",
                                "独立片段以标点开头",
                                "该片段与前文有分隔",
                                "核对标点与前文的连接位置",
                                block=b,
                                span=(start, start + 1),
                                severity="minor",
                            )
                        )
    return out, []


@registry.register("offline.text.numbers_and_units_gbt15835")
def numbers(ctx, r):
    out = []
    for b, t in editable_blocks(ctx):
        for pattern, repl in [
            (r"(?<![A-Za-z0-9])(\d+)[wW](?=字|人|次|元)", r"\1万"),
            (r"(?<![A-Za-z0-9])(\d+)k(?![a-zA-Z\d])", r"\1千"),
            (r"(?<=\d)ml\b|(?<=\d)ml(?=[\u3400-\u9fff])", "mL"),
            (r"(?<=\d)KG(?![a-zA-Z])", "kg"),
            (r"(?<=\d)KM(?![a-zA-Z])", "km"),
            (r"(?<![a-zA-Z0-9_])id(?![a-zA-Z0-9_])", "ID"),
        ]:
            for m in re.finditer(pattern, t):
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        m,
                        "units",
                        "统一数字、单位或缩写写法",
                        m.expand(repl),
                        severity="suggestion",
                    )
                )
        if "%" in ctx.doc.full_text or "％" in ctx.doc.full_text:
            for m in re.finditer(r"(?<![\d/])\d+/\d+(?![/\d])", t):
                out.append(emit(ctx, r, b, m, "ratio", "核对同篇分数与百分比的统计口径", severity="suggestion"))
    return out, []


TYPO_PAIRS = dict(
    pair.split("/")
    for pair in """
截止目前/截至目前 截止到目前/截至目前 布署/部署 帐号/账号 按装/安装 即然/既然 再接再励/再接再厉 一如即往/一如既往 甘败下风/甘拜下风
名符其实/名副其实 变本加利/变本加厉 报消/报销 喧讲/宣讲 志原者/志愿者 连续多年蝉联/多年蝉联
迫不急待/迫不及待 不径而走/不胫而走 受益非浅/受益匪浅 既往不究/既往不咎 走头无路/走投无路
一愁莫展/一筹莫展 义不容词/义不容辞 出类拔粹/出类拔萃 按步就班/按部就班 相辅相承/相辅相成
一鼓足气/一鼓作气 融汇贯通/融会贯通 责无旁代/责无旁贷 穿流不息/川流不息 纷至踏来/纷至沓来
不言而预/不言而喻 掩旗息鼓/偃旗息鼓 一脉相成/一脉相承 全神灌注/全神贯注 精神焕散/精神涣散
金榜提名/金榜题名 震聋发聩/振聋发聩 以身做则/以身作则 默守成规/墨守成规 谈笑风声/谈笑风生
礼上往来/礼尚往来 发言踊越/发言踊跃 循序渐近/循序渐进 如火如茶/如火如荼 络绎不决/络绎不绝
登陆系统/登录系统 登陆账号/登录账号 招生启示/招生启事 招领启示/招领启事 渡过假期/度过假期 度过难关/渡过难关
伸手指尖/伸出指尖 首当其中/首当其冲 必竟/毕竟 既使/即使 坐无虚席/座无虚席 热泪盈框/热泪盈眶
耳濡目燃/耳濡目染 集思广议/集思广益 精益求经/精益求精 新火相传/薪火相传 莘莘学子们/莘莘学子
众多莘莘学子/莘莘学子 凯旋归来/凯旋 切忌不要/切忌 切忌不可/切忌 避免不再/避免再 防止不再/防止再
无时无刻都在/无时无刻不在 美仑美奂/美轮美奂 实事求事/实事求是 世外桃园/世外桃源 言简意骇/言简意赅
挺而走险/铤而走险 眼花潦乱/眼花缭乱 相得益张/相得益彰 声情并貌/声情并茂 按奈不住/按捺不住
换然一新/焕然一新 脱影而出/脱颖而出 烩炙人口/脍炙人口 沧海一栗/沧海一粟 呕心历血/呕心沥血
不屈不绕/不屈不挠 浅移默化/潜移默化 厉精图治/励精图治 如雷灌耳/如雷贯耳 一促而就/一蹴而就
相形见拙/相形见绌 不可思义/不可思议 莫明其妙/莫名其妙 悬梁刺骨/悬梁刺股
""".split()
)
TYPOS = re.compile("|".join(map(re.escape, TYPO_PAIRS)))


@registry.register("offline.text.typos_and_punctuation")
def typos(ctx, r):
    out = [
        emit(
            ctx,
            r,
            b,
            m,
            "word_usage",
            "核对词形或搭配",
            TYPO_PAIRS[m[0]],
            reason=f"「{m[0]}」疑似错别字或词语搭配不当，规范写法为「{TYPO_PAIRS[m[0]]}」",
        )
        for b, t in editable_blocks(ctx)
        for m in TYPOS.finditer(t)
    ]
    # 旧包的一条综合规则包含标点和数字；新包有独立条目时避免重复归因。
    refs = {x.check_ref for x in ctx.rule_bundle.rules}
    for ref, fn in [
        ("offline.text.punctuation_gbt15834", punctuation),
        ("offline.text.numbers_and_units_gbt15835", numbers),
    ]:
        if ref not in refs:
            out.extend(fn(ctx, r)[0])
    return out, []


@registry.register("offline.text.journal_and_citation_style")
def journal(ctx, r):
    items = []
    for b, t in editable_blocks(ctx):
        for m in re.finditer(r"(?<![A-Za-z])(?:Nature|Science|Advanced Materials|JACS|人民日报)(?![A-Za-z])", t):
            quoted = t[max(0, m.start() - 1) : m.start()] == "《" and t[m.end() : m.end() + 1] == "》"
            items.append((b, m, quoted))
    if not any(q for _, _, q in items):
        return [], []
    return [
        emit(
            ctx,
            r,
            b,
            m,
            "publication_style",
            "统一刊名书名号体例",
            "《" + m[0] + "》",
            severity="suggestion",
        )
        for b, m, q in items
        if not q
    ], []


@registry.register("offline.text.readability_and_length")
def readability(ctx, r):
    out = []
    for b, t in editable_blocks(ctx):
        if len(t) > r.params.get("max_paragraph_length", 270):
            out.append(
                make_issue(
                    ctx,
                    r,
                    "long_paragraph",
                    "手机阅读段落偏长",
                    f"本段 {len(t)} 字符",
                    "在论点或场景切换处分段",
                    block=b,
                    severity="suggestion",
                )
            )
        for m in re.finditer(r"的\s+的|对候选人[^。；，]{0,12}对候选人|不错过每条|由于微信修改了推送规则|班级班长", t):
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "wordiness",
                    "核对重复措辞或推送承诺",
                    severity="suggestion",
                    confidence="medium",
                )
            )
    return out, []


_ANON_SPEAKER = (
    r"(?:一位|一名|某位|不少|许多|多位|有)"
    r"[^，。！？\n]{0,16}"
    r"(?:同学|学生|老师|教师|观众|市民|志愿者|参与者|成员|队员|代表|家长|校友|听众)"
)
_SPEECH_VERB = r"(?:这样说道|这样说|说道|说|表示|感慨|感叹|坦言|回忆|分享|提到|介绍|告诉记者)"
_POST_ANON_QUOTE_RE = re.compile(
    rf"[“「]([^”」\n]{{6,180}})[”」]\s*[^。！？\n]{{0,12}}{_ANON_SPEAKER}[^。！？\n]{{0,10}}{_SPEECH_VERB}[。！？]?"
)
_PRE_ANON_QUOTE_RE = re.compile(
    rf"{_ANON_SPEAKER}[^，。！？\n]{{0,10}}{_SPEECH_VERB}[：:，,]\s*[“「]([^”」\n]{{6,180}})[”」]"
)

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_ENUM_LIST_RE = re.compile(
    r"(?:共|共计|一共)?(?:带来|设有|包含|涵盖|开展|评选|入选|设置|展出|推出|安排|举办|分为|开设|精选|囊括)(?:了)?"
    r"([二两三四五六七八九十\d]{1,3})(?:个|项|大|类|场|位|名|处|支|款|组|门)[^：:。\n]{0,16}[：:]([^。\n；;]+)"
)


def _parse_cn_int(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        val = int(token)
        return val if 2 <= val <= 30 else None
    if token in _CN_DIGITS:
        val = _CN_DIGITS[token]
        return val if val >= 2 else None
    if token == "十":
        return 10
    if token.startswith("十") and len(token) == 2 and token[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[token[1]]
    if token.endswith("十") and len(token) == 2 and token[0] in _CN_DIGITS:
        return _CN_DIGITS[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in _CN_DIGITS and token[2] in _CN_DIGITS:
        return _CN_DIGITS[token[0]] * 10 + _CN_DIGITS[token[2]]
    return None


def _split_top_level_items(text: str) -> list[str]:
    """按顶层顿号拆分列举项，忽略括号、书名号或引号内部的顿号。"""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    openers = "（(《“‘「【"
    closers = "）)》”’」】"
    for ch in text:
        if ch in openers:
            depth += 1
            buf.append(ch)
        elif ch in closers:
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "、" and depth == 0:
            piece = "".join(buf).strip()
            if piece:
                items.append(piece)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _quote_ai_signals(inner: str, is_blockquote: bool) -> list[str]:
    signals: list[str] = []
    if re.search(r"不仅[^，。！？]{2,20}[，,]?\s*更", inner):
        signals.append("含“不仅……更……”排比金句结构")
    if re.search(r"不只是?[^，。！？]{2,20}[，,]?\s*(?:更是|也是|而是)", inner):
        signals.append("含“不只是……更是……”书面递进套式")
    if re.search(r"不再是[^，。！？]{2,20}[，,]?\s*而是", inner):
        signals.append("含“不再是……而是……”书面转折套式")
    if re.search(r"([\u3400-\u9fff]{2})\s*[，,、]\s*[\u3400-\u9fff]{2}\1", inner):
        signals.append("含对仗重复短语（疑似书面润色或AI生成口吻）")
    if re.search(r"从[^，。！？]{2,12}到[^，。！？]{2,12}", inner):
        signals.append("含“从……到……”概括式口吻")
    if is_blockquote:
        signals.append("以引用卡片(blockquote)突出展示")
    return signals


def find_anonymous_direct_quotes(blocks) -> list[dict]:
    """扫描匿名或泛称人物的直接引语，供离线初筛与语义审校数据包复用。"""
    results: list[dict] = []
    for b in blocks:
        if b.role == "code" or b.extra.get("is_code") or not b.text:
            continue
        t = PROTECTED.sub(lambda m: " " * len(m[0]), b.text)
        seen_spans: list[tuple[int, int]] = []
        for pat in (_POST_ANON_QUOTE_RE, _PRE_ANON_QUOTE_RE):
            for m in pat.finditer(t):
                span = m.span()
                if any(not (span[1] <= a or span[0] >= c) for a, c in seen_spans):
                    continue
                seen_spans.append(span)
                inner = m.group(1).strip()
                results.append(
                    {
                        "block": b,
                        "match": m,
                        "span": span,
                        "matched": m.group(0),
                        "quote_inner": inner,
                        "is_blockquote": b.role == "quote",
                        "ai_signals": _quote_ai_signals(inner, b.role == "quote"),
                    }
                )
    return results


def find_enumerated_lists(blocks) -> list[dict]:
    """扫描“共带来N个项目：A、B、C”类列举，比对声称数量与实列项数。"""
    results: list[dict] = []
    for b in blocks:
        if b.role == "code" or b.extra.get("is_code") or not b.text:
            continue
        t = PROTECTED.sub(lambda m: " " * len(m[0]), b.text)
        for m in _ENUM_LIST_RE.finditer(t):
            claimed = _parse_cn_int(m.group(1))
            if claimed is None:
                continue
            tail = m.group(2).strip()
            # 含“等/等等/……”属于不完全列举，不按项数不符报错
            if re.search(r"(?:等等?|……|\.{3,}|余个|余项)$", tail):
                continue
            items = _split_top_level_items(tail)
            if len(items) < 2:
                continue
            effective_count = len(items)
            # 处理“A、B和C / A、B及C / A、B与C”末项连接词
            if effective_count == claimed - 1 and re.search(r"(?:以及|[和及与])", items[-1]):
                effective_count = claimed
            results.append(
                {
                    "block": b,
                    "match": m,
                    "span": m.span(),
                    "matched": m.group(0),
                    "claimed_count": claimed,
                    "actual_count": effective_count,
                    "items": items,
                    "is_mismatch": effective_count != claimed,
                }
            )
    return results


@registry.register("offline.text.direct_quote_and_prose")
def direct_quote_and_prose(ctx, r):
    out = []
    if r.params.get("check_anonymous_direct_quotes", True):
        for hit in find_anonymous_direct_quotes(ctx.doc.blocks):
            signals = hit["ai_signals"]
            b = hit["block"]
            m = hit["match"]
            if signals:
                title = "匿名直接引语疑似非真实原话（含书面/AI腔特征）"
                reason = (
                    f"检测到无具名人物的直接引语（{'；'.join(signals)}），"
                    "须核实是否为现场采访原话，并交叉验证引语中的事实前提与发言人身份是否成立"
                )
            else:
                title = "匿名直接引语须核实采访出处与事实前提"
                reason = (
                    "使用双引号直接引用未具名人物的发言，须确认确有现场原始记录且不存在事后概括套引号或事实前提矛盾"
                )
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "anonymous_direct_quote",
                    title,
                    severity="minor",
                    state="suspected",
                    confidence="high" if signals else "medium",
                    reason=reason,
                    suggestion=(
                        "核对原始采访记录并补充受访者基本身份（如年级/岗位）与事实前提；"
                        "若为事后概括、润色或AI生成金句，请删改或去引号改为客观间接叙述"
                    ),
                    evidence={
                        "anonymous_quote": True,
                        "is_blockquote": hit["is_blockquote"],
                        "ai_style_signals": signals,
                    },
                )
            )
    if r.params.get("check_enumerated_counts", True):
        for hit in find_enumerated_lists(ctx.doc.blocks):
            if not hit["is_mismatch"]:
                continue
            out.append(
                emit(
                    ctx,
                    r,
                    hit["block"],
                    hit["match"],
                    "enumerated_count_mismatch",
                    "声称数目与列举项数不一致",
                    severity="major",
                    reason=(
                        f"前文声称共 {hit['claimed_count']} 项，但冒号后按顿号实列 {hit['actual_count']} 项"
                        f"（{'、'.join(hit['items'][:10])}）"
                    ),
                    suggestion="核对实际项目清单，统一前文总数与冒号后列举项数",
                    evidence={
                        "claimed_count": hit["claimed_count"],
                        "actual_count": hit["actual_count"],
                        "items": hit["items"],
                    },
                )
            )
    return out, []
