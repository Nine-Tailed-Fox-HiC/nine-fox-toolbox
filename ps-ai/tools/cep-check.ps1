# cep-check.ps1 — 面板"点之前"的环境预检
# 只读,不改任何东西,不抢前台。用途:用户点面板前确认环境没坏,点完确认是否连上。
param(
  [string]$AgentUrl = 'http://127.0.0.1:8771',
  [string]$ExtDir   = "$env:APPDATA\Adobe\CEP\extensions\yg.agent"
)
$ErrorActionPreference = 'Continue'
$fail = 0
function Ok($m)   { Write-Host "[OK]   $m" -ForegroundColor Green }
function Bad($m)  { Write-Host "[!!]   $m" -ForegroundColor Red; $script:fail++ }
function Warn($m) { Write-Host "[..]   $m" -ForegroundColor DarkGray }

Write-Host '===== CEP 面板环境预检 =====' -ForegroundColor Cyan

# 1) 扩展文件
$need = @('CSXS\manifest.xml', 'index.html', 'js\CSInterface.js', 'js\panel.js', 'jsx\bridge.jsx')
if (-not (Test-Path $ExtDir)) {
  Bad "扩展目录不存在: $ExtDir  → 跑 安装.cmd 或 tools\sync-dist.ps1"
} else {
  $miss = @()
  foreach ($f in $need) { if (-not (Test-Path (Join-Path $ExtDir $f))) { $miss += $f } }
  if ($miss.Count -eq 0) { Ok "扩展文件齐全（5 个）  $ExtDir" }
  else { Bad ("缺文件: " + ($miss -join ', ')) }
  # 2) manifest 关键字段
  $mf = Join-Path $ExtDir 'CSXS\manifest.xml'
  if (Test-Path $mf) {
    $x = [xml](Get-Content $mf -Raw -Encoding UTF8)
    $menu = $x.ExtensionManifest.DispatchInfoList.Extension.DispatchInfo.UI.Menu
    $hosts = ($x.ExtensionManifest.ExecutionEnvironment.HostList.Host | ForEach-Object { "$($_.Name)$($_.Version)" }) -join ' '
    if ($menu) { Ok "manifest 菜单名 = $menu" } else { Bad 'manifest 里没有 <Menu>' }
    Warn "manifest HostList = $hosts"
    if ($hosts -notmatch 'PHSP|PHXS') { Bad 'HostList 不含 PHSP/PHXS' }
  }
}

# 3) PlayerDebugMode（CSXS.9~13）
$bad = @()
foreach ($v in 9..13) {
  $k = "HKCU:\Software\Adobe\CSXS.$v"
  $p = (Get-ItemProperty $k -Name PlayerDebugMode -ErrorAction SilentlyContinue).PlayerDebugMode
  if ($p -ne '1') { $bad += "CSXS.$v=$p" }
}
if ($bad.Count -eq 0) { Ok 'PlayerDebugMode CSXS.9~13 全部 = 1' } else { Bad ("PlayerDebugMode 缺: " + ($bad -join ', ')) }

# 4) 控制面与面板状态
try {
  $h = Invoke-RestMethod "$AgentUrl/health" -TimeoutSec 5
  Ok ("控制面 :8771 在线  方法 {0} 个" -f @($h.methods).Count)
  $body = '{"jsonrpc":"2.0","id":1,"method":"panel.state","params":{}}'
  $s = (Invoke-WebRequest "$AgentUrl/" -Method Post -ContentType 'application/json; charset=utf-8' `
        -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 8 -UseBasicParsing).Content | ConvertFrom-Json
  if ($s.result.alive) { Ok 'CEP 面板已连接（ps.exec / doc.* 可用）' }
  else {
    Warn 'CEP 面板尚未连接 —— 需要人点一次（PS 是否在跑见下）'
    $ps = Get-Process Photoshop -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -ne '' } | Select-Object -First 1
    if ($ps) {
      Warn ("PS 在跑: pid={0} 窗口={1}" -f $ps.Id, $ps.MainWindowTitle)
      Write-Host '       操作：切到 PS → 窗口(W) → 扩展 (旧版)（带 ▶ 的那项）→ YG Agent' -ForegroundColor Yellow
      Write-Host '       不要点「在 Exchange 上查找扩展 (旧版)…」，那个会开网页' -ForegroundColor Yellow
    } else { Bad 'PS 没在跑 → 先双击 启动.cmd' }
  }
} catch { Bad "控制面 :8771 连不上（$($_.Exception.Message)）→ 先双击 启动.cmd" }

Write-Host ''
if ($fail -eq 0) { Write-Host '预检通过：点面板即可用' -ForegroundColor Green; exit 0 }
else { Write-Host "预检有 $fail 项问题，先修再看" -ForegroundColor Yellow; exit 1 }
