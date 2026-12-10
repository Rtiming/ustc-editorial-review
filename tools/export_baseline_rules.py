"""从本机业务规范库导出可公开的基线规范库（随包发布到 src/editorial_review/baseline_rules/）。

业务规范库里的规则正文可以公开，但来源字段常指向组织内部文件、本机技能文档或个人确认记录。
本脚本按固定规则脱敏这些出处，再用禁用词扫描兜底；任何残留都会让导出失败，不会静默写入。

用法：
    python tools/export_baseline_rules.py --source <业务工作区>/规范库          # 导出
    python tools/export_baseline_rules.py --source <业务工作区>/规范库 --check  # 只比对，不写入
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEFAULT_DEST = REPO / "src" / "editorial_review" / "baseline_rules"
PUBLIC_SCHEMA_ID = (
    "https://github.com/Rtiming/ustc-editorial-review/blob/main/src/editorial_review/baseline_rules/profile.schema.json"
)
INTERNAL_LOCATION = "内部参考资料（未随公开版发布）"

# 精确改写：出处标题、确认人和来源编号中带个人或本机色彩的写法。
TEXT_REPLACEMENTS = {
    "rtime-assistant 公众号抓取与人机验证边界": "公众号抓取与人机验证边界实测记录",
    "rtime-assistant实测边界与官方机制核对": "实测边界与官方机制核对",
    "rtime-wechat-captcha-log": "wechat-captcha-field-log",
    "本地既有技能正本": "既有审校方法文档",
    "国家标准目录与中文公文写作技能": "国家标准目录与中文公文写作规范",
    "本人指令": "组织确认口径",
    "个人去向确认记录": "组织确认记录",
}

# 导出结果中不允许出现的片段（本机路径、私人服务、个人确认等）。
FORBIDDEN = [
    re.compile(p)
    for p in (
        r"~/",
        r"/Volumes/",
        r"/Users/",
        r"/home/",
        r"\.\./\.\./",
        r"(?i)rtime",
        r"(?i)orangepi|orange pi",
        r"ai-skills",
        r"chat://[A-Za-z0-9]",
        r"本人(?:指令|确认|决定|口径|去向)",
        r"(?<![A-Za-z])[A-Za-z]:[\\/]",
    )
]

COPY_GLOBS = ("registry.json", "profile.schema.json", "00_规范总览.md", "profiles/*.json", "knowledge/*.json")


def _is_public_location(value: str, file_path: Path, pack_root: Path) -> bool:
    if value.startswith(("http://", "https://", "<")):
        return True  # 公网链接或模板占位符
    if value.startswith(("~", "/")) or ":" in value.split("/")[0]:
        return False
    target = (file_path.parent / value.split("#", 1)[0]).resolve()
    try:
        target.relative_to(pack_root.resolve())
    except ValueError:
        return False
    return target.exists()


def _sanitize_sources(obj: Any, file_path: Path, pack_root: Path) -> Any:
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if (
                key in ("location", "url")
                and isinstance(value, str)
                and not _is_public_location(value, file_path, pack_root)
            ):
                out[key] = INTERNAL_LOCATION
            else:
                out[key] = _sanitize_sources(value, file_path, pack_root)
        return out
    if isinstance(obj, list):
        return [_sanitize_sources(v, file_path, pack_root) for v in obj]
    return obj


def _replace_text(raw: str) -> str:
    for old, new in TEXT_REPLACEMENTS.items():
        raw = raw.replace(old, new)
    return raw


def export(source: Path, dest: Path) -> list[Path]:
    source = source.resolve()
    if not (source / "registry.json").is_file():
        raise SystemExit(f"不是规范库目录（缺 registry.json）：{source}")
    if source == dest.resolve():
        raise SystemExit("来源与目标相同，拒绝自我覆盖")
    written: list[Path] = []
    for pattern in COPY_GLOBS:
        for src in sorted(source.glob(pattern)):
            rel = src.relative_to(source)
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            raw = _replace_text(src.read_text(encoding="utf-8"))
            if src.suffix == ".json":
                data = json.loads(raw)
                if rel.as_posix() == "registry.json":
                    data["common_references"] = [
                        r for r in data.get("common_references", []) if str(r.get("path", "")).startswith("http")
                    ]
                if rel.as_posix() == "profile.schema.json":
                    data["$id"] = PUBLIC_SCHEMA_ID
                data = _sanitize_sources(data, src, source)
                raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            out.write_text(raw, encoding="utf-8")
            written.append(out)
    problems = []
    for path in written:
        text = path.read_text(encoding="utf-8")
        for pat in FORBIDDEN:
            for m in pat.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                problems.append(f"{path.relative_to(dest)}:{line}: 含禁用片段 {m.group(0)!r}")
    if problems:
        raise SystemExit("基线规范库脱敏未通过：\n" + "\n".join(problems))
    return written


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file()
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", required=True, help="本机业务规范库目录（含 registry.json）")
    ap.add_argument("--dest", default=str(DEFAULT_DEST), help="导出目录，默认 src/editorial_review/baseline_rules")
    ap.add_argument("--check", action="store_true", help="只比对导出结果与现有基线，不写入")
    args = ap.parse_args(argv)
    dest = Path(args.dest)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            export(Path(args.source), Path(tmp))
            same = _tree_digest(Path(tmp)) == _tree_digest(dest)
        print("基线与业务规范库一致" if same else "基线已落后于业务规范库，请重新导出")
        return 0 if same else 1
    with tempfile.TemporaryDirectory() as tmp:
        files = export(Path(args.source), Path(tmp))
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(tmp, dest)
    print(f"已导出 {len(files)} 个文件到 {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
