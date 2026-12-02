$ErrorActionPreference = 'Continue'
function RPC($method, $params) {
  try {
    $json = ('{"jsonrpc":"2.0","id":1,"method":"' + $method + '","params":' + (ConvertTo-Json $params -Compress -Depth 8) + '}')
    $b = [Text.Encoding]::UTF8.GetBytes($json)
    $r = (Invoke-WebRequest -Uri 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' -Body $b -TimeoutSec 180 -UseBasicParsing).Content | ConvertFrom-Json
    return $r
  } catch { return $null }
}
$fail = 0
Write-Host '===== YG Photoshop 体检 =====' -ForegroundColor Cyan

# 1) PS 进程
# PS 刚启动时窗口还没建好，给最多 ~15 秒
$p = $null
for ($i = 0; $i -lt 10; $i++) {
    $p = Get-Process Photoshop -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($p) { break }
    Start-Sleep -Milliseconds 1500
}
if ($p) { Write-Host ("[OK]   Photoshop 运行中  pid={0}  内存={1:N0} MB" -f $p.Id, ($p.WorkingSet64 / 1MB)) -ForegroundColor Green }
else {
    $any = Get-Process Photoshop -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($any) { Write-Host ("[!!]   Photoshop 进程在（pid={0}）但没有窗口（可能还在加载）" -f $any.Id) -ForegroundColor Red }
    else { Write-Host '[!!]   Photoshop 未运行' -ForegroundColor Red }
    $fail++
}

# 2) 控制面 8771
$h = $null
try { $h = Invoke-RestMethod 'http://127.0.0.1:8771/health' -TimeoutSec 8; Write-Host ("[OK]   控制面 :8771  方法数={0}" -f @($h.methods).Count) -ForegroundColor Green }
catch { Write-Host '[!!]   控制面 :8771 未响应' -ForegroundColor Red; $fail++ }

# 3) PS 执行通道：COM 与 CEP 面板至少一条通
$comOk = $false; $panelOk = $false
if ($h) {
  $t0 = Get-Date
  $j = RPC 'jsx.eval' @{ source = 'app.version' }
  $msCom = [math]::Round(((Get-Date) - $t0).TotalMilliseconds)
  if ($j -and $j.result.ok) {
    $comOk = $true
    Write-Host ("[OK]   通道 COM  （{0} ms）" -f $msCom) -ForegroundColor Green
  } else {
    Write-Host '[..]   通道 COM   不可用' -ForegroundColor Yellow
  }
$genOk = $false
try {
  $gh = Invoke-RestMethod 'http://127.0.0.1:8772/health' -TimeoutSec 4 -EA Stop
  if ($gh.ok) {
    $g0 = Get-Date
    $gj = ('{"jsx":"app.version","timeout":15000}')
    $gb = [Text.Encoding]::UTF8.GetBytes($gj)
    $gr = Invoke-RestMethod 'http://127.0.0.1:8772/exec' -Method Post -Body $gb -ContentType 'application/json; charset=utf-8' -TimeoutSec 20
    $gMs = [math]::Round(((Get-Date) - $g0).TotalMilliseconds)
    if ($gr.ok) {
      $genOk = $true
      Write-Host ("[OK]   通道 Generator 8772（{0} ms，PS 内 node 插件，零 UI）" -f $gMs) -ForegroundColor Green
    } else { Write-Host '[..]   Generator 8772 在线但 /exec 失败' -ForegroundColor Yellow }
  } else { Write-Host '[..]   Generator 8772 /health 不 ok' -ForegroundColor Yellow }
} catch { Write-Host '[..]   Generator 8772 未响应（不影响其它通道）' -ForegroundColor DarkGray }

  $s = RPC 'panel.state' @{}
  if ($s -and $s.result.alive) {
    $t1 = Get-Date
    $e = RPC 'ps.exec' @{ jsx = 'app.version'; timeout = 20 }
    $msP = [math]::Round(((Get-Date) - $t1).TotalMilliseconds)
    if ($e -and $e.result.ok) {
      $panelOk = $true
      Write-Host ("[OK]   通道 CEP 面板（{0} ms，进程内 evalScript）" -f $msP) -ForegroundColor Green
    } else { Write-Host '[..]   面板在线但 ps.exec 失败' -ForegroundColor Yellow }
  } else { Write-Host '[..]   CEP 面板未打开（可选加速；Generator/COM 已够用）' -ForegroundColor DarkGray
           Write-Host '         点一次可省 100~200 ms：PS → 窗口(W) → 扩展 (旧版)（带 ▶）→ YG Agent' -ForegroundColor DarkGray }
  if (-not ($comOk -or $panelOk -or $genOk)) {
    if ($s -and $s.result.alive) { Write-Host '[!!]   没有任何可用的 PS 执行通道' -ForegroundColor Red; $fail++ }
    else { Write-Host '[..]   当前没有 PS 执行通道（面板/Generator/COM 都不通；AI 桥与文件处理不受影响）' -ForegroundColor DarkGray }
  }
}

# 4) PS 元信息与文档
if ($comOk -or $panelOk -or $genOk) {
  $r = RPC 'app.info' @{ live = $true }
  if ($r -and $r.result.ok) { Write-Host ("[OK]   PS {0}  语言={1}  打开文档={2}" -f $r.result.version, $r.result.locale, $r.result.openDocs) -ForegroundColor Green }
  else { Write-Host '[!!]   app.info 失败' -ForegroundColor Red; $fail++ }
  $d = RPC 'doc.list' @{}
  if ($d -and $d.result.ok) { Write-Host ("[..]   当前文档 {0} 个" -f @($d.result.docs).Count) -ForegroundColor Gray }
}

# 5) AI 桥 8770
try {
  $a = Invoke-RestMethod 'http://127.0.0.1:8770/health' -TimeoutSec 8
  $ok = ($a.models.PSObject.Properties | Where-Object { $_.Value.exists }).Count
  Write-Host ("[OK]   AI 桥 :8770  模型 {0} 个就绪  providers={1}" -f $ok, ($a.providers_available -join ',')) -ForegroundColor Green
} catch { Write-Host '[!!]   AI 桥 :8770 未响应' -ForegroundColor Red; $fail++ }

# 6) 磁盘
foreach ($k in 'S', 'C', 'A') {
  $dr = Get-PSDrive $k -ErrorAction SilentlyContinue
  if ($dr) {
    $f = [math]::Round($dr.Free / 1GB, 1)
    $tag = if ($f -lt 10) { '[!!]' } else { '[OK]' }
    $col = if ($f -lt 10) { 'Red' } else { 'Green' }
    Write-Host ("{0}   {1}: 可用 {2} GB" -f $tag, $k, $f) -ForegroundColor $col
  }
}

Write-Host '=============================' -ForegroundColor Cyan
if ($fail -eq 0) { Write-Host '全部通过' -ForegroundColor Green; exit 0 } else { Write-Host ("有 {0} 项未通过" -f $fail) -ForegroundColor Red; exit 1 }
