# ustc-editorial-review

中文 | [English](README.en.md)

[![CI](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml/badge.svg)](https://github.com/Rtiming/ustc-editorial-review/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-2.4.0-orange.svg)](CHANGELOG.md)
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

每版用一个新目录。先用本地稿件试跑，排版完成后再审预览链接。

```bash
editorial-review run 稿件.md --out 审稿输出/初稿 --skip-render --no-pdf
editorial-review run "<预览链接>" --out 审稿输出/排版稿 --org org_ustc_stgzw
```

第一条检查文字、日期、专名、固定表述和链接。第二条还会模拟手机宽度与深浅色模式，检查裁切、重叠、对比度和二维码。出现`verification_required`时停止，改用本人确认后保存的稿件。

## 看报告和复审

1. 打开输出目录的`audit_report.html`或`audit_report.md`。先处理P0阻断和P1必改，逐项核对P2，按需采纳P3。
2. 在`audit_report.json`的`summary`里分开看内容结论`content_verdict`和签发条件`release_verdict`。命令成功只说明生成了报告。跳过渲染的稿件仍要补查版式。
3. 仅当本轮`pdf_status`为`generated`时交付`audit_report.pdf`。`skipped`或`failed`时先看网页或文字报告，目录里的PDF可能属于旧稿。

改稿后沿用初审的`draft_id`。若初审用了`--no-archive`，从原稿重新建档。

```bash
editorial-review drafts list
editorial-review drafts refresh "<draft_id>" --source 改稿.md --out 审稿输出/复审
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
| 青春科大与校团委 | `org_ustc_qckd`，使用前核对现行要求 |
| 研究生支教团 | `org_ustc_yzjt` |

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
