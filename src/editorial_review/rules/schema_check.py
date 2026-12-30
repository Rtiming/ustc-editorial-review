import json
from pathlib import Path

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for


def validate_rules(rules_dir):
    """验证 schema 自身及每一个登记文件，返回可直接定位的错误。"""
    root = Path(rules_dir)
    try:
        registry = json.loads((root / "registry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"registry.json 读取失败 {exc}"]
    if not isinstance(registry, dict):
        return ["registry.json 顶层须为对象"]
    profiles = registry.get("profiles")
    templates = registry.get("templates", [])
    if not isinstance(profiles, list) or not profiles:
        return ["registry.json profiles 须为非空数组"]
    if not isinstance(templates, list):
        return ["registry.json templates 须为数组"]
    schema_path = registry.get("schema_path", "profile.schema.json")
    if not isinstance(schema_path, str) or not schema_path.strip():
        return ["registry.json schema_path 须为文件名"]
    try:
        schema = json.loads((root / schema_path).read_text(encoding="utf-8"))
        if not isinstance(schema, dict) or not isinstance(schema.get("$schema", ""), str):
            return [f"{schema_path} 须为规则校验对象，$schema 须为字符串"]
        cls = validator_for(schema)
        cls.check_schema(schema)
    except SchemaError as exc:
        return [f"{schema_path} {exc.json_path}: {exc.message}"]
    except (OSError, ValueError) as exc:
        return [f"{schema_path} 读取失败 {exc}"]
    errors = []
    versions = set()
    for index, entry in enumerate([*profiles, *templates]):
        label = f"profiles[{index}]" if index < len(profiles) else f"templates[{index - len(profiles)}]"
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            errors.append(f"registry.json {label} 缺少有效文件路径")
            continue
        if index < len(profiles):
            if not all(
                isinstance(entry.get(field), str) and entry[field].strip() for field in ("profile_id", "revision")
            ):
                errors.append(f"registry.json {label} 缺少 profile_id 或 revision")
                continue
            version = (entry["profile_id"], entry["revision"])
            if version in versions:
                errors.append(f"registry.json {label} 重复规则包 {version[0]}@{version[1]}")
            versions.add(version)
        try:
            data = json.loads((root / entry["path"]).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                errors.append(f"{entry['path']} 顶层须为对象")
                continue
            for error in cls(schema).iter_errors(data):
                errors.append(f"{entry['path']} {error.json_path}: {error.message}")
            for key in ("profile_id", "revision", "layer", "status"):
                if key in entry and data.get(key) != entry[key]:
                    errors.append(f"{entry['path']} 注册表字段不符 {key}")
        except (ValueError, OSError) as exc:
            errors.append(f"{entry['path']}: {exc}")
    return errors
