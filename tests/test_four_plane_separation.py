"""验证四平面分离（代码仓 / 业务工作区 / 本机配置 / XDG 运行态）与 doctor/workspace CLI。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from editorial_review import cli
from editorial_review.paths import (
    WORKSPACE_MARKER,
    describe_planes,
    resolve_kb_path,
    resolve_rules_dir,
    resolve_state_dir,
    resolve_workspace_dir,
)


def test_four_plane_precedence_and_workspace_bind(tmp_path, monkeypatch, capsys):
    cfg_dir = tmp_path / "cfg"
    state_dir = tmp_path / "state"
    ws_dir = tmp_path / "business_ws"
    (ws_dir / "规范库" / "knowledge").mkdir(parents=True)
    (ws_dir / "规范库" / "registry.json").write_text('{"profiles": []}', encoding="utf-8")
    (ws_dir / "规范库" / "knowledge" / "ustc_entities.json").write_text(
        '{"schema_version": 1, "entries": []}', encoding="utf-8"
    )
    (ws_dir / WORKSPACE_MARKER).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rules_dir": "规范库",
                "kb_path": "规范库/knowledge/ustc_entities.json",
                "cases_dir": "cases",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("EDITORIAL_WORKSPACE_DIR", raising=False)
    monkeypatch.delenv("EDITORIAL_RULES_DIR", raising=False)
    monkeypatch.delenv("EDITORIAL_KB_PATH", raising=False)
    monkeypatch.delenv("EDITORIAL_ARCHIVE_DIR", raising=False)
    monkeypatch.setenv("EDITORIAL_STATE_DIR", str(state_dir))
    monkeypatch.chdir(tmp_path)

    # 通过 CLI 绑定本机工作区到 ~/.config/ustc-editorial-review/config.json（0600 私有）
    rc = cli.main(["workspace", "bind", str(ws_dir)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["bound"] is True
    if sys.platform != "win32":  # Windows 无 POSIX 权限位
        assert Path(out["config_file"]).stat().st_mode & 0o777 == 0o600

    assert resolve_workspace_dir() == ws_dir.resolve()
    assert resolve_rules_dir() == (ws_dir / "规范库").resolve()
    assert resolve_kb_path() == (ws_dir / "规范库" / "knowledge" / "ustc_entities.json").resolve()
    assert resolve_state_dir() == state_dir.resolve()

    planes = describe_planes()
    assert planes["state_plane"]["separated_from_workspace"] is True
    assert planes["workspace_plane"]["manifest_exists"] is True

    # 环境变量优先级高于 config.json
    other_rules = tmp_path / "override_rules"
    other_rules.mkdir()
    monkeypatch.setenv("EDITORIAL_RULES_DIR", str(other_rules))
    assert resolve_rules_dir() == other_rules.resolve()
