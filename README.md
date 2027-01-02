# ustc-editorial-review

中文 | [English](README.en.md)

[![CI](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.5.0-orange.svg)](CHANGELOG.md)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

审校中文推文和新闻稿。输入微信或秀米链接、Word、Markdown、HTML或纯文本，得到一份按严重程度排序的修改清单。**发稿仍需人工完成三审三校。**

这是个人开源项目。校内要求以各单位现行正式文件为准。

## 安装

需要Python 3.10或更高版本。只查文字时可以跳过最后一步。

```bash
git clone https://github.com/Rtiming/ustc-editorial-review.git
cd ustc-editorial-review
python -m pip install -e ".[render,docx]"
python -m playwright install chromium
```

## 快速开始

支持零参数自动按“日期\_账号\_标题”建档，并根据公众号名称自动匹配校内组织规则包。

```bash
# 纯文字快速预审（Word / Markdown）
editorial-review run 稿件.docx --skip-render --no-pdf --brief

# 微信或秀米排版稿全量预审（含手机浅/深色渲染、二维码解码、红框圈注、完整报告与一页极简修改单）
editorial-review run "<预览链接>" --brief
```

需要为指导教师办公电脑或团学编辑部独立建库交接时，使用一键部署脚本或`workspace init`（详见[部署与交接指南](docs/部署与交接指南.md)）：

```bash
bash tools/bootstrap.sh --workspace ./审稿工作区 --org org_ustc_stgzw
```

出现`verification_required`时停止，改用本人确认后保存的稿件。

## 看报告、语义合并与复审

1. 引擎遵循成熟出版三审三校“错必改、疑则商、可改可不改坚决不改”原则，保护导语结语的散文诗修辞与来稿文风，仅对影响发布质量的实质问题出具页边短批注。直接发给作者与美编改稿时优先用一页式精简修改单`audit_brief.pdf`（或`audit_brief.md`）；归档留痕与三审签字用完整版`audit_report.pdf`与交互工作台`audit_report.html`。
2. 运行`editorial-review summary`可在终端一屏查看按P0–P3、四类编辑角色（主编/文案/美编/运营）及三层作用域（本稿必改/账号模板/来稿参考）分流的待办单。
3. 结合AI代理做深度语义查证时，将核查结果写入目录内`semantic_findings.json`，运行`editorial-review apply-semantic "<输出目录或draft_id>" --brief`即可原地重绘圈注证据、重出简版与完整版A4 PDF并续接同一草稿修订号。
4. 在`audit_report.json`的`summary`里分开看内容结论`content_verdict`和签发条件`release_verdict`。仅当本轮`pdf_status`为`generated`时交付PDF。

改稿后沿用初审的`draft_id`自动对比修复进度：

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source 改稿.docx
```

只需补出同一版PDF时，安装Chromium后运行`editorial-review pdf --report 审稿输出/初稿/audit_report.json --out 审稿输出/初稿/补出.pdf`。

## 规范库

个人试用可直接用随包规则，运行`editorial-review doctor`查看来源。团队审稿先核对工作区，首次绑定时指定含`规范库/`的目录。

```bash
editorial-review workspace show
editorial-review workspace bind "/path/to/工作区"
editorial-review rules validate
editorial-review doctor --require-workspace
```

严格自检退出码为0才继续。若`planes.workspace_plane.rules_source`显示`baseline`或`override`，核对绑定、规则登记表和专名库。同步不完整时先恢复文件，草稿库放在共享目录外。详见[工作区与本机配置](docs/架构设计与接口契约.md)。

| 稿件 | `--org` |
| --- | --- |
| 学生社团 | `org_ustc_stgzw` |
| 中国科学技术大学学生会 | `org_ustc_xsh`（微信推文自动识别） |
| 青春科大与校团委 | `org_ustc_qckd`，使用前核对现行要求（微信推文自动识别） |
| 研究生支教团 | `org_ustc_yzjt`（微信推文自动识别） |

通用文稿、微信平台和校园规则见[随包规范库](src/editorial_review/baseline_rules/)。新增组织可从`org_template`开始。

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
      "args": ["mcp", "--mode", "review-only", "--default-org", "org_ustc_stgzw"]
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
