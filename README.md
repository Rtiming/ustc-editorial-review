# editorial-review

中文 | [English](README.en.md)

[![CI](https://github.com/Rtiming/editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.6.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

中文推文、秀米排版稿、网页文章与新闻稿的发前辅助审校工具。不绑定特定学校或机构，支持微信公众号链接、秀米预览链接、常用网页链接以及本地HTML/MHTML、Word、Markdown和纯文本，直接生成一页式精简修改意见单与红框圈注截图，审稿人看完即可转交修改，无需在工具内勾选审批或回填打卡。

## 安装

需要Python 3.10或更高版本。只查文字时可以跳过最后一步。

```bash
git clone https://github.com/Rtiming/editorial-review.git
cd editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium
```

## 快速开始与示例

无需准备真实微信链接，可直接用仓库自带的[示例样稿](examples/sample_post.html)体验全链路图文审校与一页式意见单：

```bash
editorial-review run examples/sample_post.html --org org_general_team --brief
```

日常支持以下全部常用稿源（自动按“日期\_账号\_标题”建目录）：

```bash
# 微信公众号文章或临时预览链接
editorial-review run "https://mp.weixin.qq.com/s?..." --brief

# 秀米排版预览链接（v.xiumi.us / h5.xiumi.us / v.xiumius.cn 等，支持多端浅/深色渲染与圈注）
editorial-review run "https://v.xiumi.us/board/v5/..." --brief

# 其他常用公开网页链接（新闻网预览页、135编辑器分享页、专栏文章、远程Markdown）
editorial-review run "https://news.example.org/article.html" --brief

# 本地 HTML（含秀米/135复制出的纯HTML片段）、浏览器单文件归档 (.mhtml)、Word (.docx) 或 Markdown (.md)
editorial-review run 保存的网页.mhtml --brief
editorial-review run 稿件.docx --skip-render --no-pdf --brief
```

为自己团队初始化独立工作区与自定义规则包时，运行一键部署脚本或`workspace init`（详见[示例说明](examples/README.md)与[部署与交接指南](docs/部署与交接指南.md)）：

```bash
bash tools/bootstrap.sh --workspace ./审稿工作区 --create-org org_my_team --org-title "星海新媒体中心"
```

出现`verification_required`（人机验证页）时工具自动停止，请改用本人打开后另存的`.html`或`.mhtml`文件。

## 看意见单与语义协查

1. 引擎遵循“错必改、疑则商、可改可不改坚决不改”原则，保护导语结语的散文诗修辞与来稿文风，仅对实质问题出具短批注。日常直接转发一页式意见单`audit_brief.pdf`（或`audit_brief.md`）即可；需查阅多端深浅色全图和完整分项时打开`audit_report.pdf`或`audit_report.html`。
2. 运行`editorial-review summary`可在终端一屏查看按角色与作用域（本稿必改/账号模板/来稿参考）整理的精简意见。
3. 结合AI代理做语义查证时，将结果写入目录内`semantic_findings.json`，运行`editorial-review apply-semantic "<输出目录>" --brief`即可原地更新圈注与PDF。若后续想对比改后稿，也可按需选用`editorial-review drafts refresh`。

改稿后沿用初审的`draft_id`自动对比修复进度：

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source 改稿.docx
```

只需补出同一版PDF时，安装Chromium后运行`editorial-review pdf --report 审稿输出/初稿/audit_report.json --out 审稿输出/初稿/补出.pdf`。

## 模块化规范包体系

默认无`--org`时仅加载通用中文新媒体基线（`common_editorial` + `platform_wechat_mp`），不附加任何特定学校规则。各编辑部可直接使用通用预设、自定义专属规则包（范例见[examples/custom_org_profile.json](examples/custom_org_profile.json)），或参考随包内置的高校矩阵示范包：

| 适用场景 | `--org` 参数 | 说明 |
| --- | --- | --- |
| 任意公众号/新媒体团队（默认推荐） | 不传或 `org_general_team` | 通用标点数字、排期自洽、排版深浅色、活动要素与诗意修辞豁免 |
| 自定义团队专属规则包 | `org_<自定义ID>` | 用`workspace init --create-org`一键生成本团队词表与署名规则 |
| 高校示范包：学生社团 / 学生会 / 研支团 / 团委 | `org_ustc_stgzw` / `org_ustc_xsh` / `org_ustc_yzjt` / `org_ustc_qckd` | 内置高校团学矩阵完整实战范例（命中对应公众号时自动识别） |

团队工作区核验命令：

```bash
editorial-review workspace show
editorial-review rules validate
editorial-review doctor --tier team
```

通用文稿、微信平台规则与组织模板见[随包规范库](src/editorial_review/baseline_rules/)，架构契约见[工作区与本机配置](docs/架构设计与接口契约.md)。

## 可选外部通道

- 经授权后，可用`--llm-provider deepseek`协查语病和逻辑。密钥通过环境变量提供。模型意见需与原文逐条核对。
- 只查本机收藏用`editorial-review search query "关键词" --scope local`。常规检索可使用搜狗，知识库和公众号归档需另行配置。
- 接入助手时运行`editorial-review mcp --mode review-only`。外部服务及模型配置见[接入指南](docs/AI代理与多模型审稿接入指南.md)。

<details>
<summary>仅审稿的MCP客户端配置示例</summary>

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

## 开发

```bash
python -m pip install -e ".[render,docx,dev]"
make test
make lint
make validate
```

用`EDITORIAL_RULES_DIR`指定测试规则目录。维护者用`make baseline RULES_SOURCE=/path/to/规范库`生成脱敏基线。参阅[更新记录](CHANGELOG.md)、[贡献指南](CONTRIBUTING.md)和[安全反馈](SECURITY.md)。

## 许可

[AGPL-3.0-or-later](LICENSE)。向他人提供网络服务时，按许可提供相应源码。
