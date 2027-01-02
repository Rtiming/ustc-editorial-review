# AI代理与多模型审稿接入指南

本指南说明如何让任意AI模型或外部代理（包括 **DeepSeek**、Qwen、Kimi、OpenAI、OpenRouter、本地Ollama，以及Claude/Gemini等代理）接入 `editorial_review`，实现：
1. **专业名词核查与专名知识库沉淀**（查校内院系、跨院英才班、实验室、嘉宾头衔与术语，并持续积累进 `规范库/knowledge/ustc_entities.json`）；
2. **模型无关的语义审校**（带原文落地反幻觉校验，自动兼容 `deepseek-reasoner` 等推理模型）；
3. **图文圈注视觉证据自动生成**（在渲染图中用红/橙/蓝圆角框 + 编号徽章把每个问题的精确位置圈出来，写入 `evidence/<issue_id>.png`，并自动嵌入 `audit_report.html` 与 `audit_report.md`）。

---

## 一、一步运行：直接调用 DeepSeek / 其他模型完成全链路审稿

以下命令假定已 `pip install -e .` 安装 CLI，并已用 `editorial-review workspace bind <工作区>` 绑定业务工作区（未绑定时使用随包基线规范库）。

### 1. 使用 DeepSeek（推荐日常审稿）

```bash
export DEEPSEEK_API_KEY="你的DeepSeek密钥"

# 用 deepseek-chat（快、性价比高）一步完成抓取 + 渲染 + 离线检查 + 语义/专名核查 + 图文圈注
editorial-review run "<微信链接或本地文件>" \
  --out <输出目录> \
  --org org_ustc_yzjt \
  --matrix core \
  --llm-provider deepseek \
  --llm-model deepseek-chat \
  --save-kb-candidates

# 深度核查（复杂逻辑/长文）可切换 deepseek-reasoner（自动剥离 <think> 标签）
editorial-review audit \
  --snapshot-dir <输出目录>/snapshot \
  --out <输出目录>_深度 \
  --llm-provider deepseek \
  --llm-model deepseek-reasoner
```

### 2. 其他支持的模型提供商预设

| `--llm-provider` | 默认 Base URL | 默认模型 | API Key 环境变量 |
|---|---|---|---|
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` | `DEEPSEEK_API_KEY` |
| `qwen` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` | `DASHSCOPE_API_KEY` |
| `moonshot` | `https://api.moonshot.cn/v1` | `moonshot-v1-32k` | `MOONSHOT_API_KEY` |
| `openai` | `https://api.openai.com/v1` | `gpt-4.1-mini` | `OPENAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `deepseek/deepseek-chat` | `OPENROUTER_API_KEY` |
| `ollama` | `http://127.0.0.1:11434/v1` | `qwen2.5:14b` | 无需密钥 |
| `custom` | 通过 `--llm-base-url` 指定 | 通过 `--llm-model` 指定 | `--llm-api-key-env` |

> 安全约定：API Key 仅从环境变量读取，**绝不写入** `audit_report.json`、`semantic_findings.json` 或日志。

---

## 二、两步分离：任意外部AI代理协作模式

如果你使用的AI代理自带联网搜索（例如具备查官网能力的对话代理或 IM 机器人），建议采用**两步分离流程**，让代理上网核实专名后再回填：

```bash
# 第一步：离线采集、渲染、确定性审计，导出待审包 semantic_review_packet.json
editorial-review audit \
  --snapshot-dir <snapshot目录> \
  --out <输出目录> \
  --matrix full

# 第二步（选项A）：用 CLI 调 DeepSeek/Qwen 等模型消费待审包
editorial-review semantic \
  --packet <输出目录>/semantic_review_packet.json \
  --out <输出目录>/semantic_findings.json \
  --provider deepseek \
  --model deepseek-chat \
  --save-kb-candidates

# 第二步（选项B）：让外部带联网能力的 AI 代理直接读取 semantic_review_packet.json，
# 联网核查 entity_verification_queue 中的未入库专名与嘉宾职称，按契约写出 semantic_findings.json

# 第三步：合并语义结果并重新生成带圈注图的终版报告（JSON / SARIF / MD / HTML）
editorial-review audit \
  --snapshot-dir <snapshot目录> \
  --out <输出目录> \
  --semantic-findings <输出目录>/semantic_findings.json
```

### 防幻觉落地保障

`editorial_review/llm/semantic_runner.py` 会对任意模型的输出执行四道强制校验：
1. **规则白名单**：仅接受本次激活的 `semantic_llm` 规则ID；
2. **逐字原文落地**：每条 `issues` 的 `location.quote` 必须在稿件对应 `blocks` 中真实连续存在（若模型填错 `block_id` 但原文唯一存在则自动纠偏，编造/改写的引文直接拦截进入 `rejected_issues`）；
3. **诚实规则回执**：仅当模型给出明确证据且 `status == "completed"` 时才关闭对应未核验项；
4. **安全入库隔离**：`--save-kb-candidates` 写入的知识库词条固定标记为 `candidate`，绝不绕过人工或官方页面核查直接写成 `confirmed`。

---

## 三、专名知识库（`规范库/knowledge/ustc_entities.json`）维护命令

知识库记录经核实的校名、一级学院、跨院科技英才班、校区园区、团学组织、奖项品牌与容易误写的嵌套/错别字口径（例如：区分“少年班学院华罗庚班”的个人简历通行写法与“少年班学院（数学科学学院华罗庚班）”的并列学院括号套写）。

```bash
# 查看全部词条 / 按分类筛选 / 搜索
editorial-review kb list
editorial-review kb list --category elite_class
editorial-review kb search 华罗庚

# 校验知识库格式与正则合法性
editorial-review kb validate

# 联网核实后新增或转正一条专名（已存在同 entity_id 或 canonical 时自动合并）
editorial-review kb add \
  --entity-id ustc.lab.example \
  --category lab \
  --canonical "某某国家重点实验室" \
  --short-names "某某重点实验室" \
  --parent-unit "中国科学技术大学" \
  --nuance "对外发稿首次出现须用全称" \
  --status confirmed \
  --source-title "官网简介" \
  --source-url "https://www.ustc.edu.cn/"
```

---

## 四、图文圈注证据截图（`evidence/<issue_id>.png`）

执行 `run` 或 `audit`（未传 `--skip-render` 且未传 `--no-annotate-evidence`）时，`editorial_review/render/evidence_annotator.py` 会自动执行：
- **视觉问题**（深色卡片遮挡标题、文字裁剪、溢出、对比度退化、深色白块、小程序码/二维码）：在对应主题（浅色或深色）和视口下精确定位问题节点并画框（遮挡类同时用黄线标出遮挡卡片边缘）；
- **正文文本/事实/术语/占位符问题**（如 `【三/四】`、`每人仅有一次机会`、`10:30 ~ 12:00`、括号套写学院名）：通过跨 `<span>` DOM `TextRange` 精确框选原文短语；
- **清晰分层样式**：红色（`blocker`/`major`）、橙色（`minor`）、蓝色（`suggestion`）、青色（`info`）圆角框 + 置于框外不遮字的编号徽章 + 右上角 `LIGHT/DARK 390px` 视图标签；
- **多端同步呈现**：
  - `audit_report.html`：每条修改意见卡片内置圈注预览图（点击可弹窗放大）、顶部支持“仅看带圈注截图”筛选与“展开必改项”一键查看；
  - `audit_report.md`：新增“重点问题图文圈注证据”章节，直接内嵌 `blocker`/`major`/`minor` 的圈注截图；
  - `audit_report.pdf`：默认同源生成A4出版级审稿单，按 **P0阻断红线 → P1发前必改 → P2发前复核 → P3择机优化（单篇/模板/来稿分流） → Info状态留痕** 与 **五大审校域 × 四类责任角色** 分层排布，P0/P1/P2左文右图直出圈注证据，末页附三审三校签发栏；亦可用 `python3 -m editorial_review pdf --report audit_report.json --out audit_report.pdf` 独立重出；
  - `audit_report.json`：`issue.location.screenshot_ref` 与 `issue.evidence.annotated_evidence_path` 同步记录相对路径，方便机器人发图卡片。

---

## 五、统一跨源检索、DeepSeek Tool Calling 查证与可选知识库入库

`editorial_review/search/` 把本机收藏库、草稿库和搜狗低频兜底组成统一检索面；另可选接入两类外部 stdio MCP 服务端（默认关闭，在本机配置中填写命令后启用，见下方“启用外部通道”）。入库只经知识库网关暂存，不直写正式知识库：

| 层级 | 通道名 | 来源与机制 | 成本与风控 |
|---|---|---|---|
| L0 知识库（可选） | `brain_library` | 本机配置 `brain_mcp_cmd` 指向提供 `lib_search` / `lib_read` / `lib_contribute` 的 MCP 网关 | 零风控，覆盖制度、通知与往期归档 |
| L1 本机即时库 | `local_saved` + `local_drafts` | `.local/draft_archive/saved_articles.sqlite3`（精读收藏）+ `draft_archive.sqlite3`（审稿草稿） | 离线毫秒级、全字段脱敏 |
| L1.5 公众号归档库（可选） | `orangepi_wemp` | 本机配置 `wemp_mcp_cmd` 指向自建的 `wechat-mp-research` 类只读 MCP | 默认仅读已归档正文（`fetch_if_missing=False`） |
| L3 全网低频兜底 | `sogou_weixin` | `weixin.sogou.com` 低频查询（15s间隔 + 10分钟缓存；遇反爬验证立刻停止并冷却15分钟，绝不打码/绕过） | 仅前序召回不足或显式 `--scope sogou` 触发 |
| L4 人机接力闭环 | `import-html` | 使用者在浏览器中自行通过验证、另存 HTML 后导入本机已收藏库，可再暂存入知识库 `_inbox` | 零自动化风控 |

### 1. 开启 DeepSeek 审稿时自动查库（Tool Calling）

在 `run`、`audit`、`semantic` 或 `drafts refresh` 时附加 `--enable-search`：
- **`deepseek-chat` / `qwen-plus` / `gpt-4.1-mini` 等支持函数调用的模型**：自动挂载4个只读工具（`wechat_search`、`wechat_search_account`、`wechat_read_article`、`ustc_kb_search`，最多5轮/12次调用），模型遇不确定届次、头衔、口径时自动查已启用的知识库、历史推文与专名库，完整查证轨迹写入 `semantic_findings.json` 与 `entity_checks.json` 的 `search_trace`。
- **`deepseek-reasoner` 等推理模型**：自动对 `entity_verification_queue` 前4个待核专名预查已启用的知识库、公众号归档库与本地库并注入 `historical_search_context`，无需额外配置。

```bash
editorial-review run "<微信链接或本地文件>" \
  --out <输出目录> \
  --org org_ustc_yzjt \
  --llm-provider deepseek --llm-model deepseek-chat \
  --enable-search --save-kb-candidates
```

### 2. 暂存进知识库 `_inbox`（需已启用知识库网关；不直写正式库）

```bash
# 1. 预演暂存（默认 plan，dry_run=True，不改动 brain）
editorial-review drafts stage-to-brain <draft_id> --tags 支教团 培训
editorial-review search stage-to-brain <article_id> --tags 青春科大

# 2. 确认无误后显式 --apply 执行 stage，暂存进知识库 _inbox（仍须知识库维护者审阅后归位）
editorial-review drafts stage-to-brain <draft_id> --apply

# 3. 导出单篇公众号归档包（含 SHA-256 回执）
editorial-review search export-archive <article_id> --out /path/to/archive_dir
```

### 3. 启用外部通道（可选）

在本机配置文件 `~/.config/editorial-review/config.json`（Windows 为 `%APPDATA%/editorial-review/config.json`，平滑兼容旧 `ustc-editorial-review` 目录）中填写命令数组或字符串；也可用环境变量 `EDITORIAL_BRAIN_MCP_CMD`、`EDITORIAL_WEMP_MCP_CMD` 临时覆盖。未配置时两条通道报告“未配置”并自动跳过，不发起任何网络连接。

```json
{
  "workspace_dir": "/path/to/工作区",
  "brain_mcp_cmd": ["ssh", "my-server", "python3", "/path/to/library-gateway.py"],
  "wemp_mcp_cmd": ["ssh", "my-server", "wechat-mp-research-mcp"]
}
```

### 4. 标准零依赖 stdio MCP 服务端（供 Claude / Codex / Kimi / Cursor / CherryStudio 复用）

提供10个工具：`wechat_search`、`wechat_search_account`、`wechat_read_article`、`stage_to_brain_inbox`、`wechat_list_accounts`、`wechat_find_accounts`、`draft_search`、`ustc_kb_search`、`wechat_album_fetch`、`wechat_search_status`。

在任意支持 stdio MCP 的客户端配置中加入（安装全局 CLI `make install` 后无需手写 `PYTHONPATH`）：

```json
{
  "mcpServers": {
    "editorial-wechat-search": {
      "command": "editorial-review",
      "args": ["mcp"]
    }
  }
}
```
