"""公开发布卫生检查：随包基线规范库与源码不得带本机路径、私人服务地址或个人确认记录。"""

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASELINE = REPO / "src" / "editorial_review" / "baseline_rules"


def _export_module():
    spec = importlib.util.spec_from_file_location("export_baseline_rules", REPO / "tools" / "export_baseline_rules.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_baseline_rules_present_and_registered():
    assert (BASELINE / "registry.json").is_file()
    assert (BASELINE / "profile.schema.json").is_file()
    assert sorted(p.name for p in (BASELINE / "knowledge").glob("*.json"))


def test_baseline_rules_have_no_private_fragments():
    mod = _export_module()
    problems = []
    for path in sorted(BASELINE.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for pat in mod.FORBIDDEN:
            if pat.search(text):
                problems.append(f"{path.relative_to(BASELINE)}: {pat.pattern}")
    assert not problems, problems


def test_source_has_no_private_hosts_or_machine_paths():
    pattern = re.compile(r"ts-orangepi|/home/orangepi|/Volumes/MacDate|/mnt/nvme-store|\.ai-skills/")
    hits = [
        str(p.relative_to(REPO))
        for p in sorted((REPO / "src").rglob("*.py"))
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert not hits, hits


def test_external_bridges_disabled_without_configuration(monkeypatch, tmp_path):
    from editorial_review.search.brain_bridge import BrainLibraryBridge
    from editorial_review.search.orangepi_bridge import OrangePiWeMpBridge

    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(tmp_path / "empty-config"))
    monkeypatch.delenv("EDITORIAL_BRAIN_MCP_CMD", raising=False)
    monkeypatch.delenv("EDITORIAL_WEMP_MCP_CMD", raising=False)
    monkeypatch.delenv("EDITORIAL_DISABLE_BRAIN", raising=False)
    monkeypatch.delenv("EDITORIAL_DISABLE_ORANGEPI", raising=False)
    brain = BrainLibraryBridge()
    wemp = OrangePiWeMpBridge()
    assert brain.command is None and wemp.command is None
    data, err = brain.call_tool("lib_search", {"query": "x"})
    assert data is None and "未配置" in err
    items, werr = wemp.call_tool("search_articles", {"query": "x"})
    assert items == [] and "未配置" in werr


def test_external_bridge_command_from_machine_config(monkeypatch, tmp_path):
    import json

    from editorial_review.search.brain_bridge import BrainLibraryBridge
    from editorial_review.search.orangepi_bridge import OrangePiWeMpBridge

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "config.json").write_text(
        json.dumps({"brain_mcp_cmd": ["ssh", "kb-host", "gateway"], "wemp_mcp_cmd": "ssh archive-host wemp-mcp"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("EDITORIAL_BRAIN_MCP_CMD", raising=False)
    monkeypatch.delenv("EDITORIAL_WEMP_MCP_CMD", raising=False)
    assert BrainLibraryBridge().command == ["ssh", "kb-host", "gateway"]
    assert OrangePiWeMpBridge().command == ["ssh", "archive-host", "wemp-mcp"]
    monkeypatch.setenv("EDITORIAL_BRAIN_MCP_CMD", "my-gateway --stdio")
    assert BrainLibraryBridge().command == ["my-gateway", "--stdio"]


def test_split_command_keeps_windows_paths(monkeypatch):
    from editorial_review import paths

    monkeypatch.setattr(paths.sys, "platform", "win32")
    assert paths.split_command(r'"C:\Program Files\Python\python.exe" D:\a\mock.py') == [
        r"C:\Program Files\Python\python.exe",
        r"D:\a\mock.py",
    ]
    assert paths.split_command(r"'C:\tools\py.exe' --stdio") == [r"C:\tools\py.exe", "--stdio"]
    monkeypatch.setattr(paths.sys, "platform", "linux")
    assert paths.split_command("ssh host 'python3 /x y.py'") == ["ssh", "host", "python3 /x y.py"]
