#!/usr/bin/env bash
# 推文、秀米与新闻稿审校工具（editorial-review）macOS / Linux 一键部署脚本
# 支持 Tier 1（standalone 单机零配置层）与 Tier 2（team 独立工作区 + 视觉渲染 + review-only MCP 层）
#
# 示例：
#   bash tools/bootstrap.sh
#   bash tools/bootstrap.sh --workspace "$HOME/editorial-workspace" --org org_general_team
#   bash tools/bootstrap.sh --workspace "$HOME/editorial-workspace" --create-org org_my_team --org-title "星海新媒体中心"

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON:-python3}"
WORKSPACE_DIR=""
DEFAULT_ORG=""
CREATE_ORG=""
ORG_TITLE=""
SKIP_BROWSER=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) WORKSPACE_DIR="$2"; shift 2 ;;
    --org) DEFAULT_ORG="$2"; shift 2 ;;
    --create-org) CREATE_ORG="$2"; shift 2 ;;
    --org-title) ORG_TITLE="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    --skip-browser) SKIP_BROWSER=1; shift ;;
    -h|--help)
      echo "用法: bash tools/bootstrap.sh [--workspace <工作区目录>] [--org <默认组织ID>] [--create-org <新组织ID> --org-title <组织全称>] [--skip-browser]"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 1
      ;;
  esac
done

echo "[1/4] 安装 Python 包与审稿/渲染/Word 依赖..."
"$PYTHON_BIN" -m pip install -e "${REPO_ROOT}[render,docx]"

if [[ "$SKIP_BROWSER" -eq 0 ]]; then
  echo "[2/4] 安装离线排版渲染与 PDF 导出所需的 Playwright Chromium..."
  "$PYTHON_BIN" -m playwright install chromium
else
  echo "[2/4] 已跳过 Chromium 安装（仅支持纯文字预审 --skip-render --no-pdf）"
fi

if [[ -n "$WORKSPACE_DIR" ]]; then
  echo "[3/4] 初始化并绑定团队业务工作区: $WORKSPACE_DIR"
  INIT_ARGS=("workspace" "init" "$WORKSPACE_DIR" "--bind")
  [[ -n "$DEFAULT_ORG" ]] && INIT_ARGS+=("--org" "$DEFAULT_ORG")
  [[ -n "$CREATE_ORG" ]] && INIT_ARGS+=("--create-org" "$CREATE_ORG")
  [[ -n "$ORG_TITLE" ]] && INIT_ARGS+=("--org-title" "$ORG_TITLE")
  "$PYTHON_BIN" -m editorial_review "${INIT_ARGS[@]}"
  DOCTOR_TIER="team"
  [[ "$SKIP_BROWSER" -eq 1 ]] && DOCTOR_TIER="standalone"
else
  echo "[3/4] 未指定 --workspace，保持 Tier 1 零配置单机基线模式"
  DOCTOR_TIER="standalone"
fi

echo "[4/4] 执行四平面与部署层级自检 (tier=${DOCTOR_TIER})..."
"$PYTHON_BIN" -m editorial_review doctor --tier "$DOCTOR_TIER"

echo ""
echo "部署完成。可粘贴给 AI 客户端的纯本地审稿 MCP 配置："
MCP_ARGS=("mcp-config" "--mode" "review-only" "--absolute-command")
[[ -n "${DEFAULT_ORG:-$CREATE_ORG}" ]] && MCP_ARGS+=("--default-org" "${DEFAULT_ORG:-$CREATE_ORG}")
"$PYTHON_BIN" -m editorial_review "${MCP_ARGS[@]}"
