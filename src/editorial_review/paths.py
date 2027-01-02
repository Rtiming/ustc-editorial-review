"""12-Factor + XDG 四平面路径解析器（代码仓 / 业务工作区 / 本机私有运行态 / 本机配置）。

核心原则（大厂标准工程分离）：
1. 代码仓只放源码、测试、工程契约与可公开的基线规范库（`baseline_rules/`），不存任何业务案件或运行态；
2. 业务工作区（任意目录，含 `editorial.workspace.json`）只放 `规范库/`、`cases/`、`research/`，可由使用者自行跨设备同步，零代码、零缓存、零凭据；
3. 本机私有运行态默认落 XDG 标准目录（macOS/Linux: `~/.local/state/ustc-editorial-review`，Windows: `%LOCALAPPDATA%/ustc-editorial-review`），存放 SQLite、0600 刷新句柄与浏览器 Profile，永不进 Git 或 Syncthing；
4. 代码中零硬编码任何设备路径或私人服务地址，各机通过 `~/.config/ustc-editorial-review/config.json`（或环境变量 / CLI 参数）各自绑定本机工作区与可选外部 MCP 桥接命令。
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

APP_NAME = "editorial-review"
LEGACY_APP_NAME = "ustc-editorial-review"
WORKSPACE_MARKER = "editorial.workspace.json"


def package_root() -> Path:
    """返回已安装 `editorial_review` 包目录（即 `src/editorial_review`）。"""
    return Path(__file__).resolve().parent


def repo_root() -> Path:
    """返回代码仓根目录（兼容 src/ 布局与旧平铺布局）。"""
    pkg = package_root()
    if pkg.parent.name == "src":
        return pkg.parent.parent
    return pkg.parent


def config_dir() -> Path:
    """本机私有配置目录（XDG_CONFIG_HOME / APPDATA，平滑兼容旧 ustc-editorial-review 目录）。"""
    override = os.environ.get("EDITORIAL_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData/Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    primary = (base / APP_NAME).resolve()
    legacy = (base / LEGACY_APP_NAME).resolve()
    if not primary.exists() and legacy.exists():
        return legacy
    return primary


def config_file() -> Path:
    return config_dir() / "config.json"


def load_machine_config(*, strict: bool = False) -> dict[str, Any]:
    path = config_file()
    try:
        if path.is_symlink():
            raise ValueError("配置文件为链接")
        raw = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("顶层须为对象")
        for key in ("workspace_dir", "state_dir"):
            if key in data and not isinstance(data[key], str):
                raise ValueError(f"{key} 须为路径字符串")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(f"本机配置无法读取，保留原文件。请核对 {path} 并从确认过的副本恢复") from exc
        return {}


def baseline_rules_dir() -> Path:
    """返回随包发布的公开基线规范库目录（未绑定业务工作区时的默认规则来源）。"""
    return package_root() / "baseline_rules"


def split_command(raw: str) -> list[str]:
    """把命令字符串切成参数列表；Windows 下保留路径中的反斜杠，并去掉整段包裹的引号。"""
    if sys.platform == "win32":
        parts = shlex.split(raw, posix=False)
        return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
    return shlex.split(raw)


def resolve_bridge_command(env_keys: tuple[str, ...], config_key: str) -> list[str] | None:
    """解析可选外部 MCP 桥接命令：环境变量优先，其次本机配置；均未配置时返回 None（通道视为未启用）。

    本机配置可写字符串（按 shell 规则切分）或字符串数组，例如
    `{"brain_mcp_cmd": ["ssh", "my-host", "python3", "/path/to/gateway.py"]}`。
    """
    for key in env_keys:
        raw = os.environ.get(key, "").strip()
        if raw:
            return split_command(raw)
    value = load_machine_config().get(config_key)
    if isinstance(value, str) and value.strip():
        return split_command(value.strip())
    if isinstance(value, list) and value and all(isinstance(x, str) and x for x in value):
        return list(value)
    return None


def save_machine_config(data: dict[str, Any]) -> Path:
    cdir = config_dir()
    cdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(cdir, 0o700)
    except OSError:
        pass
    target = config_file()
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return target


def _default_kb_in_rules(rules: Path) -> Path:
    neutral = (rules / "knowledge" / "entities.json").resolve()
    if neutral.is_file():
        return neutral
    return (rules / "knowledge" / "ustc_entities.json").resolve()


def _legacy_workspace(root: Path) -> bool:
    # “规范库/registry.json”也被其他业务使用。无专用清单时还需审稿专名库。
    rules = root / "规范库"
    return (rules / "registry.json").is_file() and (
        (rules / "knowledge" / "entities.json").is_file() or (rules / "knowledge" / "ustc_entities.json").is_file()
    )


def _discover_workspace_from_cwd(start: Path | None = None) -> Path | None:
    cur = (start or Path.cwd()).resolve()
    for parent in (cur, *cur.parents):
        if (parent / WORKSPACE_MARKER).is_file():
            return parent
        if _legacy_workspace(parent):
            return parent
    return None


def resolve_workspace_dir(explicit: str | Path | None = None) -> Path | None:
    """按 12-Factor 优先级解析业务工作区目录。"""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_ws = os.environ.get("EDITORIAL_WORKSPACE_DIR", "").strip()
    if env_ws:
        return Path(env_ws).expanduser().resolve()
    cwd_ws = _discover_workspace_from_cwd()
    if cwd_ws is not None:
        return cwd_ws
    cfg_ws = str(load_machine_config().get("workspace_dir") or "").strip()
    if cfg_ws:
        return Path(cfg_ws).expanduser().resolve()
    legacy = repo_root()
    if _legacy_workspace(legacy):
        return legacy
    return None


def _workspace_manifest(ws: Path | None) -> dict[str, Any]:
    if ws is None:
        return {}
    marker = ws / WORKSPACE_MARKER
    if not marker.is_file():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def workspace_files(ws: Path) -> tuple[Path, Path]:
    """按指定工作区自身的清单解析两份输入，不受调用目录和环境覆盖影响。"""
    manifest = _workspace_manifest(ws)
    rules = (ws / str(manifest.get("rules_dir") or "规范库")).resolve()
    kb = str(manifest.get("kb_path") or "").strip()
    return rules, (ws / kb).resolve() if kb else _default_kb_in_rules(rules)


def check_workspace_binding(ws: Path) -> None:
    if (ws / WORKSPACE_MARKER).exists() and not _workspace_manifest(ws):
        raise ValueError(f"审稿工作区清单无效：{ws / WORKSPACE_MARKER}")
    rules, kb = workspace_files(ws)
    for source in (rules / "registry.json", kb):
        if not source.is_file():
            raise ValueError(f"审稿工作区缺少文件，保留原绑定：{source}")
    from .knowledge import validate_kb
    from .rules.schema_check import validate_rules

    errors = validate_rules(rules) + validate_kb(kb)
    if errors:
        raise ValueError("审稿输入校验失败，保留原绑定。" + "、".join(errors[:3]))


def resolve_rules_dir(explicit: str | Path | None = None) -> Path:
    """解析业务规范库根目录（SSOT 位于工作区 `规范库/`）。"""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_rules = os.environ.get("EDITORIAL_RULES_DIR", "").strip()
    if env_rules:
        return Path(env_rules).expanduser().resolve()
    ws = resolve_workspace_dir()
    if ws is not None:
        return workspace_files(ws)[0]
    return baseline_rules_dir().resolve()


def resolve_kb_path(explicit: str | Path | None = None) -> Path:
    """解析专名知识库 JSON 路径（优先 entities.json，平滑兼容 ustc_entities.json）。"""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_kb = os.environ.get("EDITORIAL_KB_PATH", "").strip()
    if env_kb:
        return Path(env_kb).expanduser().resolve()
    ws = resolve_workspace_dir()
    if ws is not None:
        manifest_kb = str(_workspace_manifest(ws).get("kb_path") or "").strip()
        if manifest_kb:
            return (ws / manifest_kb).resolve()
    return _default_kb_in_rules(resolve_rules_dir())


def resolve_cases_dir(explicit: str | Path | None = None) -> Path:
    """解析审稿案例输出默认根目录（位于工作区 `cases/`）。"""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    ws = resolve_workspace_dir()
    if ws is not None:
        rel = str(_workspace_manifest(ws).get("cases_dir") or "cases")
        return (ws / rel).resolve()
    return (Path.cwd() / "cases").resolve()


def resolve_workspace_default_org() -> str | None:
    """读取当前业务工作区清单登记的默认组织规则包（`editorial.workspace.json` 的 `default_org`）。"""
    ws = resolve_workspace_dir()
    if ws is None:
        return None
    val = str(_workspace_manifest(ws).get("default_org") or "").strip()
    return val or None


def resolve_state_dir(explicit: str | Path | None = None) -> Path:
    """解析本机私有运行态目录（XDG 标准，永不进 Git 或任何同步盘）。"""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    for env_key in ("EDITORIAL_ARCHIVE_DIR", "EDITORIAL_STATE_DIR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    cfg_state = str(load_machine_config().get("state_dir") or "").strip()
    if cfg_state:
        return Path(cfg_state).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    primary = (base / APP_NAME).resolve()
    legacy = (base / LEGACY_APP_NAME).resolve()
    if not primary.exists() and legacy.exists():
        return legacy
    return primary


def describe_planes() -> dict[str, Any]:
    """输出当前生效的四平面路径与健康检查元数据（供 `editorial-review doctor` 使用）。"""
    ws = resolve_workspace_dir()
    rules = resolve_rules_dir()
    kb = resolve_kb_path()
    state = resolve_state_dir()
    cases = resolve_cases_dir()
    if ws is not None and (ws / WORKSPACE_MARKER).exists() and not _workspace_manifest(ws):
        source = "invalid_manifest"
    elif ws is not None and (rules, kb) == workspace_files(ws):
        source = "workspace"
    elif rules == baseline_rules_dir().resolve() and kb == _default_kb_in_rules(rules):
        source = "baseline"
    else:
        source = "override"
    return {
        "code_plane": {
            "package_root": str(package_root()),
            "repo_root": str(repo_root()),
        },
        "config_plane": {
            "config_file": str(config_file()),
            "config_exists": config_file().is_file(),
        },
        "workspace_plane": {
            "workspace_dir": str(ws) if ws else None,
            "rules_source": source,
            "manifest_exists": bool(ws and (ws / WORKSPACE_MARKER).is_file()),
            "rules_dir": str(rules),
            "rules_exists": (rules / "registry.json").is_file(),
            "kb_path": str(kb),
            "kb_exists": kb.is_file(),
            "cases_dir": str(cases),
        },
        "state_plane": {
            "state_dir": str(state),
            "state_exists": state.is_dir(),
            "draft_db_exists": (state / "draft_archive.sqlite3").is_file(),
            "saved_articles_db_exists": (state / "saved_articles.sqlite3").is_file(),
            "separated_from_workspace": bool(ws is None or not state.is_relative_to(ws)),
        },
    }
