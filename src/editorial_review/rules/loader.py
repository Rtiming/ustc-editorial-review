"""组合规则包并冻结本次实际读取的文件版本。"""

import hashlib
import json
from dataclasses import dataclass, field

from ..models import VALID_DIMENSIONS, VALID_EXECUTORS, VALID_SEVERITIES
from ..paths import resolve_rules_dir

DEFAULT_RULES = resolve_rules_dir()


@dataclass
class LoadedRule:
    rule_id: str
    revision: str
    profile_id: str
    profile_revision: str
    layer: str
    check_ref: str
    mode: str
    severity: str
    dimension: str
    status: str
    authority: str
    statement: str
    params: dict
    source_refs: list
    fix_effort: str = "local_edit"
    category: str = ""

    @property
    def rule_ref(self):
        return f"{self.profile_id}@{self.profile_revision}/{self.rule_id}@{self.revision}"

    @property
    def fine_severity(self):
        return self.severity


@dataclass
class RuleBundle:
    rules: list[LoadedRule] = field(default_factory=list)
    profiles_applied: list[dict] = field(default_factory=list)
    profile_conflicts: list[dict] = field(default_factory=list)
    target_platform: str = "wechat_mp"
    document_kind: str = "general"
    organization: str | None = None
    rules_dir: str = ""


def infer_dimension(ref):
    if ref.startswith("visual."):
        return "layout_visual"
    if any(x in ref for x in ("political", "induced", "copyright", "external_links")):
        return "compliance"
    if any(x in ref for x in (".fact.", ".date.", ".logic.", ".residue.")):
        return "fact"
    if ref.startswith(("human.", "offline.meta", "offline.ingest", "offline.links")):
        return "release_readiness"
    return "language"


def load_rule_bundle(
    rules_dir=None,
    profile_ids=None,
    *,
    target_platform="wechat_mp",
    document_kind="general",
    organization=None,
):
    root = resolve_rules_dir(rules_dir)
    profiles = json.loads((root / "registry.json").read_text(encoding="utf-8"))["profiles"]
    index = {}
    latest = {}
    for entry in profiles:
        pid = entry["profile_id"]
        key = f"{pid}@{entry['revision']}"
        if key in index:
            raise ValueError(f"重复规则包 {key}")
        index[key] = entry
        if entry.get("status") not in {"archived", "deprecated", "superseded"}:
            latest[pid] = key
    bundle = RuleBundle(
        target_platform=target_platform,
        document_kind=document_kind,
        organization=organization,
        rules_dir=str(root),
    )
    visited, visiting, merged, definitions, org_defs = set(), set(), {}, {}, {}

    def _is_universal_base_profile(key_ref: str) -> bool:
        ent = index[key_ref]
        if ent["layer"] == "platform":
            return True
        if ent["layer"] != "common":
            return False
        prof_data = json.loads((root / ent["path"]).read_text(encoding="utf-8"))
        # 绑定了特定高校/机构的 common 扩展包（如 ustc_campus_media）仅在显式引用或被对应组织包 extends 时加载，
        # 默认无 --org 审稿保持纯通用中文新媒体规则，不把单一学校口径强加给所有用户。
        return not bool((prof_data.get("scope") or {}).get("institution"))

    selected = (
        list(profile_ids)
        if profile_ids is not None
        else [key for key in latest.values() if _is_universal_base_profile(key)]
    )
    org_ref = organization
    if organization and organization not in latest and organization not in index:
        matches = [
            key
            for key in latest.values()
            if index[key]["layer"] == "organization"
            and organization
            in json.loads((root / index[key]["path"]).read_text(encoding="utf-8"))
            .get("scope", {})
            .get("organizations", [])
        ]
        if len(matches) != 1:
            raise ValueError(f"组织未匹配唯一规则包 {organization}")
        org_ref = matches[0]
    if org_ref:
        selected.append(org_ref)
    frozen = {}

    def applicable(scope):
        return all(
            not scope.get(k) or v in scope[k]
            for k, v in (("platforms", target_platform), ("document_kinds", document_kind))
        )

    def visit(ref, explicit=False):
        key = latest.get(ref, ref)
        if key in visiting:
            raise ValueError(f"规则继承循环 {key}")
        if key in visited:
            return
        if key not in index:
            raise ValueError(f"未注册规则包 {ref}")
        entry = index[key]
        path = root / entry["path"]
        raw = path.read_bytes()
        data = json.loads(raw)
        pid, rev, layer = (data[k] for k in ("profile_id", "revision", "layer"))
        if (pid, rev, layer) != tuple(entry[k] for k in ("profile_id", "revision", "layer")):
            raise ValueError(f"注册表与文件不一致 {key}")
        scope = data.get("scope", {})
        if not applicable(scope):
            if explicit:
                raise ValueError(f"规则包不适用于当前渠道或体裁 {key}")
            return
        visiting.add(key)
        for parent in data.get("extends", []):
            visit(parent)
        visiting.remove(key)
        visited.add(key)
        if pid in frozen and frozen[pid] != rev:
            bundle.profile_conflicts.append(dict(profile_id=pid, versions=[frozen[pid], rev]))
        frozen[pid] = rev
        bundle.profiles_applied.append(
            dict(
                profile_id=pid,
                revision=rev,
                layer=layer,
                status=data["status"],
                sha256=hashlib.sha256(raw).hexdigest(),
                path=entry["path"],
            )
        )
        for item in data["rules"]:
            if not applicable(item.get("scope_override", {})):
                continue
            rid, ref = item["rule_id"], item["check_ref"]
            mode = {
                "offline": "deterministic_offline",
                "semantic": "semantic_llm",
                "human_visual": "render_visual" if ref.startswith("visual.") else "human_gate",
            }.get(item["mode"], item["mode"])
            severity = item.get("fine_severity") or item["severity"]
            severity = {"warning": "minor"}.get(severity, severity)
            dimension = item.get("dimension") or infer_dimension(ref)
            if mode not in VALID_EXECUTORS or severity not in VALID_SEVERITIES or dimension not in VALID_DIMENSIONS:
                raise ValueError(f"无效执行器、严重度或维度 {rid}")
            rule = LoadedRule(
                rid,
                item.get("revision", rev),
                pid,
                rev,
                layer,
                ref,
                mode,
                severity,
                dimension,
                item["status"],
                item["authority"],
                item["statement"],
                item.get("params", {}),
                item.get("source_refs", []),
                item.get("fix_effort", "local_edit"),
                item.get("category", ""),
            )
            old = merged.get(rid)
            prior_org = org_defs.get(rid)
            if layer == "organization":
                org_defs.setdefault(rid, (rule, item))

            def protected(candidate):
                return (
                    candidate.authority in ("platform_hard_rule", "law_or_policy") and candidate.severity == "blocker"
                )

            if old and definitions[rid] != item and (protected(old) or protected(rule)):
                bundle.profile_conflicts.append(
                    dict(
                        rule_id=rid,
                        rules=[old.rule_ref, rule.rule_ref],
                        definitions=[definitions[rid], item],
                    )
                )
                if protected(old):
                    # 仍比较组织包的原始定义，防止二者都被平台包拦截时遗漏组织间争议。
                    if prior_org and layer == "organization" and prior_org[1] != item:
                        bundle.profile_conflicts.append(
                            dict(
                                rule_id=rid,
                                rules=[prior_org[0].rule_ref, rule.rule_ref],
                                definitions=[prior_org[1], item],
                            )
                        )
                    continue
            if prior_org and layer == "organization" and prior_org[1] != item:
                bundle.profile_conflicts.append(
                    dict(
                        rule_id=rid,
                        rules=[prior_org[0].rule_ref, rule.rule_ref],
                        definitions=[prior_org[1], item],
                    )
                )
                if not protected(rule):
                    continue
            merged[rid], definitions[rid] = rule, item

    for ref in selected:
        visit(ref, ref == org_ref or profile_ids is not None)
    bundle.rules = list(merged.values())
    return bundle
