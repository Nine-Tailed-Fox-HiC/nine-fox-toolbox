param([int]$WaitSec = 180)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = 'A:\工作区\photoshop\dist\PS-九尾'
$py = 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe'

function Agent([string]$method, [hashtable]$params = @{}) {
  $json = @{ jsonrpc = '2.0'; id = 1; method = $method; params = $params } | ConvertTo-Json -Compress -Depth 8
  $bytes = [Text.Encoding]::UTF8.GetBytes($json)
  try {
    $r = Invoke-WebRequest 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' -Body $bytes -TimeoutSec 240 -UseBasicParsing
    return ($r.Content | ConvertFrom-Json)
  } catch { return $null }
}

Write-Host ''
Write-Host '=== 1) 等 CEP 面板上线 ===' -ForegroundColor Cyan
$alive = $false
for ($i = 0; $i -lt [int]($WaitSec / 2); $i++) {
  $s = Agent 'panel.state'
  if ($s -and $s.result -and $s.result.alive) { $alive = $true; break }
  Start-Sleep -Seconds 2
}
if (-not $alive) {
  Write-Host '  面板还没连接。请在 PS 里点：窗口(W) -> 扩展 (旧版) -> YG Agent（带 ▶ 的那一项）' -ForegroundColor Yellow
  Write-Host '  然后重跑本脚本。' -ForegroundColor Yellow
  exit 2
}
Write-Host '  面板已连接 ✔' -ForegroundColor Green

Write-Host ''
Write-Host '=== 2) 五件事自检（建文档/改图层/导出/缩略图/AI） ===' -ForegroundColor Cyan
& $py -X utf8 (Join-Path $root 'tools\verify_five.py')
$five = $LASTEXITCODE
Write-Host "  verify_five exit=$five"

Write-Host ''
Write-Host '=== 3) 三通道自检（HTTP / MCP / CLI） ===' -ForegroundColor Cyan
& $py -X utf8 (Join-Path $root 'tools\verify_channels.py')
$ch = $LASTEXITCODE
Write-Host "  verify_channels exit=$ch"

Write-Host ''
Write-Host '=== 4) 体检 ===' -ForegroundColor Cyan
& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tools\doctor.ps1')
$doc = $LASTEXITCODE

Write-Host ''
Write-Host '=== 汇总 ===' -ForegroundColor Cyan
Write-Host ("  面板      : {0}" -f $(if ($alive) { 'OK' } else { 'FAIL' }))
Write-Host ("  五件事    : exit={0}" -f $five)
Write-Host ("  三通道    : exit={0}" -f $ch)
Write-Host ("  体检      : exit={0}" -f $doc)
if ($five -eq 0 -and $ch -eq 0 -and $doc -eq 0) { Write-Host '  全部通过 ✔' -ForegroundColor Green; exit 0 }
exit 1
