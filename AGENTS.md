# AGENTS.md

本仓库是推文与新闻稿预审引擎`editorial_review`的源码。给在本仓库工作的AI代理和贡献者。

## 四个平面

| 平面 | 位置 | 放什么 | 不放什么 |
|---|---|---|---|
| 代码 | 本仓库 | `src/`、`tests/`、`docs/`、`tools/`、随包公开基线规范库`src/editorial_review/baseline_rules/` | 业务稿件、审稿输出、SQLite、凭据、本机路径 |
| 业务工作区 | 使用者自选目录（含`editorial.workspace.json`） | `规范库/`、`cases/`、`research/` | 源码、缓存、凭据 |
| 本机配置 | `~/.config/editorial-review/config.json`（Windows为`%APPDATA%`，自动兼容旧`ustc-editorial-review`） | 工作区路径、可选外部MCP命令 | API Key、Cookie、微信临时参数 |
| 本机运行态 | `~/.local/state/editorial-review/`（Windows为`%LOCALAPPDATA%`） | SQLite、刷新句柄、浏览器Profile、修订记录 | 需要同步或公开的成品 |

## 规则

1. 代码里不写任何机器绝对路径、主机名或私人服务地址；路径统一经`editorial_review.paths`解析，外部MCP命令只从环境变量或本机配置读取。
2. 规则口径写在规范库JSON里，代码只实现`check_ref`对应的检查器。新增检查器要同时在规范库登记并补测试。
3. 随包基线只能用`tools/export_baseline_rules.py`从业务规范库导出，不手改；导出脚本拒绝本机路径、个人确认记录等片段。
4. 不提交微信`tempkey`、`sharer_shareinfo`、`pass_ticket`或任何API Key。遇微信或搜狗人机验证立即返回`verification_required`并停止，不绕过、不打码。
5. 知识库入库只经网关`lib_contribute`：默认`plan`预演，显式`--apply`才暂存进`_inbox`，不直写正式知识库。
6. 测试用合成数据，不放真实人名、稿件或账号。

## 验证

```bash
make lint
make test        # 默认用随包基线规范库，不读本机配置
make validate
```
