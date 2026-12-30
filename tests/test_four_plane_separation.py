"""验证四平面分离（代码仓 / 业务工作区 / 本机配置 / XDG 运行态）与 doctor/workspace CLI。"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from editorial_review import cli
from editorial_review.paths import (
    WORKSPACE_MARKER,
    baseline_rules_dir,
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
    shutil.copytree(baseline_rules_dir(), ws_dir / "规范库")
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


def _unbound(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(tmp_path / "config"))
    for key in ("EDITORIAL_WORKSPACE_DIR", "EDITORIAL_RULES_DIR", "EDITORIAL_KB_PATH"):
        monkeypatch.delenv(key, raising=False)


def test_unrelated_registry_cannot_shadow_or_replace_team_workspace(tmp_path, monkeypatch, capsys):
    _unbound(tmp_path, monkeypatch)
    team = tmp_path / "team"
    rules = team / "规范库"
    shutil.copytree(baseline_rules_dir(), rules)
    other = tmp_path / "other"
    (other / "规范库").mkdir(parents=True)
    (other / "规范库" / "registry.json").write_text('{"profiles":[]}', encoding="utf-8")
    monkeypatch.chdir(other / "规范库")
    assert resolve_workspace_dir() is None
    assert cli.main(["workspace", "bind", str(team)]) == 0
    config = Path(json.loads(capsys.readouterr().out)["config_file"])
    original = config.read_bytes()
    assert resolve_workspace_dir() == team.resolve()
    assert cli.main(["workspace", "bind", str(other)]) == 1
    assert "ustc_entities.json" in capsys.readouterr().err
    assert config.read_bytes() == original
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(tmp_path / "clean"))
    monkeypatch.chdir(rules / "knowledge")
    assert resolve_workspace_dir() == team.resolve()


def test_strict_doctor_checks_both_active_paths(tmp_path, monkeypatch, capsys):
    _unbound(tmp_path, monkeypatch)

    def doctor(*options):
        status = cli.main(["doctor", *options])
        data = json.loads(capsys.readouterr().out)
        assert data["ok"] == (status == 0)
        return status, data["planes"]["workspace_plane"]["rules_source"]

    assert doctor() == (0, "baseline")
    assert doctor("--require-workspace") == (1, "baseline")
    ws = tmp_path / "team"
    shutil.copytree(baseline_rules_dir(), ws / "custom")
    (ws / WORKSPACE_MARKER).write_text(json.dumps({"rules_dir": "custom"}), encoding="utf-8")
    assert cli.main(["workspace", "bind", str(ws)]) == 0
    capsys.readouterr()
    assert doctor("--require-workspace") == (0, "workspace")
    monkeypatch.setenv("EDITORIAL_KB_PATH", str(baseline_rules_dir() / "knowledge" / "ustc_entities.json"))
    assert doctor("--require-workspace") == (1, "override")
    monkeypatch.delenv("EDITORIAL_KB_PATH")
    monkeypatch.setenv("EDITORIAL_RULES_DIR", str(baseline_rules_dir()))
    assert doctor("--require-workspace") == (1, "baseline")
    monkeypatch.delenv("EDITORIAL_RULES_DIR")
    (ws / "custom" / "registry.json").unlink()
    assert doctor() == (1, "workspace")


def test_bad_manifest_never_overwrites_config(tmp_path, monkeypatch, capsys):
    _unbound(tmp_path, monkeypatch)
    ws = tmp_path / "team"
    ws.mkdir()
    (ws / WORKSPACE_MARKER).write_text("{", encoding="utf-8")
    assert cli.main(["workspace", "bind", str(ws)]) == 1
    assert "清单无效" in capsys.readouterr().err
    assert not (tmp_path / "config" / "config.json").exists()
    monkeypatch.chdir(ws)
    assert cli.main(["doctor", "--require-workspace"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["planes"]["workspace_plane"]["rules_source"] == "invalid_manifest"
    assert report["workspace_errors"]


@pytest.mark.parametrize(
    ("file", "value", "field"),
    [
        ("registry.json", "[]", "rules_errors"),
        ("registry.json", "{", "rules_errors"),
        ("registry.json", '{"profiles":[{}]}', "rules_errors"),
        ("registry.json", '{"profiles":[]}', "rules_errors"),
        ("registry.json", '{"profiles":[null],"schema_path":[]}', "rules_errors"),
        ("profile.schema.json", "[]", "rules_errors"),
        ("knowledge/ustc_entities.json", "[1]", "kb_errors"),
        ("knowledge/ustc_entities.json", '{"entries":[{"entity_id":[], "avoid_patterns":1}]}', "kb_errors"),
        ("knowledge/ustc_entities.json", '{"entries":[{"avoid_patterns":[{"pattern":5}]}]}', "kb_errors"),
    ],
)
def test_partial_workspace_rejects_rebind_and_doctor_stays_readable(tmp_path, monkeypatch, capsys, file, value, field):
    _unbound(tmp_path, monkeypatch)
    good, broken = tmp_path / "good", tmp_path / "incomplete"
    for ws in (good, broken):
        shutil.copytree(baseline_rules_dir(), ws / "规范库")
    assert cli.main(["workspace", "bind", str(good)]) == 0
    config = Path(json.loads(capsys.readouterr().out)["config_file"])
    original = config.read_bytes()
    target = broken / "规范库" / file
    previous = target.read_bytes()
    target.write_text(value, encoding="utf-8")
    assert cli.main(["workspace", "bind", str(broken)]) == 1
    assert "保留原绑定" in capsys.readouterr().err
    assert config.read_bytes() == original
    assert resolve_workspace_dir() == good.resolve()
    monkeypatch.chdir(broken)
    assert cli.main(["doctor", "--require-workspace"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result[field] and not result["ok"]
    target.write_bytes(previous)
    assert cli.main(["doctor", "--require-workspace"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert config.read_bytes() == original


@pytest.mark.parametrize("bad", [b'{"workspace_dir":', b"[]", b'{"state_dir": []}', b"\xff"])
def test_partial_machine_config_is_never_replaced(tmp_path, monkeypatch, capsys, bad):
    _unbound(tmp_path, monkeypatch)
    ws = tmp_path / "team"
    shutil.copytree(baseline_rules_dir(), ws / "规范库")
    cfg = tmp_path / "config/config.json"
    cfg.parent.mkdir()
    cfg.write_bytes(bad)
    assert cli.main(["workspace", "bind", str(ws)]) == 1
    assert "保留原文件" in capsys.readouterr().err
    assert cli.main(["doctor"]) == 1
    assert json.loads(capsys.readouterr().out)["workspace_errors"]
    assert cfg.read_bytes() == bad


def test_workspace_bind_preserves_other_settings_and_refuses_shared_state(tmp_path, monkeypatch, capsys):
    _unbound(tmp_path, monkeypatch)
    ws = tmp_path / "team"
    shutil.copytree(baseline_rules_dir(), ws / "规范库")
    cfg = tmp_path / "config/config.json"
    cfg.parent.mkdir()
    original = '{"other_setting": "synthetic"}'.encode("utf-8-sig")
    cfg.write_bytes(original)
    assert cli.main(["workspace", "bind", str(ws), "--state-dir", str(ws / "cases")]) == 1
    assert "工作区外" in capsys.readouterr().err
    assert cfg.read_bytes() == original
    assert cli.main(["workspace", "bind", str(ws), "--state-dir", str(tmp_path / "private")]) == 0
    assert json.loads(cfg.read_bytes())["other_setting"] == "synthetic"


def test_duplicate_revision_refused_before_binding(tmp_path, monkeypatch, capsys):
    _unbound(tmp_path, monkeypatch)
    ws = tmp_path / "team"
    shutil.copytree(baseline_rules_dir(), ws / "规范库")
    reg = ws / "规范库/registry.json"
    data = json.loads(reg.read_text(encoding="utf8"))
    data["profiles"].append(data["profiles"][0])
    reg.write_text(json.dumps(data), encoding="utf8")
    assert cli.main(["workspace", "bind", str(ws)]) == 1
    assert "重复规则包" in capsys.readouterr().err
    assert not (tmp_path / "config/config.json").exists()
