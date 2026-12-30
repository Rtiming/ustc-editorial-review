# ustc-editorial-review

中文 | [English](README.en.md)

[![CI](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.4.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

面向高校团学新媒体的推文与新闻稿发布前预审工具。输入微信公众号预览链接、秀米链接、Word或Markdown稿件，输出按P0—P3分级、带原图红框圈注的审稿报告。

适合学生会、社团、团委等新媒体运营同学和审稿老师在发稿前自查。它是自查助手，不替代“三审三校”：没有人工签发回执时，报告只给出“内容质量结论”，不会判定“可以发布”。

本项目为个人开源项目，不代表中国科学技术大学或任何团学组织的官方立场；随包规范库的口径以各单位现行正式文件为准。

## 能做什么

- 多源采集：微信公众号预览/正式链接、秀米预览、本地`.docx`/`.md`/`.html`/`.txt`。抓取时剥离`tempkey`、`pass_ticket`等临时参数；遇到微信或搜狗人机验证立即停止，返回`verification_required`，不绕过、不打码。
- 确定性规则（不靠大模型）：标点数字（GB/T 15834、15835）、日期与星期一致、模板残留与占位符、隐藏外链、政治固定表述与涉港澳台用词、中国科大院系与英才班等专名、组织专项署名口径。
- 真机渲染检测（可选）：用Playwright在320—430px手机宽度、微信深浅色模式下回放，检出文字重叠、溢出裁切、深色模式下透明图融底、对比度不足和二维码不可扫。
- 大模型语义协查（可选）：任意OpenAI兼容接口（DeepSeek、Qwen、Kimi、OpenAI、OpenRouter、本地Ollama）查语病、逻辑和事实疑点。每条意见必须逐字落在原文上，编造的引文会被拦截。
- 报告：JSON、SARIF、Markdown、HTML和A4 PDF审稿单，按P0阻断、P1必改、P2复核、P3优化分级，末页附三审三校签发栏。
- MCP服务：`editorial-review mcp`提供标准stdio MCP，可接入Claude、Codex、Cursor等；`--mode review-only`只开放审稿与查词工具，适合放在办公电脑上。

## 安装

需要Python 3.10及以上。

```bash
git clone https://github.com/Rtiming/ustc-editorial-review.git
cd ustc-editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium   # 视觉检测和PDF导出需要浏览器
```

## 快速开始

```bash
# 无浏览器时先审文字，查看HTML或Markdown报告
editorial-review run 稿件.md --out ./审稿输出/初稿 --skip-render --no-pdf

# 指定组织专项，例如学生社团推文
editorial-review run "<公众号预览链接>" --out ./审稿输出/预览 --org org_ustc_stgzw

# 接入大模型语义协查（API Key只从环境变量读取，不写入任何报告或日志）
export DEEPSEEK_API_KEY=...
editorial-review run 稿件.docx --out ./审稿输出/语义复核 --llm-provider deepseek

# 自检：代码、规范库、本机配置与运行态
editorial-review doctor
```

## 看报告和复审

1. 先看命令摘要或 `audit_report.json` 的 `summary`。分别核对内容结论 `content_verdict` 和签发条件 `release_verdict`。跳过渲染时仍需补看实际版式。
2. `pdf_status` 为 `generated` 时取本轮 `audit_report.pdf`。若为 `skipped` 或 `failed`，打开 `audit_report.html` 或 `audit_report.md`。同一目录里已有的PDF可能属于旧稿。
3. 复审用初审返回的 `draft_id`，为每一版指定新目录。通过 `drafts list` 找回本机记录。若初审使用了 `--no-archive`，请从原稿重新建立记录。

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source "改稿.md" --out ./审稿输出/复审
# 仅补出同一版PDF，先确认已安装Playwright与Chromium
editorial-review pdf --report ./审稿输出/初稿/audit_report.json --out ./审稿输出/初稿/补出.pdf
```

MCP客户端配置示例：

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

## 规范库

规则全部写在JSON规范库里，代码只负责执行。未绑定工作区时使用随包的基线规范库（`src/editorial_review/baseline_rules/`），包括：

| 规则包 | 用途 |
|---|---|
| `common_editorial` | 通用文稿：事实、语言、标点数字、版面 |
| `platform_wechat_mp` | 微信公众号平台规则与稿源安全 |
| `ustc_campus_media` | 中国科大校园新媒体通用规则、专名与政治规范词库 |
| `org_ustc_stgzw` | 学生社团推文（社团管指委口径） |
| `org_ustc_qckd` | 青春科大与校团委推文 |
| `org_ustc_yzjt` | 研究生支教团推文与新闻稿 |
| `org_template` | 新组织专项模板 |

要维护自己组织的规则，复制基线到任意目录作为业务工作区，再绑定：

```bash
editorial-review workspace bind /path/to/工作区     # 工作区内放 规范库/、cases/
editorial-review rules validate
```

个人试用可直接运行 `editorial-review doctor`。团队审稿前运行 `editorial-review doctor --require-workspace`，退出码为0才继续。输出中的 `planes.workspace_plane.rules_source` 会标明两份输入的来源。使用随包基线（`baseline`）或外部覆盖（`override`）时，严格检查返回1。普通自检允许这两种来源，检查失败同样返回1。

更换工作区前先运行 `editorial-review workspace show` 核对当前路径。绑定会校验目标规则和专名库。如果同步中断、配置损坏或草稿目录落在共享工作区内，原绑定会保留。先备份损坏文件，从有据的副本恢复，指定工作区外的 `--state-dir`，再做严格自检。普通审稿命令退出 0 只说明报告已生成。签发条件查看 `summary.release_verdict`，缺少渲染或人工核验时不能据此发布。

自动发现优先查找 `editorial.workspace.json`。旧目录需同时有 `规范库/registry.json` 和 `规范库/knowledge/ustc_entities.json`。仅同名的其他业务目录会被跳过。绑定前会检查两份文件是否存在，缺失时保留原配置。

工作区、本机配置和运行态（SQLite、浏览器Profile）彼此分开，代码仓不存任何业务稿件或凭据，详见[架构设计与接口契约](docs/架构设计与接口契约.md)。

## 可选外部通道

检索功能默认只用本机收藏库、草稿库和搜狗低频兜底。另有两条外部通道默认关闭，需要自建对应的stdio MCP服务端，并在本机配置`~/.config/ustc-editorial-review/config.json`中填写命令后才会启用：

- `brain_mcp_cmd`：提供`lib_search`/`lib_read`/`lib_contribute`的知识库网关；
- `wemp_mcp_cmd`：`wechat-mp-research`类的公众号归档库。

写法见[AI代理与多模型审稿接入指南](docs/AI代理与多模型审稿接入指南.md)第五节。

## 开发

```bash
python -m pip install -e ".[render,docx,dev]"
make test       # 全量pytest，默认使用随包基线规范库
make lint       # ruff check + format --check
```

用自己的规范库跑同一套测试：`EDITORIAL_RULES_DIR=/path/to/规范库 make test`。维护者从业务规范库更新公开基线：`make baseline RULES_SOURCE=/path/to/规范库`，脚本会脱敏来源字段，发现本机路径或私人记录就拒绝导出。

## 项目状态

2.4.0版（2026年12月15日），2.3.0起公开。CI在Linux、macOS、Windows三个系统上跑全量测试。随包规范库以中国科大的口径为主，其他学校可以用组织专项模板维护自己的规则。更新记录见[CHANGELOG.md](CHANGELOG.md)，参与方式见[CONTRIBUTING.md](CONTRIBUTING.md)，安全问题见[SECURITY.md](SECURITY.md)。

## 许可

[AGPL-3.0-or-later](LICENSE)。把本工具包装成网络服务提供给他人时，需按AGPL提供对应源码。
