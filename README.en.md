# ustc-editorial-review

[中文](README.md) | English

[![CI](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.4.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

Review Chinese campus news and social media posts before publication. Use a WeChat or Xiumi link, a Word document, Markdown, HTML or plain text. The report ranks suggested changes by severity. **A human editor must still approve publication.**

This independent project is unaffiliated with the university. Follow your organization's current instructions.

## Install

Use Python 3.10 or later. The last step is optional for text checks.

```bash
git clone https://github.com/Rtiming/ustc-editorial-review.git
cd ustc-editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium
```

## Quick start

Use a new output directory for each revision. Check the text first, then check the layout using the preview link.

```bash
editorial-review run draft.md --out reviews/first --skip-render --no-pdf
editorial-review run "<preview-url>" --out reviews/layout --org org_ustc_stgzw
```

The first command checks wording, dates, names and links. The second also simulates phone widths and color schemes to detect clipping, overlap, poor contrast and unreadable QR codes. If you see `verification_required`, stop and use a copy saved after manual verification.

## Read the report and review revisions

1. Open `audit_report.html` or `audit_report.md`. Resolve P0 blockers and P1 errors first, verify P2 findings, then consider P3 suggestions.
2. In `audit_report.json`, check `summary.content_verdict` for editorial findings and `summary.release_verdict` for sign-off requirements. A successful run means a report was produced. Review the layout separately if you skipped rendering.
3. Share `audit_report.pdf` only when this run reports `pdf_status` as `generated`. If it reports `skipped` or `failed`, use HTML or Markdown. An existing PDF may belong to an older revision.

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

| Publication | `--org` |
| --- | --- |
| Student clubs | `org_ustc_stgzw` |
| Youth USTC and the Youth League committee | `org_ustc_qckd`, check current instructions first |
| Graduate volunteer teaching group | `org_ustc_yzjt` |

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
      "args": ["mcp", "--mode", "review-only", "--default-org", "org_ustc_stgzw"]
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
