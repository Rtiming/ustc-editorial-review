import re

from .base import make_issue, registry

# 在原字符串上留等长空位，保留 Unicode 偏移，网址及代码中的符号不参与统计。
PROTECTED = re.compile(r"https?://[^\s，。；！？<>]+|" + chr(96) + r"[^" + chr(96) + r"\n]*" + chr(96))
HAN = r"\u3400-\u9fff"


def editable_blocks(ctx):
    for b in ctx.doc.blocks:
        if b.role not in ("code", "quote") and not b.extra.get("is_code"):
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
截止目前/截至目前 布署/部署 帐号/账号 按装/安装 即然/既然 再接再励/再接再厉 一如即往/一如既往 甘败下风/甘拜下风
名符其实/名副其实 变本加利/变本加厉 报消/报销 喧讲/宣讲 志原者/志愿者 连续多年蝉联/多年蝉联
迫不急待/迫不及待 不径而走/不胫而走 受益非浅/受益匪浅 既往不究/既往不咎 走头无路/走投无路
一愁莫展/一筹莫展 义不容词/义不容辞 出类拔粹/出类拔萃 按步就班/按部就班 相辅相承/相辅相成
一鼓足气/一鼓作气 融汇贯通/融会贯通 责无旁代/责无旁贷 穿流不息/川流不息 纷至踏来/纷至沓来
不言而预/不言而喻 掩旗息鼓/偃旗息鼓 一脉相成/一脉相承 全神灌注/全神贯注 精神焕散/精神涣散
金榜提名/金榜题名 震聋发聩/振聋发聩 以身做则/以身作则 默守成规/墨守成规 谈笑风声/谈笑风生
礼上往来/礼尚往来 发言踊越/发言踊跃 循序渐近/循序渐进 如火如茶/如火如荼 络绎不决/络绎不绝
登陆系统/登录系统 登陆账号/登录账号 招生启示/招生启事 招领启示/招领启事 渡过假期/度过假期 度过难关/渡过难关
""".split()
)
TYPOS = re.compile("|".join(map(re.escape, TYPO_PAIRS)))


@registry.register("offline.text.typos_and_punctuation")
def typos(ctx, r):
    out = [
        emit(ctx, r, b, m, "word_usage", "核对词形或搭配", TYPO_PAIRS[m[0]])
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
