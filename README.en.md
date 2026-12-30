# ustc-editorial-review

[中文](README.md) | English

[![CI](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.4.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

A pre-publication checker for Chinese university student media. Give it a WeChat Official Account preview link, a Xiumi link, or a Word or Markdown draft, and it produces a review report graded P0 to P3, with problems circled in red on screenshots of the article.

It is meant for student editors and the staff who approve their posts, as a self-check before publishing. It does not replace the formal three-review sign-off: without a signed approval record, the report only gives a content-quality verdict and never says "ready to publish".

This is a personal open-source project. It does not represent the University of Science and Technology of China (USTC) or any student organization. The bundled rules follow current official documents of each unit, which take precedence. The tool reviews Chinese text, so the rules, the report and most documentation are in Chinese.

## What it does

- Collects drafts from many sources: WeChat preview and published links, Xiumi previews, and local `.docx`, `.md`, `.html` and `.txt` files. Temporary parameters such as `tempkey` and `pass_ticket` are stripped. If WeChat or Sogou shows a human-verification page, it stops and returns `verification_required`; it never tries to get around it.
- Deterministic rules, no language model needed: punctuation and number usage (Chinese national standards GB/T 15834 and 15835), dates matching weekdays, leftover template text and placeholders, hidden external links, fixed political phrasing and wording about Hong Kong, Macao and Taiwan, USTC department and program names, and each organization's sign-off format.
- Optional rendering check on a real browser: Playwright replays the article at phone widths of 320 to 430 px in WeChat's light and dark modes and finds overlapping or clipped text, transparent images that disappear in dark mode, low contrast and QR codes that will not scan.
- Optional language-model review through any OpenAI-compatible API (DeepSeek, Qwen, Kimi, OpenAI, OpenRouter, local Ollama) for grammar, logic and factual doubts. Every comment must quote the original text exactly; made-up quotations are rejected.
- Reports in JSON, SARIF, Markdown, HTML and an A4 PDF review sheet, graded P0 blocking, P1 must fix, P2 to check, P3 nice to have, with a sign-off block on the last page.
- An MCP server: `editorial-review mcp` speaks standard stdio MCP for Claude, Codex, Cursor and others. `--mode review-only` exposes only the review and lookup tools, which suits an office computer.

## Install

Python 3.10 or newer.

```bash
git clone https://github.com/Rtiming/ustc-editorial-review.git
cd ustc-editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium   # needed for visual checks and PDF export
```

## Quick start

```bash
# Review text without a browser, then open the HTML or Markdown report
editorial-review run draft.md --out ./review/first --skip-render --no-pdf

# Use an organization's rule pack, e.g. student club posts
editorial-review run "<WeChat preview link>" --out ./review/preview --org org_ustc_stgzw

# Add language-model review (the API key is read only from the environment and never written to reports or logs)
export DEEPSEEK_API_KEY=...
editorial-review run draft.docx --out ./review/semantic --llm-provider deepseek

# Self-check of code, rules, local configuration and runtime state
editorial-review doctor
```

## Read the report and review revisions

Check `content_verdict` and `release_verdict` separately in the command summary or in `audit_report.json`. A text-only run leaves the visual review open. Use both `--skip-render --no-pdf` without a browser.

Use `audit_report.pdf` only when the current summary says `pdf_status` is `generated`. For `skipped` or `failed`, open `audit_report.html` or `audit_report.md`. An older PDF may still be in the directory. PDF export needs Playwright and Chromium.

Keep each revision in a separate directory. Use the original `draft_id` for comparisons. Runs with `--no-archive` have no saved draft.

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source revised.md --out ./review/revision-2
editorial-review pdf --report ./review/revision-2/audit_report.json --out ./review/revision-2/copy.pdf
```

MCP client configuration:

```json
{
  "mcpServers": {
    "editorial-review": {
      "command": "editorial-review",
      "args": ["mcp", "--mode", "review-only", "--default-org", "org_ustc_stgzw"]
    }
  }
}
```

## Rules

All rules live in a JSON rule library; the code only runs them. Without a bound workspace the bundled baseline in `src/editorial_review/baseline_rules/` is used:

| Rule pack | Covers |
|---|---|
| `common_editorial` | general writing: facts, language, punctuation and numbers, layout |
| `platform_wechat_mp` | WeChat Official Account platform rules and source safety |
| `ustc_campus_media` | USTC campus media rules, proper names and political wording |
| `org_ustc_stgzw` | student club posts |
| `org_ustc_qckd` | USTC Youth League Committee posts |
| `org_ustc_yzjt` | Graduate Volunteer Teaching Group posts and news releases |
| `org_template` | a template for a new organization |

To maintain rules for your own organization or university, copy the baseline to any folder as a workspace and bind it:

```bash
editorial-review workspace bind /path/to/workspace     # holds 规范库/ and cases/
editorial-review rules validate
```

For team reviews run `editorial-review doctor --require-workspace` and continue only on exit code 0. Inspect `planes.workspace_plane.rules_source` for the active source. The strict check rejects bundled rules (`baseline`) and external overrides (`override`). Plain `doctor` accepts either source and also exits 1 on failed checks.

Check the current paths with `editorial-review workspace show` before switching. Binding validates the new rules and entity file. If synchronization was interrupted, preserve the incomplete files, restore verified copies and keep `--state-dir` outside the shared workspace. Repeat the strict check. A successful `run` means the report was produced. Read `summary.release_verdict` and complete the required checks before human sign-off.

Discovery recognizes `editorial.workspace.json`. Legacy folders need both `规范库/registry.json` and `规范库/knowledge/ustc_entities.json`. An unrelated registry alone cannot override your chosen workspace. Binding checks for both files before saving the configuration.

Workspace, local configuration and runtime state (SQLite, browser profile) are kept apart, and the code repository stores no drafts or credentials. See the architecture document [docs/架构设计与接口契约.md](docs/架构设计与接口契约.md) (Chinese).

## Optional external channels

Search uses only the local favorites and drafts libraries plus a low-rate Sogou fallback by default. Two further channels are off by default; they need your own stdio MCP servers, configured in `~/.config/ustc-editorial-review/config.json`:

- `brain_mcp_cmd`: a knowledge-base gateway providing `lib_search`, `lib_read` and `lib_contribute`;
- `wemp_mcp_cmd`: a WeChat Official Account archive such as `wechat-mp-research`.

Details are in section 5 of [docs/AI代理与多模型审稿接入指南.md](docs/AI代理与多模型审稿接入指南.md) (Chinese).

## Status

Version 2.4.0 (15 December 2026), public since 2.3.0. CI runs the full test suite on Linux, macOS and Windows. The bundled rules mainly follow USTC conventions; other universities can use the organization template for their own. See [CHANGELOG.md](CHANGELOG.md) (Chinese), [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## Development

```bash
python -m pip install -e ".[render,docx,dev]"
make test       # full pytest, using the bundled baseline rules
make lint       # ruff check + format --check
```

Run the same tests against your own rules with `EDITORIAL_RULES_DIR=/path/to/rules make test`. Maintainers refresh the public baseline from a working rule library with `make baseline RULES_SOURCE=/path/to/rules`; the script strips source fields and refuses to export if it finds local paths or private records.

## License

[AGPL-3.0-or-later](LICENSE). If you offer this tool to others as a network service, the AGPL requires you to provide the corresponding source code.
