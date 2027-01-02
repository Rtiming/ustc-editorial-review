<#
.SYNOPSIS
  推文与新闻稿审核工具（ustc-editorial-review）Windows PowerShell 一键部署脚本
.DESCRIPTION
  面向指导教师办公电脑、团学编辑部或独立审稿机器，自动安装 Python 依赖、Playwright Chromium、
  初始化独立业务工作区（与草稿运行态物理分离），输出纯本地 review-only MCP 配置并执行 doctor 验收。
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\bootstrap.ps1 -Workspace "$HOME\Documents\推文审核工作区" -Org org_ustc_stgzw
#>

param(
    [string]$Workspace = "",
    [string]$Org = "",
    [string]$CreateOrg = "",
    [string]$OrgTitle = "",
    [string]$Python = "python",
    [switch]$SkipBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

Write-Host "[1/4] 安装 Python 包与审稿/渲染/Word 依赖..."
& $Python -m pip install -e "$RepoRoot[render,docx]"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not $SkipBrowser) {
    Write-Host "[2/4] 安装离线排版渲染与 PDF 导出所需的 Playwright Chromium..."
    & $Python -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "[2/4] 已跳过 Chromium 安装（仅支持纯文字预审 --skip-render --no-pdf）"
}

$DoctorTier = "standalone"
if ($Workspace -ne "") {
    Write-Host "[3/4] 初始化并绑定团队业务工作区: $Workspace"
    $InitArgs = @("-m", "editorial_review", "workspace", "init", $Workspace, "--bind")
    if ($Org -ne "") { $InitArgs += @("--org", $Org) }
    if ($CreateOrg -ne "") { $InitArgs += @("--create-org", $CreateOrg) }
    if ($OrgTitle -ne "") { $InitArgs += @("--org-title", $OrgTitle) }
    & $Python @InitArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (-not $SkipBrowser) { $DoctorTier = "team" }
} else {
    Write-Host "[3/4] 未指定 -Workspace，保持 Tier 1 零配置单机基线模式"
}

Write-Host "[4/4] 执行四平面与部署层级自检 (tier=$DoctorTier)..."
& $Python -m editorial_review doctor --tier $DoctorTier
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "部署完成。可粘贴给 AI 客户端的纯本地审稿 MCP 配置："
$McpArgs = @("-m", "editorial_review", "mcp-config", "--mode", "review-only", "--absolute-command")
$EffectiveOrg = if ($Org -ne "") { $Org } else { $CreateOrg }
if ($EffectiveOrg -ne "") { $McpArgs += @("--default-org", $EffectiveOrg) }
& $Python @McpArgs
