"""全局测试隔离：规则只读随包基线、不读本机配置，草稿入库落临时目录，默认不发真实 SSH 或外部搜狗请求。

如需用本机业务规范库跑同一套测试，先设置 `EDITORIAL_RULES_DIR=<工作区>/规范库` 再运行 pytest。
"""

import os
import tempfile
from pathlib import Path

import pytest

_BASELINE_RULES = Path(__file__).resolve().parents[1] / "src" / "editorial_review" / "baseline_rules"
# 模块级设置：部分测试在导入期解析规范库路径，必须早于 fixture 生效。
os.environ.setdefault("EDITORIAL_RULES_DIR", str(_BASELINE_RULES))
os.environ.setdefault("EDITORIAL_CONFIG_DIR", tempfile.mkdtemp(prefix="editorial-review-test-config-"))


@pytest.fixture(autouse=True)
def _isolate_draft_archive(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITORIAL_ARCHIVE_DIR", str(tmp_path / "_test_draft_archive"))
    monkeypatch.setenv("EDITORIAL_DISABLE_BRAIN", "1")
    monkeypatch.setenv("EDITORIAL_DISABLE_ORANGEPI", "1")
    monkeypatch.setenv("EDITORIAL_DISABLE_SOGOU", "1")
