"""中国科大与团学专名知识库（离线确定性校验 + AI代理核验队列 + 持久沉淀）。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..models import NormalizedDocument
from ..paths import resolve_kb_path
from ..report.json_exporter import write_data

DEFAULT_KB_PATH = resolve_kb_path()

# 常见非专名泛词与基础英文缩写，提取待核专名时跳过，避免干扰AI代理注意力。
_STOP_ORG_TERMS = frozenset(
    {
        "所在学院",
        "相关学院",
        "所属学院",
        "各学院",
        "本学院",
        "全校学院",
        "各研究院",
        "相关单位",
        "活动中心",
        "学习中心",
        "服务中心",
        "研究中心",
        "实验中心",
        "教学中心",
        "个人中心",
        "消息中心",
        "信息中心",
        "数据中心",
        "下载中心",
        "帮助中心",
        "新闻中心",
        "宣传中心",
    }
)
_STOP_PROGRAM_TERMS = frozenset(
    {
        "学习计划",
        "工作计划",
        "培养计划",
        "教学计划",
        "行动计划",
        "研究计划",
        "未来计划",
        "个人计划",
        "复习计划",
        "时间计划",
        "科研计划",
        "学术沙龙",
        "专题讲座",
        "交流论坛",
        "青年论坛",
        "一等奖学金",
        "二等奖学金",
        "三等奖学金",
        "国家奖学金",
        "本科班",
        "实验班",
        "普通班",
        "冲刺班",
        "培训班",
        "提高班",
        "辅导班",
    }
)
_STOP_ACRONYMS = frozenset(
    {
        "AI",
        "IT",
        "PC",
        "TV",
        "UI",
        "UX",
        "VR",
        "AR",
        "QR",
        "ID",
        "IP",
        "OK",
        "VS",
        "AM",
        "PM",
        "PDF",
        "PPT",
        "DOC",
        "DOCX",
        "PNG",
        "JPG",
        "JPEG",
        "GIF",
        "SVG",
        "WEBP",
        "MP4",
        "URL",
        "HTTP",
        "HTTPS",
        "HTML",
        "CSS",
        "RGB",
        "IOS",
        "MAC",
        "APP",
        "GPA",
        "QQ",
        "VIP",
        "TOP",
        "NEW",
        "HOT",
        "END",
        "FAQ",
        "USTC",
        "PART",
        "NO",
        "VOL",
    }
)

_RE_COLLEGE_OR_LAB = re.compile(
    r"(?:中国科学技术大学|中国科大|中科大|中国科学院|中科院)?"
    r"[\u3400-\u9fff]{2,14}(?:学院|研究院|研究所|国家重点实验室|全国重点实验室|重点实验室|实验室|学部|书院|学生会|研究生会|团委|委员会|传媒中心)"
)
_RE_NAMED_ELITE = re.compile(
    r"(?:华罗庚|严济慈|卢嘉锡|贝时璋|华夏|赵忠尧|钱学森|王绶琯|钱临照|赵九章)"
    r"(?:现代地球和空间|应用物理|数学|物理|化学|生命|计算机|力学|天文)?(?:科技)?(?:英才)?班"
)
_RE_GENERIC_ELITE = re.compile(
    r"(?<![\u3400-\u9fff])[\u3400-\u9fff]{2,8}(?:科技英才班|英才班|拔尖班|创新班)"
    r"|(?<=[、，,。；：（(「“\s])[\u3400-\u9fff]{2,8}(?:科技英才班|英才班|拔尖班|创新班)"
)
_RE_PERSON_TITLE = re.compile(
    r"(?<![\u3400-\u9fff])(?P<name>[\u3400-\u9fff]{2,3})\s*(?P<title>特任教授|特任研究员|副教授|教授|研究员|院士|老师)"
    r"|(?<=[：:，,。、；\s到由请为与和及])(?P<name2>[\u3400-\u9fff]{2,3})\s*(?P<title2>特任教授|特任研究员|副教授|教授|研究员|院士|老师)"
)
_RE_GUEST_INTRO = re.compile(
    r"(?:主讲嘉宾|特邀嘉宾|分享嘉宾|报告人|嘉宾介绍|邀请到)[：:\s]*([\u3400-\u9fff]{2,3})(?:[，,、\s]|教授|副教授|研究员|博士|老师)"
)
_RE_NON_PERSON_FRAG = re.compile(
    r"我们|他们|你们|各位|一位|多位|全体|青年|特邀|主讲|分享|学院|学校|大学|国家|中国|中科|团队|优秀|资深|支部|学生|兼职|中心|学术|团委|协会|委员|年级|班级|硕士|博士|本科|第一|第二|第三|组织|宣传|生活|实践|志愿|秘书|办公|指导|支教|实习|助教|带队|负责|班主任|辅导|科研|教学|课堂|本科生|研究生"
)
_RE_ELITE_NOISE = re.compile(r"完成|获得|参加|通过|进入|考入|毕业|就读|连续|同时|多次|先后|协管|论坛|及|和|与")
# Python Unicode 正则中汉字属于 \w，因此英文专名边界必须用 ASCII 负向环视而非 \b。
_RE_TECH_OR_VENUE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Z][a-z]+[A-Z][A-Za-z0-9-]*|[A-Z]{2,}[A-Za-z0-9-]*\d*)(?![A-Za-z0-9_])"
)
_RE_BRACKET_ENTITY = re.compile(r"少年班学院\s*[（(][^）)\n]{2,24}[）)]")
_RE_LEADING_CLAUSE = re.compile(
    r"^[\u3400-\u9fff]{0,10}?(?:毕业于|就读于|任职于|就职于|供职于|来自|现任|曾任|担任|入选|获评|荣获|授予|主办|承办|协办|依托|作为|所在|团队为|单位为|负责)"
)


def _clean_term_prefix(term: str) -> str:
    """去掉匹配项前端误粘连的主语/动词/介词，保留干净专名。"""
    cleaned = term.strip()
    m = _RE_LEADING_CLAUSE.match(cleaned)
    if m and len(cleaned) - m.end() >= 3:
        cleaned = cleaned[m.end() :]
    prefixes = (
        "位于",
        "在",
        "于",
        "从",
        "由",
        "与",
        "和",
        "及",
        "向",
        "为",
        "的",
        "是",
        "其",
    )
    changed = True
    while changed:
        changed = False
        for p in prefixes:
            if cleaned.startswith(p) and len(cleaned) - len(p) >= 3:
                cleaned = cleaned[len(p) :]
                changed = True
                break
    return cleaned


class EntityKnowledgeBase:
    """面向校内专名与领域术语的本地知识库。"""

    def __init__(self, data: dict[str, Any], path: Path | None = None) -> None:
        self.data = data
        self.path = path or resolve_kb_path()
        self.entries: list[dict[str, Any]] = list(data.get("entries", []))

    @classmethod
    def load(cls, path: str | Path | None = None) -> "EntityKnowledgeBase":
        kb_path = resolve_kb_path(path)
        if not kb_path.is_file():
            return cls(
                {
                    "schema_version": 1,
                    "kb_id": "ustc_entities",
                    "title": "专名知识库",
                    "revision": "0.1.0",
                    "updated_on": datetime.now(timezone.utc).date().isoformat(),
                    "entries": [],
                },
                kb_path,
            )
        raw = json.loads(kb_path.read_text(encoding="utf-8"))
        return cls(raw, kb_path)

    def _entry_aliases(self, entry: dict[str, Any]) -> list[str]:
        terms: list[str] = []
        for val in (
            entry.get("canonical"),
            entry.get("english_name"),
            *(entry.get("short_names") or []),
            *(entry.get("acceptable_variants") or []),
        ):
            if not val:
                continue
            for piece in str(val).split("/"):
                piece = piece.strip()
                if len(piece) >= 2 and piece not in terms:
                    terms.append(piece)
        return terms

    def find_by_term(self, term: str) -> dict[str, Any] | None:
        key = term.strip().lower()
        if not key:
            return None
        for entry in self.entries:
            aliases = [a.lower() for a in self._entry_aliases(entry)]
            if key in aliases:
                return entry
        # 对带“中国科大/中国科学技术大学”前缀的院系或组织做后缀精确对齐
        stripped = re.sub(r"^(?:中国科学技术大学|中国科大|中科大)", "", key)
        if stripped and stripped != key:
            for entry in self.entries:
                aliases = [a.lower() for a in self._entry_aliases(entry)]
                if stripped in aliases:
                    return entry
        return None

    def search(
        self,
        query: str = "",
        *,
        category: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        q = query.strip().lower()
        results: list[dict[str, Any]] = []
        for entry in self.entries:
            if category and entry.get("category") != category:
                continue
            if status and entry.get("status") != status:
                continue
            if not q:
                results.append(entry)
                continue
            haystack = " ".join(
                [
                    str(entry.get("entity_id") or ""),
                    str(entry.get("canonical") or ""),
                    str(entry.get("english_name") or ""),
                    str(entry.get("parent_unit") or ""),
                    str(entry.get("nuance_note") or ""),
                    *(str(x) for x in (entry.get("short_names") or [])),
                    *(str(x) for x in (entry.get("acceptable_variants") or [])),
                    *(str(x) for x in (entry.get("tags") or [])),
                ]
            ).lower()
            if q in haystack:
                results.append(entry)
        return results

    def find_matches(self, doc: NormalizedDocument) -> list[dict[str, Any]]:
        """查找稿件中命中的知识库词条，为确定性核查与AI模型提供标准背景。"""
        matched: list[dict[str, Any]] = []
        for entry in self.entries:
            aliases = sorted(self._entry_aliases(entry), key=len, reverse=True)
            hit_blocks: list[str] = []
            hit_terms: list[str] = []
            for block in doc.blocks:
                text = block.text
                if not text:
                    continue
                for alias in aliases:
                    if len(alias) < 2:
                        continue
                    if alias in text:
                        if block.block_id not in hit_blocks:
                            hit_blocks.append(block.block_id)
                        if alias not in hit_terms:
                            hit_terms.append(alias)
                        break
            if hit_blocks:
                matched.append(
                    {
                        "entity_id": entry["entity_id"],
                        "category": entry.get("category", "general"),
                        "canonical": entry.get("canonical", ""),
                        "status": entry.get("status", "candidate"),
                        "matched_terms": hit_terms[:6],
                        "block_ids": hit_blocks[:10],
                        "parent_unit": entry.get("parent_unit"),
                        "nuance_note": entry.get("nuance_note", ""),
                        "sources": entry.get("sources", []),
                    }
                )
        return matched

    def check_document(self, doc: NormalizedDocument) -> list[dict[str, Any]]:
        """执行知识库登记的避免写法与并列学院括号套写检查。"""
        findings: list[dict[str, Any]] = []
        for entry in self.entries:
            patterns = entry.get("avoid_patterns") or []
            if not patterns:
                continue
            for rule in patterns:
                pat = rule.get("pattern")
                if not pat:
                    continue
                is_regex = bool(rule.get("is_regex"))
                regex = re.compile(pat) if is_regex else re.compile(re.escape(pat))
                for block in doc.blocks:
                    # 微信/秀米常以 blockquote 作为重点导语或卡片容器，仅跳过代码块。
                    if block.role == "code" or block.extra.get("is_code"):
                        continue
                    text = block.text
                    for m in regex.finditer(text):
                        # 跳过明确处于“避免写成/误写”举例说明后的自指片段
                        before_ctx = text[max(0, m.start() - 14) : m.start()]
                        if re.search(r"误写|误称|避免写|不宜写|错误写法", before_ctx):
                            continue
                        replacement = rule.get("replacement")
                        reason = rule.get("reason") or entry.get("nuance_note") or "核对专名规范写法"
                        # 针对少年班学院括号套写英才班给出更精确的替换提示
                        if entry["entity_id"] == "ustc.college.sgy" and m.lastindex and m.lastindex >= 2:
                            nested_college = m.group(1) or ""
                            nested_class = (m.group(2) or "").strip()
                            if nested_class:
                                matched_cls = self.find_by_term(nested_class)
                                full_cls = matched_cls["canonical"] if matched_cls else nested_class
                                replacement = f"少年班学院，入选{full_cls}"
                                reason = (
                                    f"「少年班学院」与「{nested_college}」为中国科大并列一级学院，"
                                    f"用括号套写易造成隶属关系歧义；正式报道建议写作「少年班学院，入选{full_cls}」，"
                                    f"个人简历语境亦可写「少年班学院{nested_class}」"
                                )
                        findings.append(
                            {
                                "entity_id": entry["entity_id"],
                                "canonical": entry.get("canonical", ""),
                                "category": "ustc_college_hierarchy"
                                if entry["entity_id"] == "ustc.college.sgy"
                                else "ustc_entity_term",
                                "block": block,
                                "span": m.span(),
                                "matched": m.group(0),
                                "replacement": replacement,
                                "reason": reason,
                                "severity": rule.get("severity", "minor"),
                                "nuance_note": entry.get("nuance_note", ""),
                                "sources": entry.get("sources", []),
                            }
                        )
        return findings

    def extract_unverified_entities(self, doc: NormalizedDocument, *, max_items: int = 35) -> list[dict[str, Any]]:
        """抽取稿中尚未入库（或仍为candidate）的专业名词、院系/实验室、英才班与嘉宾头衔，
        生成结构化核验队列，交由任意AI代理查证并按需回写知识库。"""
        candidates: dict[str, dict[str, Any]] = {}

        def register(term: str, entity_type: str, block, verify_focus: str) -> None:
            cleaned = _clean_term_prefix(term)
            if len(cleaned) < 2 or len(cleaned) > 36:
                return
            if entity_type == "college_or_lab" and cleaned in _STOP_ORG_TERMS:
                return
            if entity_type == "elite_or_program" and cleaned in _STOP_PROGRAM_TERMS:
                return
            if entity_type == "technical_term" and cleaned.upper() in _STOP_ACRONYMS:
                return
            kb_entry = self.find_by_term(cleaned)
            # 知识库中已确认（confirmed）的标准实体无需重复排队核查，但保留在 kb_matches 中供上下文参考
            if kb_entry and kb_entry.get("status") == "confirmed" and entity_type != "bracket_hierarchy":
                return
            key = cleaned.lower()
            pos = block.text.find(cleaned)
            if pos >= 0:
                ctx_snippet = block.text[max(0, pos - 24) : min(len(block.text), pos + len(cleaned) + 32)]
            else:
                ctx_snippet = block.text[:90]
            if key not in candidates:
                candidates[key] = {
                    "term": cleaned,
                    "entity_type": entity_type,
                    "in_kb": kb_entry is not None,
                    "kb_entry_id": kb_entry["entity_id"] if kb_entry else None,
                    "kb_status": kb_entry.get("status") if kb_entry else None,
                    "occurrences": 1,
                    "sample_block_id": block.block_id,
                    "sample_paragraph_index": block.paragraph_index,
                    "sample_context": ctx_snippet,
                    "verify_focus": (
                        "知识库中当前为 candidate，请结合官方页面核实后决定是否转 confirmed"
                        if kb_entry
                        else verify_focus
                    ),
                }
            else:
                candidates[key]["occurrences"] += 1

        for block in doc.blocks:
            text = block.text.strip()
            if not text or block.extra.get("provenance") == "account_template_footer":
                continue
            for m in _RE_BRACKET_ENTITY.finditer(text):
                register(
                    m.group(0),
                    "bracket_hierarchy",
                    block,
                    "核实并列学院与跨院培养项目关系，避免括号嵌套造成隶属误读",
                )
            for m in _RE_NAMED_ELITE.finditer(text):
                register(
                    m.group(0),
                    "elite_or_program",
                    block,
                    "核实官方全称、主办/依托学院及与少年班学院等跨院培养口径",
                )
            for m in _RE_GENERIC_ELITE.finditer(text):
                term = m.group(0)
                if _RE_ELITE_NOISE.search(term):
                    continue
                register(
                    term,
                    "elite_or_program",
                    block,
                    "核实官方全称、主办/依托学院及与少年班学院等跨院培养口径",
                )
            for m in _RE_COLLEGE_OR_LAB.finditer(text):
                register(
                    m.group(0),
                    "college_or_lab",
                    block,
                    "核实学院/实验室/组织的现行官方全称与隶属单位",
                )
            for m in _RE_PERSON_TITLE.finditer(text):
                name = m.group("name") or m.group("name2") or ""
                title = m.group("title") or m.group("title2") or ""
                if not name or _RE_NON_PERSON_FRAG.search(name):
                    continue
                register(
                    f"{name}{title}",
                    "person_title",
                    block,
                    "对照院系官网/活动通知核实人物姓名拼写、现任职称/职务与履历表述",
                )
            for m in _RE_GUEST_INTRO.finditer(text):
                name = m.group(1)
                if not name or _RE_NON_PERSON_FRAG.search(name):
                    continue
                register(
                    name,
                    "person_title",
                    block,
                    "对照官方主页或本期活动材料核实主讲嘉宾姓名、院系与职称",
                )
            for m in _RE_TECH_OR_VENUE.finditer(text):
                tok = m.group(0)
                if len(tok) < 3 or tok.isdigit() or tok.upper() in _STOP_ACRONYMS:
                    continue
                # 跳过 URL 残留或十六进制串
                if re.fullmatch(r"[0-9a-fA-F]{6,}", tok):
                    continue
                register(
                    tok,
                    "technical_term",
                    block,
                    "核实专业术语/模型/顶会/平台名称的大小写拼写与事实准确性",
                )

        # 优先级：括号层级 > 英才班 > 嘉宾头衔 > 院系实验室 > 专业术语
        priority = {
            "bracket_hierarchy": 0,
            "elite_or_program": 1,
            "person_title": 2,
            "college_or_lab": 3,
            "technical_term": 4,
        }
        ordered = sorted(
            candidates.values(),
            key=lambda x: (priority.get(x["entity_type"], 9), -x["occurrences"], x["term"]),
        )
        return ordered[:max_items]

    def upsert_entry(self, entry: dict[str, Any], *, save_disk: bool = True) -> dict[str, Any]:
        """新增或合并一条专名知识库词条并原子写回JSON文件。"""
        for req in ("entity_id", "category", "canonical"):
            if not str(entry.get(req) or "").strip():
                raise ValueError(f"知识库词条缺少必填字段: {req}")
        today = datetime.now(timezone.utc).date().isoformat()
        normalized = {
            "entity_id": str(entry["entity_id"]).strip(),
            "category": str(entry["category"]).strip(),
            "canonical": str(entry["canonical"]).strip(),
            "short_names": list(
                dict.fromkeys(str(x).strip() for x in (entry.get("short_names") or []) if str(x).strip())
            ),
            "english_name": entry.get("english_name"),
            "parent_unit": entry.get("parent_unit"),
            "acceptable_variants": list(
                dict.fromkeys(str(x).strip() for x in (entry.get("acceptable_variants") or []) if str(x).strip())
            ),
            "avoid_patterns": list(entry.get("avoid_patterns") or []),
            "nuance_note": str(entry.get("nuance_note") or "").strip(),
            "tags": list(dict.fromkeys(str(x).strip() for x in (entry.get("tags") or []) if str(x).strip())),
            "status": entry.get("status")
            if entry.get("status") in ("confirmed", "candidate", "retired")
            else "candidate",
            "verified_on": entry.get("verified_on") or today,
            "sources": list(entry.get("sources") or []),
        }
        if normalized["canonical"] not in normalized["acceptable_variants"]:
            normalized["acceptable_variants"].insert(0, normalized["canonical"])

        # 若已有同 entity_id 或同 canonical 词条，合并列表字段而非粗暴覆盖
        existing_idx = next(
            (
                idx
                for idx, item in enumerate(self.entries)
                if item.get("entity_id") == normalized["entity_id"] or item.get("canonical") == normalized["canonical"]
            ),
            None,
        )
        if existing_idx is not None:
            old = dict(self.entries[existing_idx])
            merged = dict(old)
            merged["canonical"] = normalized["canonical"]
            merged["category"] = normalized["category"] or old.get("category", "general")
            if normalized["english_name"]:
                merged["english_name"] = normalized["english_name"]
            if normalized["parent_unit"]:
                merged["parent_unit"] = normalized["parent_unit"]
            if normalized["nuance_note"]:
                merged["nuance_note"] = normalized["nuance_note"]
            # confirmed 不被 candidate 降级
            if old.get("status") != "confirmed" or normalized["status"] == "confirmed":
                merged["status"] = normalized["status"]
            merged["verified_on"] = normalized["verified_on"]
            for list_field in ("short_names", "acceptable_variants", "tags"):
                merged[list_field] = list(dict.fromkeys([*(old.get(list_field) or []), *normalized[list_field]]))
            old_patterns = list(old.get("avoid_patterns") or [])
            seen_pats = {p.get("pattern") for p in old_patterns if isinstance(p, dict)}
            for p in normalized["avoid_patterns"]:
                if isinstance(p, dict) and p.get("pattern") not in seen_pats:
                    old_patterns.append(p)
                    seen_pats.add(p.get("pattern"))
            merged["avoid_patterns"] = old_patterns
            old_sources = list(old.get("sources") or [])
            seen_urls = {(s.get("title"), s.get("url")) for s in old_sources if isinstance(s, dict)}
            for s in normalized["sources"]:
                if isinstance(s, dict) and (s.get("title"), s.get("url")) not in seen_urls:
                    old_sources.append(s)
                    seen_urls.add((s.get("title"), s.get("url")))
            merged["sources"] = old_sources
            self.entries[existing_idx] = merged
            result = merged
        else:
            self.entries.append(normalized)
            result = normalized

        self.data["entries"] = self.entries
        self.data["updated_on"] = today
        if save_disk:
            write_data(self.data, self.path)
        return result


def validate_kb(path: str | Path | None = None) -> list[str]:
    """校验知识库JSON结构、重复ID和正则可编译性。"""
    kb_path = resolve_kb_path(path)
    if not kb_path.is_file():
        return [f"知识库文件不存在: {kb_path}"]
    errors: list[str] = []
    try:
        data = json.loads(kb_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"知识库JSON解析失败: {exc}"]
    if not isinstance(data, dict):
        return ["知识库顶层须为对象"]
    entries = data.get("entries")
    if not isinstance(entries, list):
        return ["entries 字段须为数组"]
    seen_ids: set[str] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entries[{idx}] 不是对象")
            continue
        eid = entry.get("entity_id")
        if not isinstance(eid, str) or not eid.strip():
            errors.append(f"entries[{idx}] 缺少 entity_id")
        elif eid in seen_ids:
            errors.append(f"重复 entity_id: {eid}")
        else:
            seen_ids.add(eid)
        if not isinstance(entry.get("canonical"), str) or not entry["canonical"].strip():
            errors.append(f"{eid or idx} 缺少 canonical")
        if entry.get("status") not in ("confirmed", "candidate", "retired"):
            errors.append(f"{eid or idx} status 无效: {entry.get('status')}")
        patterns = entry.get("avoid_patterns", [])
        if not isinstance(patterns, list):
            errors.append(f"entries[{idx}] avoid_patterns 须为数组")
            continue
        for p in patterns:
            if not isinstance(p, dict) or not isinstance(p.get("pattern"), str) or not p["pattern"]:
                errors.append(f"{eid or idx} avoid_patterns 含无效项")
                continue
            if p.get("is_regex"):
                try:
                    re.compile(p["pattern"])
                except re.error as exc:
                    errors.append(f"{eid or idx} 正则无效 ({p['pattern']}): {exc}")
    return errors
