# editorial-review

[中文](README.md) | English

[![CI](https://github.com/Rtiming/editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.6.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

A lightweight, organization-agnostic pre-publication review assistant for Chinese social media posts (WeChat MP, Xiumi) and web/news articles. Pass in a WeChat preview link, Xiumi link, public article URL, or local HTML/MHTML, Word, Markdown or plain-text file to get a one-page red-box-annotated editorial brief (`audit_brief.pdf`)—no approval checkboxes or sign-off callbacks required inside the tool.

## Install

Use Python 3.10 or later. The last step is optional for text-only checks.

```bash
git clone https://github.com/Rtiming/editorial-review.git
cd editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium
```

## Quick start & examples

Try the bundled sample HTML post right away (see [`examples/`](examples/README.md) for custom rule-pack templates):

```bash
editorial-review run examples/sample_post.html --org org_general_team --brief
```

Supported sources out of the box:

```bash
# WeChat MP article or temporary preview URL
editorial-review run "https://mp.weixin.qq.com/s?..." --brief

# Xiumi preview URL (*.xiumi.us / *.xiumius.cn with mobile light/dark rendering)
editorial-review run "https://v.xiumi.us/board/v5/..." --brief

# Any public web article / news portal / editor preview URL
editorial-review run "https://news.example.org/post.html" --brief

# Local HTML (including raw Xiumi/135 snippets), browser MHTML (.mhtml), Word (.docx), or Markdown (.md)
editorial-review run saved_page.mhtml --brief
editorial-review run draft.docx --skip-render --no-pdf --brief
```

To initialize a standalone team workspace with your own custom organization profile:

```bash
bash tools/bootstrap.sh --workspace ./editorial-workspace --create-org org_my_team --org-title "My Media Desk"
```

If a page triggers an anti-bot gate (`verification_required`), the tool stops immediately—save the opened page locally as `.html` or `.mhtml` and pass the file instead.

## Read the review brief

1. Forward `audit_brief.pdf` (or `audit_brief.md`) directly to writers and layout editors for fast fixes; open `audit_report.pdf` or `audit_report.html` when you want full light/dark screenshots and detailed breakdowns. Run `editorial-review summary` for a one-screen terminal summary.
2. After writing AI semantic findings to `semantic_findings.json`, run `editorial-review apply-semantic "<case-dir>" --brief` to refresh annotated screenshots and PDFs in place.
3. If you later wish to compare a revised draft against an earlier run, `editorial-review drafts refresh "<draft_id>" --source revised.docx` is available on demand.

Reuse the original `draft_id` for a revision. If you used `--no-archive`, archive the original first.

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source revised.md --out reviews/revised
```

To export a PDF from an existing report, install Chromium and run `editorial-review pdf --report reviews/first/audit_report.json --out reviews/first/export.pdf`.

## Rules

For individual use, inspect the bundled rules with `editorial-review doctor`. For team reviews, check the current workspace, bind it once to a directory containing `规范库/` and verify the binding.

```bash
editorial-review workspace show
editorial-review workspace bind "/path/to/workspace"
editorial-review rules validate
editorial-review doctor --require-workspace
```

Proceed only when the strict check exits with code 0. If `planes.workspace_plane.rules_source` shows `baseline` or `override`, check the binding, rule registry and entity list. Restore any missing files and keep draft storage outside the shared directory. See [workspace configuration](docs/架构设计与接口契约.md).

| Scenario | `--org` |
| --- | --- |
| General WeChat / Xiumi / media team (default) | omit or `org_general_team` |
| Your own custom organization profile | `org_<your_id>` (scaffolded via `workspace init --create-org`) |
| Built-in university showcase profiles | `org_ustc_stgzw` / `org_ustc_xsh` / `org_ustc_yzjt` / `org_ustc_qckd` |

See the [bundled rules](src/editorial_review/baseline_rules/) for general editing, WeChat and campus guidelines. Start with `org_template` to add an organization.

## Optional external channels

- With permission to share the draft, use `--llm-provider deepseek` for language and reasoning checks. Supply the key through the environment and verify findings against the text.
- For local favorites, use `editorial-review search query "keyword" --scope local`. General search may use Sogou. The knowledge base and account archive need separate setup.
- Use `editorial-review mcp --mode review-only` to restrict the tools available to assistants. See the [integration guide](docs/AI代理与多模型审稿接入指南.md).

<details>
<summary>Review-only MCP configuration</summary>

```json
{
  "mcpServers": {
    "editorial-review": {
      "command": "editorial-review",
      "args": ["mcp", "--mode", "review-only", "--default-org", "org_general_team"]
    }
  }
}
```

</details>

## Development

```bash
python -m pip install -e ".[render,docx,dev]"
make test
make lint
make validate
```

Set `EDITORIAL_RULES_DIR` to test your own rules. Maintainers can generate a sanitized baseline with `make baseline RULES_SOURCE=/path/to/rules`. See the [changelog](CHANGELOG.md), [contributing guide](CONTRIBUTING.md) and [security policy](SECURITY.md).

## License

[AGPL-3.0-or-later](LICENSE). When offering a network service, provide the corresponding source as required by the license.
