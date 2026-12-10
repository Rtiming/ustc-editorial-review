import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from ..redaction import SENSITIVE_QUERY_KEYS, redact_text

_KEYS = "|".join(sorted(SENSITIVE_QUERY_KEYS, key=len, reverse=True))
_QUERY = re.compile(rf"""(?i)(\b(?:{_KEYS})\s*(?:=|%3d|\\u003d)\s*)([^&#\s"'<>\\]+)""")
_FIELD = re.compile(rf"""(?i)(\b(?:{_KEYS})['"]?\s*[:=]\s*)(["'])(.*?)\2""")


def clean_text(value):
    return _FIELD.sub(
        lambda m: m[1] + m[2] + "[REDACTED]" + m[2] if m[3] else m[0],
        _QUERY.sub(r"\1[REDACTED]", redact_text(value)),
    )


def clean_data(value):
    # 同一值可能同时出现在链接参数和摘掉参数名的引文内；先收集，再逐字段清洗。
    candidates = set()

    def collect(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k).lower() in SENSITIVE_QUERY_KEYS and isinstance(v, str):
                    candidates.add(v)
                collect(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                collect(v)
        elif isinstance(node, str):
            candidates.update(m[2] for m in _QUERY.finditer(node))
            candidates.update(m[3] for m in _FIELD.finditer(node))

    collect(value)
    secrets = {v for raw in candidates for v in (raw, unquote(raw)) if len(v) >= 8 and "redacted" not in v.lower()}
    pattern = re.compile("|".join(re.escape(x) for x in sorted(secrets, key=len, reverse=True))) if secrets else None

    def scrub(node):
        if isinstance(node, dict):
            return {
                scrub(str(k)): "[REDACTED]" if str(k).lower() in SENSITIVE_QUERY_KEYS and v else scrub(v)
                for k, v in node.items()
            }
        if isinstance(node, (tuple, list)):
            return [scrub(v) for v in node]
        if isinstance(node, str):
            text = clean_text(node)
            return pattern.sub("[REDACTED]", text) if pattern else text
        return node

    return scrub(value)


def save(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(text)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_data(data, path):
    save(path, json.dumps(clean_data(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_json_report(report, path):
    write_data(report.to_dict(), path)


def write_sarif_report(report, path):
    rules = {}
    results = []
    for issue in report.issues:
        rules.setdefault(issue.rule_id, {"id": issue.rule_id, "properties": {"rule_ref": issue.rule_ref}})

        # 段落号不是物理源文件行号，不能制造错误的行批注。
        def sarif_loc(loc):
            label = loc.dom_selector or loc.block_id or loc.field_name or loc.area
            return {"logicalLocations": [{"name": label}], "properties": loc.to_dict()}

        results.append(
            {
                "ruleId": issue.rule_id,
                "level": {"blocker": "error", "major": "error", "minor": "warning"}.get(issue.severity, "note"),
                "message": {"text": f"{issue.issue_id} {issue.title}。{issue.reason}。{issue.suggestion}"},
                "locations": [sarif_loc(issue.location)],
                "relatedLocations": [dict(sarif_loc(rel), id=i) for i, rel in enumerate(issue.related_locations, 1)],
                "partialFingerprints": {"editorial/v1": issue.fingerprint},
                "properties": {
                    "severity": issue.severity,
                    "confidence": issue.confidence,
                    "before": issue.before,
                    "after": issue.after,
                },
            }
        )
    run = {
        "tool": {
            "driver": {
                "name": "editorial_review",
                "version": report.engine_version,
                "rules": list(rules.values()),
            }
        },
        "results": results,
        "properties": {"summary": report.summary, "coverage": report.coverage},
    }
    write_data(
        {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json", "runs": [run]},
        path,
    )
