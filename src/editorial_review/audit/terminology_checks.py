import itertools
import json
import re
from pathlib import Path

from ..knowledge import EntityKnowledgeBase
from ..paths import resolve_kb_path, resolve_rules_dir
from .base import make_issue, registry
from .fact_logic_checks import publication_year
from .text_checks import editable_blocks, emit


def _in_correction_or_quote_context(text: str, start: int) -> bool:
    """判定命中位置是否处于明确的引号引用或纠错示例语境，减少误报。"""
    before = text[max(0, start - 20) : start]
    if re.search(r"误称|错误写法|避免使用|不要写成|禁止写作|不可写成|纠错示例|反例", before):
        return True
    if re.search(r"[“「『《][^”」』》]*$", text[:start]):
        return True
    return False


def _load_json_lexicon(ctx, rel_or_abs: str | None, default_rel: str) -> dict:
    roots: list[Path] = []
    bundle_dir = getattr(getattr(ctx, "rule_bundle", None), "rules_dir", "") or ""
    if bundle_dir:
        roots.append(Path(bundle_dir))
    roots.append(resolve_rules_dir())
    candidates: list[Path] = []
    if rel_or_abs:
        p = Path(rel_or_abs)
        if p.is_absolute():
            candidates.append(p)
        else:
            candidates.extend(r / p for r in roots)
    candidates.extend(r / default_rel for r in roots)
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                continue
    return {}


def replacements(ctx, r, mapping, category):
    out = []
    for b, t in editable_blocks(ctx):
        for bad, good in mapping.items():
            if not bad or bad == good:
                continue
            for m in re.finditer(re.escape(bad), t):
                out.append(emit(ctx, r, b, m, category, "核对规范称谓", good))
    return out


_BUILTIN_POLITICAL_TYPOS = {
    "中国共产党员员": "中国共产党党员",
    "共产团员": "共青团员",
    "社会主义核心价值观点": "社会主义核心价值观",
    "习近平新时代中国特色社会思想": "习近平新时代中国特色社会主义思想",
}


@registry.register("offline.dict.political_and_sensitive_guard")
def political(ctx, r):
    lexicon = _load_json_lexicon(ctx, r.params.get("lexicon"), "knowledge/political_terms.json")
    out = []
    seen_spans: set[tuple[str, int, int, str]] = set()

    def add_issue(b, m, category, title, suggestion, *, severity="minor", reason=None, after=None):
        key = (b.block_id, m.start(), m.end(), category)
        if key in seen_spans:
            return
        seen_spans.add(key)
        issue = emit(
            ctx,
            r,
            b,
            m,
            category,
            title,
            after=after,
            severity=severity,
            suggestion=suggestion,
        )
        if reason:
            issue.reason = reason
        out.append(issue)

    # 1. 内置基础错字 + 数据驱动 exact_replacements（党政团固定提法/中科大“六有”与校训防错漏字）
    exact_entries = list(lexicon.get("exact_replacements") or [])
    covered_bad = {str(e.get("bad") or "") for e in exact_entries if isinstance(e, dict)}
    for bad, good in _BUILTIN_POLITICAL_TYPOS.items():
        if bad not in covered_bad:
            exact_entries.append(
                {
                    "bad": bad,
                    "canonical": good,
                    "title": "核对政治规范提法",
                    "reason": f"检测到疑似错漏字「{bad}」，规范表述为「{good}」",
                    "severity": "major",
                    "category": "political_term",
                    "skip_quote_context": False,
                }
            )

    for b, t in editable_blocks(ctx):
        for entry in exact_entries:
            if not isinstance(entry, dict):
                continue
            bad = str(entry.get("bad") or "")
            good = str(entry.get("canonical") or "")
            if not bad or bad == good:
                continue
            skip_quote = bool(entry.get("skip_quote_context", False))
            for m in re.finditer(re.escape(bad), t):
                if skip_quote and _in_correction_or_quote_context(t, m.start()):
                    continue
                add_issue(
                    b,
                    m,
                    str(entry.get("category") or "political_term"),
                    str(entry.get("title") or "核对政治规范提法"),
                    str(entry.get("suggestion") or (f"建议改为「{good}」" if good else "请对照权威表述核实")),
                    severity=str(entry.get("severity") or "major"),
                    reason=str(entry.get("reason") or f"检测到不规范政治或固定表述「{bad}」"),
                    after=good or None,
                )

    # 2. 正则红线规则（涉主权/港澳台规范、固定表述引号与顺序、夸大宣传慎用词等）
    regex_rules = list(lexicon.get("regex_rules") or [])
    if not regex_rules:
        regex_rules = [
            {
                "id": "builtin.territorial",
                "pattern": r"台湾国(?!际|民党|语|立|学|术|内)|中港两国|中港(?=关系|两地)",
                "category": "territorial_term",
                "title": "核对涉港澳台表述",
                "reason": "检测到疑似涉港澳台不规范称谓，须严格按照国家主权与新华社报道规范表述",
                "suggestion": "对照本期权威来源核实地区、机构与活动正式名称",
                "severity": "major",
                "skip_quote_context": True,
            }
        ]

    for rule in regex_rules:
        if not isinstance(rule, dict) or not rule.get("pattern"):
            continue
        try:
            pat = re.compile(str(rule["pattern"]))
        except re.error:
            continue
        skip_quote = bool(rule.get("skip_quote_context", True))
        for b, t in editable_blocks(ctx):
            for m in pat.finditer(t):
                if skip_quote and _in_correction_or_quote_context(t, m.start()):
                    continue
                matched = m.group(0)
                if rule.get("canonical") and matched == rule["canonical"]:
                    continue
                add_issue(
                    b,
                    m,
                    str(rule.get("category") or "political_term"),
                    str(rule.get("title") or "核对政治与合规表述"),
                    str(rule.get("suggestion") or "请对照权威规范文件复核该处表述"),
                    severity=str(rule.get("severity") or "major"),
                    reason=str(rule.get("reason") or f"命中规范审查项「{matched}」"),
                    after=rule.get("replacement") or None,
                )

    # 3. 重点核验提示（如涉及中央领导人、重大会议、民族宗教等，每类每篇最多提示1条避免刷屏）
    watch_rules = list(lexicon.get("watch_patterns") or [])
    for rule in watch_rules:
        if not isinstance(rule, dict) or not rule.get("pattern"):
            continue
        try:
            pat = re.compile(str(rule["pattern"]))
        except re.error:
            continue
        matched_once = False
        for b, t in editable_blocks(ctx):
            m = pat.search(t)
            if not m:
                continue
            add_issue(
                b,
                m,
                str(rule.get("category") or "political_watch"),
                str(rule.get("title") or "重要政治/政策表述复核提醒"),
                str(rule.get("suggestion") or "请逐字对照官方通稿核对职务、排序与引文"),
                severity=str(rule.get("severity") or "info"),
                reason=str(rule.get("reason") or f"正文提及「{m.group(0)}」，建议重点复核权威出处"),
            )
            matched_once = True
            break
        if matched_once:
            continue

    return out, []


@registry.register("offline.dict.student_club_names")
def student_club_names(ctx, r):
    """核对在册学生社团正式注册全称（从规范库 knowledge/ustc_student_clubs.json 读取）。"""
    data = _load_json_lexicon(ctx, r.params.get("club_registry"), "knowledge/ustc_student_clubs.json")
    clubs = data.get("clubs") if isinstance(data, dict) else None
    if not isinstance(clubs, list) or not clubs:
        return [], []

    # 构造“非规范前缀 + 社团核心名”与常见略称映射，避免对本身已完整写出的正式名重复告警
    variant_map: dict[str, dict] = {}
    canonical_set: set[str] = set()
    for item in clubs:
        if not isinstance(item, dict):
            continue
        canonical = str(item.get("canonical") or "").strip()
        if not canonical:
            continue
        canonical_set.add(canonical)
        core = canonical[3:] if canonical.startswith("校学生") else canonical
        unit = str(item.get("unit") or "").strip()
        category = str(item.get("category") or "").strip()
        meta = {"canonical": canonical, "unit": unit, "category": category}
        # 自动衍生最常见的非规范前缀变体（例如 中科大XX协会 / 科大XX协会 / 中国科大XX社）
        if len(core) >= 4:
            for prefix in ("中科大", "中国科大", "科大", "中国科学技术大学", "中科大学生", "科大学生"):
                cand = prefix + core
                if cand != canonical:
                    variant_map.setdefault(cand, meta)
        for bad in item.get("avoid_variants") or []:
            bstr = str(bad).strip()
            if bstr and bstr != canonical:
                variant_map[bstr] = meta

    if not variant_map:
        return [], []

    # 按长度降序编译，避免短串截断长串
    sorted_variants = sorted(variant_map.keys(), key=len, reverse=True)
    pat = re.compile("|".join(re.escape(v) for v in sorted_variants))
    out = []
    for b, t in editable_blocks(ctx):
        for m in pat.finditer(t):
            matched = m.group(0)
            # 若命中串本身紧贴在更长的正式注册名内部则跳过
            win = t[max(0, m.start() - 6) : min(len(t), m.end() + 6)]
            meta = variant_map[matched]
            canonical = meta["canonical"]
            if canonical in win:
                continue
            unit_hint = f"（挂靠单位：{meta['unit']}）" if meta["unit"] else ""
            issue = emit(
                ctx,
                r,
                b,
                m,
                "student_club_name",
                f"核对学生社团注册全称（{canonical}）",
                after=canonical,
                severity="minor",
                suggestion=f"正式发稿、落款及主办方表述建议使用注册全称「{canonical}」{unit_hint}",
            )
            issue.reason = f"「{matched}」与在册学生社团正式全称「{canonical}」不一致{unit_hint}"
            out.append(issue)
    return out, []


@registry.register("offline.dict.ustc_names_and_terms")
def ustc(ctx, r):
    out = replacements(
        ctx,
        r,
        dict.fromkeys(("中国科技大学", "中科技术大学", "中国科学技大学", "中国科技技术大学"), "中国科学技术大学"),
        "school_name",
    )
    uses = []
    for b, t in editable_blocks(ctx):
        for m in re.finditer("中国科大|中科大", t):
            if re.search(r"《[^》]*$|“[^”]*$", t[: m.start()]) or re.match(
                r"青年报|新闻网|之声|校友会|讯飞", t[m.end() :]
            ):
                continue
            uses.append((b, m))
    if len({m[0] for _, m in uses}) > 1:
        out.extend(
            emit(ctx, r, b, m, "school_alias", "同篇校名简称不一致", "中国科大") for b, m in uses if m[0] == "中科大"
        )
    return out, []


@registry.register("offline.dict.ustc_entities_and_terms")
def ustc_entities(ctx, r):
    kb_rel = r.params.get("knowledge_base")
    bundle_dir = getattr(getattr(ctx, "rule_bundle", None), "rules_dir", "") or ""
    rules_root = Path(bundle_dir) if bundle_dir else resolve_rules_dir()
    kb_path = (rules_root / kb_rel) if kb_rel else (rules_root / "knowledge" / "ustc_entities.json")
    if not Path(kb_path).is_file():
        kb_path = resolve_kb_path()
    kb = EntityKnowledgeBase.load(kb_path)
    ctx.doc.extra["kb_matches"] = kb.find_matches(ctx.doc)
    if r.params.get("extract_unverified_entities", True):
        ctx.doc.extra["entity_verification_queue"] = kb.extract_unverified_entities(ctx.doc)
    out = []
    for hit in kb.check_document(ctx.doc):
        replacement = hit.get("replacement")
        title = (
            "核对并列学院括号套写与跨院英才班表述"
            if hit["category"] == "ustc_college_hierarchy"
            else f"核对专名规范写法（{hit['canonical']}）"
        )
        suggestion = f"建议改为「{replacement}」" if replacement else "对照专名知识库与官方主页核实正式写法"
        out.append(
            make_issue(
                ctx,
                r,
                hit["category"],
                title,
                hit["reason"],
                suggestion,
                block=hit["block"],
                span=hit["span"],
                before=hit["matched"],
                after=replacement,
                severity=hit.get("severity", "minor"),
                evidence={
                    "kb_entity_id": hit["entity_id"],
                    "canonical": hit["canonical"],
                    "nuance_note": hit.get("nuance_note", ""),
                    "kb_sources": hit.get("sources", []),
                },
            )
        )
    return out, []


def configured(ctx, r):
    params = r.params
    mapping = {}
    canonical = params.get("canonical_terms", [])
    if isinstance(canonical, dict):
        canonical = [{"canonical": key, "variants": vals} for key, vals in canonical.items()]
    for entry in canonical:
        if isinstance(entry, dict):
            for variant in entry.get("variants", entry.get("forbidden_variants", [])):
                mapping[variant] = entry.get("canonical") or entry.get("term")
    variants = params.get("forbidden_variants", {})
    if isinstance(variants, dict):
        mapping.update(variants)
    else:
        for v in variants:
            if isinstance(v, str):
                mapping.setdefault(v, None)
            elif isinstance(v, dict) and v.get("variant"):
                mapping[v["variant"]] = v.get("canonical")
    out = replacements(ctx, r, mapping, "org_term")
    pairs = params.get("pair_consistency", [])
    if isinstance(pairs, dict):
        pairs = [[a, b] for a, b in pairs.items()]
    for pair in pairs:
        terms = pair.get("terms", []) if isinstance(pair, dict) else pair
        if isinstance(terms, (list, tuple)) and len(terms) == 2 and all(x in ctx.doc.full_text for x in terms):
            out.extend(replacements(ctx, r, {terms[1]: terms[0]}, "mixed_terms"))
    return out


@registry.register("offline.dict.org_terminology")
def org(ctx, r):
    return configured(ctx, r), []


_DEFAULT_YZJT_COHORT_LOCATIONS: dict[str, list[str]] = {
    "28": ["宁夏海原", "贵州六枝"],
    "29": ["宁夏海原", "贵州六枝"],
}
_DEFAULT_YZJT_LOCATION_ALIASES: dict[str, list[str]] = {
    "宁夏海原": ["宁夏中卫市海原县", "宁夏海原", "海原县", "海原"],
    "贵州六枝": ["贵州省六盘水市六枝特区", "贵州六枝特区", "贵州六枝", "六枝特区", "六枝"],
}
_HISTORICAL_PLACE_GUARD_RE = re.compile(r"历届|往届|先后|累计|多届|曾赴|曾派驻|多年来|青海|循化|甘肃|榆中|新疆|皮山")


def _yzjt_bundle_facts(ctx, r, *, general: bool) -> dict:
    """从激活的规则包汇总研支团服务地清单与在训阶段参数（独立单测时使用内置基线）。"""
    cohort_locs: dict[str, list[str]] = {}
    aliases: dict[str, list[str]] = dict(_DEFAULT_YZJT_LOCATION_ALIASES)
    forbid_dengdi = False
    stage_snapshot: dict | None = None
    planned_dispatch_year: int | None = None
    stage_cohort: str | None = None

    for item in ctx.rule_bundle.rules:
        params = item.params or {}
        if isinstance(params.get("reported_locations_by_cohort"), dict):
            for k, v in params["reported_locations_by_cohort"].items():
                if isinstance(v, list) and v:
                    cohort_locs[str(k)] = [str(x) for x in v]
        if isinstance(params.get("location_aliases"), dict):
            for k, v in params["location_aliases"].items():
                if isinstance(v, list) and v:
                    aliases[str(k)] = [str(x) for x in v]
        if params.get("exhaustive_locations_forbid_dengdi"):
            forbid_dengdi = True
        if isinstance(params.get("stage_snapshot"), dict):
            stage_snapshot = params["stage_snapshot"]
            if params.get("planned_dispatch_year"):
                planned_dispatch_year = int(params["planned_dispatch_year"])
            if params.get("cohort"):
                stage_cohort = str(params["cohort"])

    if general and not cohort_locs:
        cohort_locs = dict(_DEFAULT_YZJT_COHORT_LOCATIONS)
        forbid_dengdi = True
    return {
        "cohort_locs": cohort_locs,
        "aliases": aliases,
        "forbid_dengdi": forbid_dengdi,
        "stage_snapshot": stage_snapshot,
        "planned_dispatch_year": planned_dispatch_year,
        "stage_cohort": stage_cohort,
    }


def _compile_exhaustive_dengdi_pattern(locs: list[str], aliases: dict[str, list[str]]) -> re.Pattern | None:
    if not (2 <= len(locs) <= 4):
        return None
    groups = []
    for loc in locs:
        opts = sorted(set(aliases.get(loc) or [loc]), key=len, reverse=True)
        groups.append("(?:" + "|".join(re.escape(opt) for opt in opts) + ")")
    perms = ["[、，,和与及\\s]{1,3}".join(order) for order in itertools.permutations(groups)]
    return re.compile("(?:" + "|".join(perms) + ")等地(?:区)?")


@registry.register("offline.dict.yzjt_naming_and_places")
def yzjt(ctx, r):
    terms = r.params.get("canonical_terms", [])
    general = not terms
    team = general or any("届" in x and "支教队" in x for x in terms)
    allowed_cohorts = {m[0] for term in terms for m in re.finditer(r"第\d+届", term)}
    project = general or any("西部计划" in x for x in terms)
    qiming = general or any("启明星" in x for x in terms)
    out = []
    if general or "瀚海游学" in terms:
        out.extend(replacements(ctx, r, {"翰海游学": "瀚海游学", "瀚海研学": "瀚海游学"}, "yzjt_term"))
    if general or project:
        out.extend(replacements(ctx, r, {"六枝县": "贵州六枝特区"}, "yzjt_place"))
    seen_plan = False
    styles = set()
    check_stage_and_dengdi = general or (team and "cohort" in r.params)
    facts = _yzjt_bundle_facts(ctx, r, general=general) if check_stage_and_dengdi else {}
    doc_year = publication_year(ctx.doc) if check_stage_and_dengdi else None
    for b, t in editable_blocks(ctx):
        for m in re.finditer(r"(第[一二三四五六七八九十百〇零\d]+届)(研究生支教[团队]|支教队)", t):
            styles.add(m[2])
            if (
                team
                and "研究生" in m[2]
                and (
                    not allowed_cohorts
                    or m[1] in allowed_cohorts
                    or "review_variants" in r.params
                    and m[0] in r.params["review_variants"]
                )
            ):
                out.append(emit(ctx, r, b, m, "cohort", "核对届次及支教队称谓", m[1] + "支教队"))
        if qiming:
            for m in re.finditer(r"启明星[“\"]?一帮一[”\"]?", t):
                if m[0] != "启明星“一帮一”":
                    out.append(emit(ctx, r, b, m, "project_quotes", "项目名引号不完整", "启明星“一帮一”"))
        m = re.search("西部计划", t)
        if project and m and not seen_plan:
            seen_plan = True
            if "大学生志愿服务西部计划" not in t[: m.end()]:
                out.append(emit(ctx, r, b, m, "plan_name", "首次出现时补全项目全称", "大学生志愿服务西部计划"))

        if check_stage_and_dengdi and facts.get("forbid_dengdi") and facts.get("cohort_locs"):
            cohort_locs = facts["cohort_locs"]
            explicit_cohorts = re.findall(r"第(\d+)届", t)
            if explicit_cohorts:
                target_cohort = explicit_cohorts[-1] if explicit_cohorts[-1] in cohort_locs else None
            else:
                default_c = str(r.params.get("cohort") or facts.get("stage_cohort") or "29")
                target_cohort = default_c if default_c in cohort_locs else None
            if target_cohort:
                locs = cohort_locs[target_cohort]
                pat = _compile_exhaustive_dengdi_pattern(locs, facts["aliases"])
                if pat is not None:
                    for dm in pat.finditer(t):
                        clause = t[max(0, dm.start() - 36) : min(len(t), dm.end() + 18)]
                        if _HISTORICAL_PLACE_GUARD_RE.search(clause):
                            continue
                        cleaned = re.sub(r"等地(?:区)?$", "", dm.group(0))
                        out.append(
                            emit(
                                ctx,
                                r,
                                b,
                                dm,
                                "yzjt_exhaustive_dengdi",
                                "已穷尽本届全部服务地，不应再加“等地”",
                                cleaned,
                                severity="major",
                                dimension="fact",
                                reason=(
                                    f"第{target_cohort}届支教队服务地仅有{'、'.join(locs)}两地，"
                                    "完整列举全部服务地后再加“等地”会造成还有其他服务地的歧义"
                                ),
                                suggestion=f"建议删除“等地”，改为「{cleaned}」或「{cleaned}两地」",
                                evidence={
                                    "cohort": target_cohort,
                                    "exhaustive_locations": locs,
                                },
                            )
                        )

        if (
            check_stage_and_dengdi
            and doc_year
            and facts.get("planned_dispatch_year")
            and doc_year < facts["planned_dispatch_year"]
        ):
            target_cohort = str(facts.get("stage_cohort") or r.params.get("cohort") or "29")
            stage_pat = re.compile(
                rf"(?:接下来|随后|近期|不久后|下一步)[，,]?[^。！？\n]{{0,26}}第{re.escape(target_cohort)}届[^。！？\n]{{0,16}}(?:将|即将)(?:奔赴|赴|前往)"
            )
            for sm in stage_pat.finditer(t):
                # 截取所在整句，若已明确“计划/明年/2027/完成培训后”则不误报
                sent_start = max(t.rfind("。", 0, sm.start()), t.rfind("\n", 0, sm.start())) + 1
                sent_end_cand = [p for p in (t.find("。", sm.end()), t.find("\n", sm.end())) if p != -1]
                sent_end = min(sent_end_cand) if sent_end_cand else len(t)
                sentence = t[sent_start:sent_end]
                if re.search(rf"计划|明年|{facts['planned_dispatch_year']}|完成.{{0,8}}培训后", sentence):
                    continue
                out.append(
                    emit(
                        ctx,
                        r,
                        b,
                        sm,
                        "yzjt_stage_timeline",
                        f"第{target_cohort}届仍在校培训，须明确计划派遣时间",
                        severity="major",
                        dimension="fact",
                        reason=(
                            f"稿件日期为{doc_year}年，按组织规范第{target_cohort}届尚处在校培训阶段、"
                            f"计划于{facts['planned_dispatch_year']}年派遣；"
                            f"写作「{sm.group(0)}」未加“计划/明年暑期”限定，易被误解为近期即将启程"
                        ),
                        suggestion=(
                            f"建议补充在训阶段与计划派遣时间，例如改为"
                            f"“{facts['planned_dispatch_year']}年暑期完成在校培训后……计划奔赴……”"
                        ),
                        evidence={
                            "doc_year": doc_year,
                            "stage_snapshot": facts.get("stage_snapshot"),
                            "planned_dispatch_year": facts["planned_dispatch_year"],
                        },
                    )
                )
    if len(styles) > 1:
        for issue in out:
            if issue.category == "cohort":
                issue.reason += "；同篇届次称谓存在不同格式"
    return out, []


@registry.register("offline.dict.qckd_liuyou_terms")
def liuyou(ctx, r):
    out = configured(ctx, r) + replacements(ctx, r, {"最美六有大学生": "最美“六有”大学生"}, "award_name")
    allowed = r.params.get("allowed_categories", r.params.get("application_categories", []))
    if allowed:
        for b, t in editable_blocks(ctx):
            for m in re.finditer(r"申报类别[：:]\s*([\u3400-\u9fff]{2,12})", t):
                if m[1] not in allowed:
                    out.append(
                        emit(
                            ctx,
                            r,
                            b,
                            m,
                            "application_category",
                            "申报类别与组织清单不符",
                            suggestion="核对本期通知所列类别",
                        )
                    )
    return out, []
