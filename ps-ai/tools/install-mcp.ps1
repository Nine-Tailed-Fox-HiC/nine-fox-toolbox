# 把 PS-九尾 的 MCP 服务器写进某个 Agent 的配置里
#   .\install-mcp.ps1                     # 只打印要贴的 JSON，不动文件
#   .\install-mcp.ps1 -Client doubao      # 写进豆包
#   .\install-mcp.ps1 -Client claude      # 写进 Claude Desktop
#   .\install-mcp.ps1 -Client cursor      # 写进 Cursor
#   .\install-mcp.ps1 -Client file -Path D:\some\mcp.json
param(
  [ValidateSet('none','doubao','claude','cursor','cline','file')]
  [string]$Client = 'none',
  [string]$Path = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $root 'ps-jiuwei-discover.ps1')

function Get-PyPath {
  $cfg = Get-YgConfig
  if ($cfg -and $cfg.python -and (Test-Path $cfg.python)) { return $cfg.python }
  $p = Find-Python
  if ($p) { return $p }
  return 'python'
}

$py = Get-PyPath
$srv = Join-Path $root 'mcp\ps_mcp_server.py'
if (-not (Test-Path $srv)) { Write-Host "找不到 $srv" -ForegroundColor Red; exit 2 }

# 用正斜杠，JSON 里反斜杠要转义，正斜杠最省事
$pyJ  = $py  -replace '\\','/'
$srvJ = $srv -replace '\\','/'

$obj = [ordered]@{
  mcpServers = [ordered]@{
    photoshop = [ordered]@{
      command = $pyJ
      args    = @($srvJ)
      env     = [ordered]@{ PYTHONUTF8 = '1'; PYTHONIOENCODING = 'utf-8' }
    }
  }
}
$json = $obj | ConvertTo-Json -Depth 8

Write-Host "==== Adobe Photoshop 2027 九尾版 MCP 配置 ====" -ForegroundColor Cyan
Write-Host "  python : $pyJ"
Write-Host "  服务器 : $srvJ"
Write-Host ""
Write-Host $json
Write-Host ""

if ($Client -eq 'none') {
  Write-Host "只打印，没写文件。要写就加 -Client doubao|claude|cursor|cline|file" -ForegroundColor Yellow
  exit 0
}

# 按客户端决定目标文件
switch ($Client) {
  'doubao' {
    # 豆包（桌面版 / 网页版）的 MCP 配置目录，没有就新建
    $dir = Join-Path $env:APPDATA 'Doubao\MCP'
    $target = Join-Path $dir 'mcp.json'
  }
  'claude' {
    $dir = Join-Path $env:APPDATA 'Claude'
    $target = Join-Path $dir 'claude_desktop_config.json'
  }
  'cursor' {
    $dir = Join-Path $env:USERPROFILE '.cursor'
    $target = Join-Path $dir 'mcp.json'
  }
  'cline' {
    $dir = Join-Path $env:APPDATA 'Code\User\globalStorage\saoudrizwan.claude-dev\settings'
    $target = Join-Path $dir 'cline_mcp_settings.json'
  }
  'file' {
    if (-not $Path) { Write-Host "file 模式要给 -Path" -ForegroundColor Red; exit 2 }
    $target = $Path
    $dir = Split-Path $target -Parent
  }
}

if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }

# 已有配置就合并（保留别人的服务器），没有就新建
$final = $obj
if (Test-Path $target) {
  try {
    $old = Get-Content $target -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($old.mcpServers) {
      $merged = [ordered]@{}
      foreach ($k in $old.mcpServers.PSObject.Properties.Name) {
        if ($k -ne 'photoshop') { $merged[$k] = $old.mcpServers.$k }
      }
      $merged['photoshop'] = $obj.mcpServers.photoshop
      $final = [ordered]@{ mcpServers = $merged }
      Write-Host "已有配置里还有这些服务器，会保留：$((($merged.Keys) | Where-Object { $_ -ne 'photoshop' }) -join ', ')" -ForegroundColor DarkGray
    }
    $bak = $target + '.bak-' + (Get-Date -Format 'yyyyMMddHHmmss')
    Copy-Item $target $bak -Force
    Write-Host "备份: $bak" -ForegroundColor DarkGray
  } catch {
    Write-Host "旧配置解析失败，直接覆盖（原文件已备份）" -ForegroundColor Yellow
    Copy-Item $target ($target + '.bak-broken') -Force -ErrorAction SilentlyContinue
  }
}

($final | ConvertTo-Json -Depth 8) | Set-Content -Path $target -Encoding UTF8
Write-Host ""
Write-Host "[ok] 已写入 $target" -ForegroundColor Green
Write-Host "     重启那个 Agent 让它重新读配置。" -ForegroundColor Green
