import json
from pathlib import Path

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for


def validate_rules(rules_dir):
    """验证 schema 自身及每一个登记文件，返回可直接定位的错误。"""
    root = Path(rules_dir)
    registry = json.loads((root / "registry.json").read_text(encoding="utf-8"))
    schema = json.loads((root / registry.get("schema_path", "profile.schema.json")).read_text(encoding="utf-8"))
    cls = validator_for(schema)
    try:
        cls.check_schema(schema)
    except SchemaError as exc:
        return [f"profile.schema.json {exc.json_path}: {exc.message}"]
    errors = []
    for entry in [*registry["profiles"], *registry.get("templates", [])]:
        try:
            data = json.loads((root / entry["path"]).read_text(encoding="utf-8"))
            for error in cls(schema).iter_errors(data):
                errors.append(f"{entry['path']} {error.json_path}: {error.message}")
            for key in ("profile_id", "revision", "layer", "status"):
                if key in entry and data.get(key) != entry[key]:
                    errors.append(f"{entry['path']} 注册表字段不符 {key}")
        except (ValueError, OSError) as exc:
            errors.append(f"{entry['path']}: {exc}")
    return errors
