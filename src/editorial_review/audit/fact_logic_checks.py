import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ..models import IssueLocation
from .base import make_issue, pending, registry
from .text_checks import editable_blocks, emit

DATE = r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日"
WEEK = "一二三四五六日"


def publication_year(doc):
    dt = reference_date(doc)
    return dt.year if dt else None


def reference_date(doc) -> date | None:
    raw = doc.metadata.publish_time_iso or doc.metadata.create_time_iso or doc.metadata.server_time_iso
    if raw:
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return (stamp.astimezone(ZoneInfo("Asia/Shanghai")) if stamp.tzinfo else stamp).date()
        except ValueError:
            pass
    return None


_UPCOMING_BANNER_RE = re.compile(r"即将(?:开启|开始|启动|来袭|上线|拉开帷幕)|敬请期待")
_ENROLL_WINDOW_RE = re.compile(
    r"(?:报名|提交|征集|投稿|参与|收集)[^。！？\n]{0,28}?(?:时间|日期|期限)?(?:为|是|[：:])?\s*"
    + DATE
    + r"\s*(?:至|到|——?|~|～)\s*"
    + DATE
)


@registry.register("offline.date.weekday_consistency")
def dates(ctx, r):
    out, missing = [], []
    year = publication_year(ctx.doc)
    for b, t in editable_blocks(ctx):
        for m in re.finditer(DATE + r"\s*[（(]?\s*(?:星期|周)([一二三四五六日天])\s*[）)]?", t):
            if not (m[1] or year):
                missing.append(pending(r, f"「{m[0]}」缺少年份", "核对活动年份"))
                continue
            try:
                wd = WEEK[date(int(m[1] or year), int(m[2]), int(m[3])).weekday()]
            except ValueError:
                out.append(emit(ctx, r, b, m, "invalid_date", "不存在该日历日期", severity=r.severity))
                continue
            if wd != m[4].replace("天", "日"):
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        m,
                        "weekday",
                        "日期与星期不一致",
                        severity=r.severity,
                        suggestion=f"若活动日期无误，星期应为星期{wd}",
                    )
                )
        for m in re.finditer(DATE + r"\s*(?:至|到|——?|~|～)\s*" + DATE, t):
            y1, mo1, d1, y2, mo2, d2 = m.groups()
            if y1 or year:
                try:
                    start = date(int(y1 or year), int(mo1), int(d1))
                    end = date(int(y2 or y1 or year), int(mo2), int(d2))
                except ValueError:
                    continue
                if end < start and (y2 or mo1 == mo2):
                    out.append(emit(ctx, r, b, m, "date_order", "日期区间结束早于开始", severity="major"))
    ref_dt = reference_date(ctx.doc)
    if ref_dt:
        head_texts = [ctx.doc.metadata.title or ""] + [
            blk.text
            for blk in ctx.doc.blocks[:15]
            if blk.role in ("heading", "subheading", "svg_text") or blk.paragraph_index <= 3
        ]
        claims_upcoming = any(_UPCOMING_BANNER_RE.search(ht or "") for ht in head_texts)
        for b, t in editable_blocks(ctx):
            if b.extra.get("provenance") == "account_template_footer":
                continue
            for m in _ENROLL_WINDOW_RE.finditer(t):
                y1, mo1, d1, y2, mo2, d2 = m.groups()
                if not (y1 or y2):
                    continue
                try:
                    start = date(int(y1 or y2), int(mo1), int(d1))
                    end = date(int(y2 or y1), int(mo2), int(d2))
                except ValueError:
                    continue
                if end < start:
                    continue
                if claims_upcoming and end < ref_dt:
                    out.append(
                        emit(
                            ctx,
                            r,
                            b,
                            m,
                            "expired_activity_window",
                            "正文报名或征集截止日期早于当前稿件时间",
                            severity="major",
                            reason=f"稿件时间为 {ref_dt.isoformat()}，标题或首屏按预告发布，但此处截止日期（{end.isoformat()}）已过期",
                            suggestion="核对是否误留往期/旧草稿日期，并与报名后台实际排期同步更新",
                        )
                    )
                elif claims_upcoming and start < ref_dt <= end:
                    out.append(
                        emit(
                            ctx,
                            r,
                            b,
                            m,
                            "timeline_contradiction",
                            "标题或首屏称“即将开启”但正文起始日期已过",
                            severity="major",
                            reason=(
                                f"稿件时间为 {ref_dt.isoformat()}，标题或首屏写“即将开启/即将开始”，"
                                f"但此处起始日期为 {start.isoformat()}（已过去 {(ref_dt - start).days} 天，距 {end.isoformat()} 截止仅剩 {(end - ref_dt).days} 天）"
                            ),
                            suggestion="与后台实际开放时间对齐：若已开放则将标题/首屏“即将开启”改为“正在进行/征集开启”，若延期发稿则顺延起止日期",
                        )
                    )
    starts, ends = [], []
    for b, t in editable_blocks(ctx):
        for m in re.finditer(r"(开始|起始|截止|结束)(?:日期|时间)?[：:\s]*" + DATE, t):
            if m[2] or year:
                try:
                    value = date(int(m[2] or year), int(m[3]), int(m[4]))
                except ValueError:
                    continue
                (starts if m[1] in ("开始", "起始") else ends).append((value, b, m))
    if len(starts) == len(ends) == 1 and ends[0][0] < starts[0][0]:
        _, b, m = ends[0]
        out.append(emit(ctx, r, b, m, "date_order", "截止日期早于开始日期", severity="major"))
    return out, missing


@registry.register("offline.residue.placeholders_and_old_issue")
def residue(ctx, r):
    out = []
    for b, t in editable_blocks(ctx):
        for m in re.finditer(
            r"点击输入文字|请输入标题|\bTODO\b|(?<![A-Za-z])XXX(?![A-Za-z])|待补充|"
            r"(?:20\d\d年)?第\s*[〇○Xx?？]+\s*期|[Xx]{1,2}月[Xx]{1,2}日|"
            r"[【\[（(<]\s*(?:待定|待确认|待填|待补充|待核|待更新|暂定|此处填写|填写[^】\]）)>\s]{0,8}|时间|地点|嘉宾|主题|链接|二维码)\s*[】\]）)>]",
            t,
        ):
            out.append(emit(ctx, r, b, m, "placeholder", "疑似遗留编辑占位", severity="major"))
        # 检出方括号/圆括号内未定稿的多选占位符（如“第【三/四】期”、“【东区/中区】”），排除纯数字比值与 A/B 测试
        for m in re.finditer(
            r"[【\[]\s*([^/\s【】\[\]]{1,10})\s*/\s*([^/\s【】\[\]]{1,10})\s*[】\]]",
            t,
        ):
            left_opt, right_opt = m.group(1), m.group(2)
            if re.fullmatch(r"\d+", left_opt) and re.fullmatch(r"\d+", right_opt):
                continue
            if {left_opt.upper(), right_opt.upper()} == {"A", "B"} and "测试" in t[m.end() : m.end() + 6]:
                continue
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "unresolved_choice_placeholder",
                    "疑似未定稿多选占位符",
                    severity="major",
                    reason=f"出现未决选项占位「{m[0]}」，发布前须确定唯一正式表述并去除方括号",
                    suggestion="与活动主办方核对确认最终期次/选项并删除方括号与斜杠备选项",
                )
            )
        # 检出已填入期数但遗留模板方括号（如“【第三期】”）
        for m in re.finditer(r"[【\[]\s*第?[一二三四五六七八九十百\d]+期\s*[】\]]", t):
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "residual_template_brackets",
                    "期次外疑似残留模板方括号",
                    m[0][1:-1].strip(),
                    severity="minor",
                    reason=f"期次「{m[0]}」外保留【】括号，常见于模板填空后忘记删除占位括号",
                    suggestion=f"如非刻意装饰，建议去掉外侧括号改为「{m[0][1:-1].strip()}」并核对全文期次一致",
                )
            )
        m = re.fullmatch(r"\s*(20\d\d)年(?:度)?(?:活动模板|本期模板|第\s*期)\s*", t)
        if m and publication_year(ctx.doc) and int(m[1]) < publication_year(ctx.doc):
            out.append(emit(ctx, r, b, m, "stale_template", "疑似旧年模板", severity="minor"))

    # 同篇内部一致性核查：校区称谓（如“中区”与“中校区”混用）与时段连接符（如“10:30—12:00”与“10:30 ~ 12:00”混用）
    campus_pairs = [("中校区", "中区"), ("东校区", "东区"), ("西校区", "西区"), ("高新园区", "高新区")]
    for full_name, short_name in campus_pairs:
        full_hits = []
        short_hits = []
        for b, t in editable_blocks(ctx):
            for m in re.finditer(re.escape(full_name), t):
                full_hits.append((b, m))
            for m in re.finditer(rf"(?<!校){re.escape(short_name)}(?!校区)", t):
                short_hits.append((b, m))
        if full_hits and short_hits:
            b, m = short_hits[0]
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "campus_alias_inconsistency",
                    "同篇校区称谓不统一",
                    full_name,
                    severity="suggestion",
                    reason=f"同篇同时出现「{short_name}」与「{full_name}」两种校区称谓",
                    suggestion=f"建议全文统一校区称谓为「{full_name}」",
                )
            )
    time_seps: dict[str, list[tuple[object, re.Match]]] = {}
    for b, t in editable_blocks(ctx):
        for m in re.finditer(r"(?<!\d)([01]?\d|2[0-3]):[0-5]\d\s*([—–~～\-])\s*([01]?\d|2[0-3]):[0-5]\d(?!\d)", t):
            sep = m.group(2)
            time_seps.setdefault(sep, []).append((b, m))
    if len(time_seps) > 1:
        # 优先提示非标准波浪线/短横线项
        non_std = next((k for k in ("~", "～", "-") if k in time_seps), list(time_seps)[-1])
        b, m = time_seps[non_std][0]
        std_after = re.sub(r"\s*[~～\-]\s*", "—", m[0])
        out.append(
            emit(
                ctx,
                r,
                b,
                m,
                "time_range_inconsistency",
                "同篇时段连接符不统一",
                std_after,
                severity="suggestion",
                reason=f"同篇同时使用了多种时段连接符（{'、'.join(sorted(time_seps))}）",
                suggestion=f"建议全文统一使用一字线或规范时段写法，如「{std_after}」",
            )
        )
    # 同篇中英文间距体例一致性核查（如全文多处“AI辅助”无空格，个别段落混入“AI 辅助”带空格）
    tight_hits: list[tuple[object, re.Match]] = []
    spaced_hits: list[tuple[object, re.Match]] = []
    for b, t in editable_blocks(ctx):
        if b.extra.get("provenance") != "editorial_frame":
            continue
        for m in re.finditer(r"(?:[\u3400-\u9fff][A-Z]{2,6}|[A-Z]{2,6}[\u3400-\u9fff])", t):
            tight_hits.append((b, m))
        for m in re.finditer(
            r"(?:[\u3400-\u9fff] +[A-Z]{2,6}(?![A-Za-z])|(?<![A-Za-z])[A-Z]{2,6} +[\u3400-\u9fff])", t
        ):
            spaced_hits.append((b, m))
    if tight_hits and spaced_hits and (len(tight_hits) >= 3 or len(spaced_hits) >= 3):
        minority = spaced_hits if len(tight_hits) >= len(spaced_hits) else tight_hits
        prefer_tight = len(tight_hits) >= len(spaced_hits)
        b, m = minority[0]
        fixed = (
            re.sub(r" +", "", m[0])
            if prefer_tight
            else re.sub(r"([\u3400-\u9fff])([A-Z])", r"\1 \2", re.sub(r"([A-Z])([\u3400-\u9fff])", r"\1 \2", m[0]))
        )
        out.append(
            emit(
                ctx,
                r,
                b,
                m,
                "cjk_latin_spacing_inconsistency",
                "同篇中英文间距体例不统一",
                fixed,
                severity="suggestion",
                reason=f"同篇编者正文中同时存在中英紧贴（{len(tight_hits)} 处）与中英加空格（{len(spaced_hits)} 处）两种体例",
                suggestion=f"建议全文统一中英文混排间距体例，如将此处统一为「{fixed}」",
            )
        )
    return out, []


@registry.register("offline.regex.external_links_and_contacts")
def contacts(ctx, r):
    out = []
    for b in ctx.doc.blocks:
        for m in re.finditer(
            r"https?://[^\s，。；<>]+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?:电话[：:]?\s*)?0\d{2,3}-\d{7,8}|(?:微信号|QQ号?)[：:\s]*[A-Za-z0-9_-]{5,}",
            b.text,
        ):
            out.append(
                emit(
                    ctx,
                    r,
                    b,
                    m,
                    "contact",
                    "核对外链或联系方式",
                    severity="suggestion",
                    suggestion="确认用途、公开授权与目标可达性",
                )
            )
        for m in re.finditer("转发朋友圈领取|集赞解锁|强制关注", b.text):
            if b.role != "quote" and not re.search("禁止|严禁|不得|避免", b.text[max(0, m.start() - 6) : m.start()]):
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        m,
                        "inducement",
                        "疑似强制分享或关注",
                        severity="major",
                        state="suspected",
                        suggestion="核实领取条件并移除强制传播要求",
                    )
                )
    return out, []


def decoded(row):
    return bool(
        row.get("decoded") or row.get("decoded_text") or row.get("decoded_url") or row.get("status") == "decoded"
    )


@registry.register("offline.links.hidden_and_actionable_entry")
def links(ctx, r):
    out, unknown = [], []
    for link in ctx.doc.links:
        if link.is_hidden:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "hidden_link",
                    "正文含隐藏跳转",
                    "、".join(link.hidden_reasons) or "链接不可见",
                    "核对并移除无关跳转或恢复可见入口",
                    severity="minor",
                    anchor=link.link_id,
                    location=IssueLocation(
                        "link", block_id=link.block_id, dom_selector=link.dom_selector, quote=link.text
                    ),
                    evidence={"target": link.url or link.target_path},
                )
            )
    qr_rows = ctx.render_report.qr_scan_results if ctx.render_report else []
    qr_by_asset = {x.get("asset_id"): x for x in qr_rows if x.get("asset_id")}
    qr = any(decoded(x) for x in qr_rows)
    for b, t in editable_blocks(ctx):
        for m in re.finditer(
            r"点击(?:确认投票|阅读原文|下方链接)|扫(?:码|描下方[^，。；\n]{0,8}二维码)(?:报名|投票|参与)?", t
        ):
            phrase = m[0]
            paths = [x for x in ctx.doc.links if not x.is_hidden and (x.url or x.target_path or x.kind == "vote")]
            if "扫" in phrase:
                nearby_blocks = ctx.doc.blocks[max(0, b.paragraph_index - 1) : b.paragraph_index + 4]
                nearby_aids = [aid for blk in nearby_blocks for aid in blk.asset_ids]
                nearby_qr_rows = [qr_by_asset[aid] for aid in nearby_aids if aid in qr_by_asset]
                has_nearby_decoded = any(decoded(row) for row in nearby_qr_rows)
                has_nearby_mp = any(row.get("status") == "miniprogram_code" for row in nearby_qr_rows)
                ok = has_nearby_decoded or has_nearby_mp or (not nearby_aids and qr)
                if has_nearby_mp and not has_nearby_decoded:
                    unknown.append(
                        pending(
                            r,
                            f"行动指引「{phrase}」下方为微信小程序码（太阳码），离线无法解码验证目标活动",
                            "在微信真机长按识别该小程序码确认报名入口与活动一致",
                        )
                    )
            elif "阅读原文" in phrase:
                ok = ctx.doc.metadata.source_url or any(x.kind == "read_more" for x in paths)
            elif "投票" in phrase:
                ok = ctx.doc.metadata.has_vote_widget or any(x.kind == "vote" or "投票" in x.text for x in paths)
            else:
                nearby = {block.block_id for block in ctx.doc.blocks[b.paragraph_index : b.paragraph_index + 3]}
                ok = (
                    any(
                        x.block_id in nearby and x.kind != "raw_text_url" or x.text in ("报名", "投票", "点击这里")
                        for x in paths
                    )
                    or ctx.doc.metadata.source_url
                )
            if not ok:
                in_erke = "二课" in ctx.doc.full_text and "投票" in phrase
                suggestion = (
                    "若投票在二课平台端内进行，建议补充清晰路径说明或直达二维码/小程序入口，避免“点击确认投票”导致读者误以为本文内可直接点击"
                    if in_erke
                    else "补齐对应入口并在读者端完成一次验证"
                )
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        m,
                        "missing_action",
                        "行动指引缺少可核对的对应入口",
                        severity="major",
                        suggestion=suggestion,
                    )
                )
                if ctx.doc.assets and not qr:
                    unknown.append(pending(r, "图片中的入口尚未得到解码证据", "核对原图和手机显示尺寸的二维码"))
    return out, unknown


# 单姓及常见复姓按姓氏读音；同首字母保留原顺序，不推测次级排序。
INITIAL_GROUPS = {
    "A": "安敖爱艾",
    "B": "伯别包卜卞巴暴柏步毕班白薄贝贲边邴鲍",
    "C": "从储充岑崔巢常成操昌晁曹柴楚池种程苍蔡褚车迟陈",
    "D": "丁东代党刁堵戴杜段狄督窦笪董邓邸都",
    "E": "佴鄂",
    "F": "丰付伏傅冯凤富封房扶方樊法符苻范费邡酆",
    "G": "公关勾古句国宫巩干广弓戈桂甘盖管缑耿苟葛谷贡辜过郜郭革顾高龚",
    "H": "何侯华后和哈宦弘怀惠扈杭桓洪滑皇红胡花衡贺郝霍韩黄",
    "J": "井冀吉姜姬季家居嵇晋景暨江汲焦简籍纪经翦荆蒋蓟计贾郏金靖靳鞠",
    "K": "亢况匡夔孔寇康柯空蒯邝阚",
    "L": "兰冷凌刘利劳卢厉吕娄廉廖李林柳栾梁洛禄练罗芦蓝蔺赖路连逯郎郦陆隆雷骆鲁黎龙",
    "M": "乜墨孟宓慕明木梅母毛满牟牧穆米糜缪苗茅莫蒙门闵马麦麻",
    "N": "倪农宁年牛甯聂能那钮",
    "O": "区欧",
    "P": "平庞彭朴浦潘濮皮盘蒲蓬裴逄",
    "Q": "乔乞仇全屈强戚曲权柒泉漆琴璩瞿祁秋秦裘覃谯邱郄钦钱阙麹齐",
    "R": "任冉容戎汝芮茹荣融阮饶",
    "S": "佘单厍双史司商孙宋宿寿尚山帅师彡慎施时束松桑殳水沈沙申盛石税粟索舒苏莘赏邵陕隋韶",
    "T": "仝佟唐屠拓汤涂滕田童谈谭通邰钭陶",
    "W": "万乌伍卫危吴巫文武毋汪沃温王翁邬闻隗韦魏",
    "X": "习修冼向咸夏奚宣席幸徐熊相肖胥荀萧薛解许谢辛邢郗郤项须鲜",
    "Y": "严么乐于云仰伊余俞元养印原叶喻姚宇尉尤尹岳幺应庾於易晏有杨殷游燕益禹羊羿蔚虞袁越郁鄞鄢闫阎阳阴雍颜鱼",
    "Z": "仉仲卓周宗宰左庄张支昝曾朱查湛甄祖祝章竺终翟臧訾詹诸赵邹郑钟",
}
INITIAL = {c: k for k, chars in INITIAL_GROUPS.items() for c in chars}
COMPOUND = {
    "欧阳": "O",
    "司马": "S",
    "诸葛": "Z",
    "上官": "S",
    "尉迟": "Y",
    "长孙": "Z",
    "令狐": "L",
    "慕容": "M",
    "夏侯": "X",
    "皇甫": "H",
    "司徒": "S",
}


@registry.register("offline.logic.claimed_sorting_order")
def sorting(ctx, r):
    groups = []
    categories = {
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
    for item in ctx.rule_bundle.rules:
        categories.update(item.params.get("allowed_categories", []))
    groups_by_label: dict[str, tuple[list[str], object]] = {}
    group_order: list[str] = []

    def ensure_group(label: str, blk):
        if label not in groups_by_label:
            groups_by_label[label] = ([], blk)
            group_order.append(label)
        return groups_by_label[label]

    def is_person_name(token: str) -> bool:
        return bool(re.fullmatch(r"[\u3400-\u9fff]{2,4}", token)) and token[0] in INITIAL and token not in categories

    active = False
    declared = False
    current_label: str | None = None
    # 支持卡片式排版（先出现独立姓名块，紧跟类别徽章块，随后为“姓名，...”事迹正文）
    pending_card_name: tuple[str, object] | None = None

    for b in ctx.doc.blocks:
        for line in b.text.splitlines():
            declaration = re.search(r"按(?:照)?[^。；]{0,24}姓名(?:拼音)?首字母排[列序]", line)
            if declaration:
                active = declared = True
                current_label = None
                pending_card_name = None
                line = line[declaration.end() :].lstrip(" )）：:，,。")
            if not active:
                continue
            line = line.strip()
            if not line:
                continue
            line = re.sub(r"^(?:姓名|候选人姓名|候选人)[：:]\s*", "", line)
            category = re.fullmatch(r"(?:申报类别|类别)[：:]\s*(.{1,18})", line)
            if category:
                cat_name = category[1].strip()
                ensure_group(cat_name, b)
                if pending_card_name is not None:
                    groups_by_label[cat_name][0].append(pending_card_name[0])
                    pending_card_name = None
                current_label = cat_name
                continue
            line = re.sub(r"^\d+[.、）)]\s*", "", line)
            # 仅在已采集到候选人后遇到尾部规则/署名段才结束名单扫描，避免导语中的“投票时间为...”过早终止
            if groups_by_label and re.match(r"(投票规则|投票方式|注意事项|评选规则|编辑[｜|:：])", line):
                active = False
                pending_card_name = None
                continue
            header, sep, tail = line.replace(":", "：", 1).partition("：")
            if sep and header in ("学院", "专业", "班级", "年级", "事迹简介"):
                continue
            # 识别“姓名块 → 类别块”的候选人卡片结构
            if line in categories:
                ensure_group(line, b)
                if pending_card_name is not None:
                    groups_by_label[line][0].append(pending_card_name[0])
                    pending_card_name = None
                current_label = line
                continue
            if (
                sep
                and len(header) <= 20
                or line.endswith(("类", "组", "类候选人"))
                or b.role in ("heading", "subheading")
                and len(line) > 4
            ):
                if pending_card_name is not None:
                    target = current_label or "名单"
                    ensure_group(target, pending_card_name[1])[0].append(pending_card_name[0])
                    pending_card_name = None
                lbl = header if sep else line
                ensure_group(lbl, b)
                current_label = lbl
                line = tail.strip()
                if not line:
                    continue
            names = [re.sub(r"^\d+[.、）)]\s*", "", x) for x in re.split(r"[、，,；;\s]+", line) if x]
            if not names or not all(is_person_name(x) for x in names):
                if pending_card_name is not None:
                    target = current_label or "名单"
                    ensure_group(target, pending_card_name[1])[0].append(pending_card_name[0])
                    pending_card_name = None
                continue
            if len(names) == 1:
                if pending_card_name is not None:
                    target = current_label or "名单"
                    ensure_group(target, pending_card_name[1])[0].append(pending_card_name[0])
                pending_card_name = (names[0], b)
            else:
                if pending_card_name is not None:
                    target = current_label or "名单"
                    ensure_group(target, pending_card_name[1])[0].append(pending_card_name[0])
                    pending_card_name = None
                target = current_label or "名单"
                ensure_group(target, b)[0].extend(names)

    if pending_card_name is not None:
        target = current_label or "名单"
        ensure_group(target, pending_card_name[1])[0].append(pending_card_name[0])

    groups = [(lbl, groups_by_label[lbl][0], groups_by_label[lbl][1]) for lbl in group_order]
    out = []
    for label, names, b in groups:
        initials = [COMPOUND.get(n[:2], INITIAL[n[0]]) for n in names]
        inversions = sum(x > y for i, x in enumerate(initials) for y in initials[i + 1 :])
        if inversions:
            correct = [n for _, n in sorted(zip(initials, names), key=lambda pair: pair[0])]
            out.append(
                make_issue(
                    ctx,
                    r,
                    "name_order",
                    label + "姓名顺序与声明不符",
                    f"按姓氏首字母有 {inversions} 对逆序",
                    "按本组首字母重排，复核多音姓读音",
                    block=b,
                    before="、".join(names),
                    after="、".join(correct),
                    severity="major",
                    evidence=dict(group=label, inversions=inversions, initials=initials),
                )
            )
    missing = []
    if declared and not any(len(names) >= 2 for _, names, _ in groups):
        missing.append(pending(r, "已声明首字母排序，但未提取到足以比较的同组名单", "对照候选人及类别名单核对顺序"))
    return out, missing


def notice_values(text):
    """只对具有同一字段标签的明确条款比较，保留原文双向引证。"""
    patterns = {
        "投票频次": r"(?:每人|每位[^，。]{0,5})[^。；\n]{0,15}?(每天|每日|仅有一次机会|仅限一次|仅可投一次|只能投一次|限投一次|仅能投票一次)",
        "投票范围": r"(?:投|选|勾选)[选择票\s]*(\d+\s*(?:至|到|[-—~～])\s*\d+)\s*(?:票|位|名|人)",
        "联系电话": r"(?:联系电话|咨询电话|电话)[：:\s]*(1\d{10}|0\d{2,3}-?\d{7,8})",
        "联系邮箱": r"(?:邮箱|邮件)[：:\s]*([\w.+-]+@[\w.-]+\.[A-Za-z]{2,})",
        "截止时间": r"(?:截止(?:时间|日期)?|截至)[：:为至\s]*((?:\d{4}年)?\d{1,2}月\d{1,2}日(?:\s*(?:[0-2]?\d[:：]\d\d))?)",
    }
    result = {}
    for label, p in patterns.items():
        for m in re.finditer(p, text):
            value = re.sub(r"\s+", "", m[1]).replace("：", ":")
            if label == "投票频次":
                value = "每天" if value in ("每天", "每日") else "一次"
            if label == "投票范围":
                value = re.sub(r"[至到—~～]", "-", value)
            if label == "联系电话":
                value = value.replace("-", "")
            result.setdefault(label, []).append((value, m))
    return result


@registry.register("offline.fact.reference_notice_cross_check")
def notice(ctx, r):
    if not ctx.reference_text:
        return [], [
            pending(
                r,
                "未提供本期通知",
                "附本期正式通知后比对",
                required=bool(r.params.get("required", False)),
            )
        ]
    refs = notice_values(ctx.reference_text)
    out = []
    for b in ctx.doc.blocks:
        for label, items in notice_values(b.text).items():
            choices = refs.get(label, [])
            if len({v for v, _ in choices}) != 1:
                continue
            for value, m in items:
                other, ref = choices[0]
                if label == "截止时间":
                    left = [int(x) for x in re.findall(r"\d+", value)]
                    right = [int(x) for x in re.findall(r"\d+", other)]
                    if value.count("年") != other.count("年"):
                        if "年" in value:
                            left = left[1:]
                        else:
                            right = right[1:]
                    if left[: min(len(left), len(right))] == right[: min(len(left), len(right))]:
                        continue
                if value != other:
                    genre = (ctx.doc.extra.get("content_context") or {}).get("article_genre", "")
                    if genre == "voting_showcase":
                        reason = (
                            f"稿件「{m[0]}」与早期参考通知「{ref[0]}」口径不一致；"
                            "须核实属投票阶段规则/对接人更新，还是录入偏差"
                        )
                        suggestion = (
                            "核对最新审定方案与二课投票后台实际配置；如确有变更请同步留存依据，否则按正式通知修订"
                        )
                    else:
                        reason = f"稿件「{m[0]}」；通知「{ref[0]}」"
                        suggestion = "核对适用版本并按正式通知修订"
                    out.append(
                        emit(
                            ctx,
                            r,
                            b,
                            m,
                            "reference_" + label,
                            label + "与参考通知不符",
                            severity="major",
                            reason=reason,
                            suggestion=suggestion,
                            evidence={
                                "reference_source": ctx.reference_source,
                                "reference_quote": ref[0],
                                "reference_span": list(ref.span()),
                            },
                        )
                    )
    return out, []
