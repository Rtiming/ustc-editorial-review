PYTHON ?= python3
# 维护者导出公开基线时指定本机业务规范库：make baseline RULES_SOURCE=<工作区>/规范库
RULES_SOURCE ?=

.PHONY: install test lint format validate doctor mcp baseline baseline-check

install:
	$(PYTHON) -m pip install -e ".[render,docx,dev]"

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check src tests tools
	$(PYTHON) -m ruff format --check src tests tools

format:
	$(PYTHON) -m ruff format src tests tools

validate:
	$(PYTHON) -m editorial_review rules validate
	$(PYTHON) -m editorial_review kb validate

doctor:
	$(PYTHON) -m editorial_review doctor

mcp:
	$(PYTHON) -m editorial_review mcp

baseline:
	$(PYTHON) -I tools/export_baseline_rules.py --source "$(RULES_SOURCE)"

baseline-check:
	$(PYTHON) -I tools/export_baseline_rules.py --source "$(RULES_SOURCE)" --check
