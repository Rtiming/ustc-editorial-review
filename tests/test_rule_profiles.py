import json
import re
from copy import deepcopy
from html import unescape
from pathlib import Path
from urllib.parse import unquote

import pytest
from jsonschema import Draft202012Validator

from editorial_review.paths import resolve_rules_dir

MODULE_ROOT = Path(__file__).resolve().parents[1]
LIBRARY = resolve_rules_dir()
PROFILE_PATHS = sorted((LIBRARY / "profiles").glob("*.json")) if (LIBRARY / "profiles").is_dir() else []
PROFILE_V2_FIELDS = {"dimension", "category", "fine_severity", "fix_effort"}
CHECK_REFS = {
    "offline.meta.title_and_digest",
    "offline.meta.cover_and_author",
    "offline.meta.original_and_aigc",
    "offline.meta.footer_credits",
    "offline.ingest.wx_preview_safety",
    "offline.text.punctuation_gbt15834",
    "offline.text.numbers_and_units_gbt15835",
    "offline.text.typos_and_punctuation",
    "offline.text.readability_and_length",
    "offline.text.journal_and_citation_style",
    "offline.text.direct_quote_and_prose",
    "offline.dict.political_and_sensitive_guard",
    "offline.dict.student_club_names",
    "offline.dict.ustc_names_and_terms",
    "offline.dict.ustc_entities_and_terms",
    "offline.dict.org_terminology",
    "offline.dict.yzjt_naming_and_places",
    "offline.dict.qckd_liuyou_terms",
    "offline.date.weekday_consistency",
    "offline.residue.placeholders_and_old_issue",
    "offline.regex.external_links_and_contacts",
    "offline.links.hidden_and_actionable_entry",
    "offline.logic.claimed_sorting_order",
    "offline.fact.reference_notice_cross_check",
    "visual.render.text_overlap",
    "visual.render.overflow_and_clipping",
    "visual.render.font_hierarchy",
    "visual.render.contrast_light_dark",
    "visual.render.darkmode_assets_and_bg",
    "visual.render.images_and_qr",
    "visual.render.animations_and_dynamic",
    "visual.render.whitespace_and_layout",
    "visual.mobile_render_and_captions",
}
SENSITIVE_PARAMETER = re.compile(
    r"""(?ix)\b(?:tempkey|sharer_shareinfo(?:_first)?)"""
    r"""(?:\s*=\s*["']?[^\s"'&<>`\])}#;]"""
    r"""|["']?\s*:\s*["'][^\s"'])"""
)
ESCAPED_CHARACTER = re.compile(r"\\(?:u([\da-fA-F]{4})|x([\da-fA-F]{2}))")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def registry():
    return read_json(LIBRARY / "registry.json")


@pytest.fixture(scope="module")
def validator(registry):
    schema = read_json(LIBRARY / registry["schema_path"])
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.mark.parametrize("path", PROFILE_PATHS, ids=lambda path: path.stem)
def test_profile_matches_schema(validator, path):
    validator.validate(read_json(path))


def test_v1_profile_remains_valid(validator):
    profile = read_json(LIBRARY / "profiles" / "common_editorial.json")
    profile["schema_version"] = 1
    profile["rules"] = deepcopy(profile["rules"][:8])
    legacy_modes = {
        "deterministic_offline": "offline",
        "semantic_llm": "semantic",
        "human_gate": "human_visual",
    }
    for rule in profile["rules"]:
        rule["mode"] = legacy_modes[rule["mode"]]
        for field in PROFILE_V2_FIELDS:
            rule.pop(field)
    profile["sources"] = [source for source in profile["sources"] if source["kind"] != "national_standard"]
    validator.validate(profile)
    profile["rules"][0]["unrecognized_field"] = True
    assert not validator.is_valid(profile)


@pytest.fixture(scope="module")
def registered_profiles(registry):
    entries = registry["profiles"] + registry["templates"]
    assert entries, "规则包注册表为空"
    paths = set()
    profiles = {}
    for entry in entries:
        path = LIBRARY / entry["path"]
        assert path.is_file(), entry["path"]
        assert path not in paths, entry["path"]
        paths.add(path)

        profile = read_json(path)
        for field in ("profile_id", "revision", "title", "layer", "status"):
            assert entry[field] == profile[field], (entry["path"], field)
        ref = f"{entry['profile_id']}@{entry['revision']}"
        assert ref not in profiles, ref
        profiles[ref] = profile

    assert paths == set(PROFILE_PATHS)
    return profiles


def test_registry_matches_all_profiles(registered_profiles):
    assert registered_profiles


def test_inheritance_resolves_without_cycles(registered_profiles):
    visited = set()

    def visit(ref, route):
        assert ref in registered_profiles, f"父包未登记或版本不符: {ref}"
        assert ref not in route, " -> ".join((*route, ref))
        if ref in visited:
            return
        for parent in registered_profiles[ref]["extends"]:
            visit(parent, (*route, ref))
        visited.add(ref)

    for ref in registered_profiles:
        visit(ref, ())


@pytest.mark.parametrize("path", PROFILE_PATHS, ids=lambda path: path.stem)
def test_rule_ids_and_local_sources(path):
    profile = read_json(path)
    source_ids = [source["source_id"] for source in profile["sources"]]
    assert len(source_ids) == len(set(source_ids)), profile["profile_id"]
    rule_ids = set()
    for rule in profile["rules"]:
        rule_id = rule["rule_id"]
        assert rule_id not in rule_ids, rule_id
        assert set(rule["source_refs"]) <= set(source_ids), rule_id
        rule_ids.add(rule_id)


def test_standard_check_references(registered_profiles):
    prefixes = {
        "deterministic_offline": ("offline.",),
        "render_visual": ("visual.render.",),
        "semantic_llm": ("semantic.",),
        "human_gate": ("human.", "visual.mobile_render_and_captions"),
    }
    seen = set()
    for profile in registered_profiles.values():
        for rule in profile["rules"]:
            ref = rule["check_ref"]
            assert ref.startswith(prefixes[rule["mode"]]), rule["rule_id"]
            if ref.startswith(("offline.", "visual.")):
                assert ref in CHECK_REFS, rule["rule_id"]
                seen.add(ref)
    assert seen == CHECK_REFS


def test_sensitive_wechat_parameter_values_are_absent():
    paths = sorted(path for path in LIBRARY.rglob("*") if path.suffix in {".md", ".json"})
    paths.extend(sorted((MODULE_ROOT / "tests").rglob("*.py")))
    for path in paths:
        payload = path.read_text(encoding="utf-8")
        while True:
            if SENSITIVE_PARAMETER.search(payload):
                pytest.fail(f"{path} 含敏感参数赋值", pytrace=False)
            decoded = unescape(unquote(payload))
            decoded = ESCAPED_CHARACTER.sub(lambda match: chr(int(match.group(1) or match.group(2), 16)), decoded)
            if decoded == payload:
                break
            payload = decoded
