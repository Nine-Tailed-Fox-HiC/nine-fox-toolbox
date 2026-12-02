# YG Agent 保活（8771 控制面）—— 纯净版，不含 AI 桥 8770
# 常驻后台，每 20 秒探一次；不在就拉起。
# 由计划任务 YG-PSAgent 以 RunLevel=Highest 常驻运行（ExecutionTimeLimit=PT0S 无限，
# RestartCount=3 / PT1M：本脚本自己被系统杀掉时，任务计划会重启它）。
# 不负责重启 Photoshop —— PS 有自己的入口 ps-env-apply.ps1，混在一起会互相踩。
#
# 2026-11-26：这是「纯净版」的 keepalive —— 只管 8771，不管 8770。
# 需要 AI 去背 / 放大 / 补图，用「Adobe Python Shop 2027 九尾版 Ps-AI优化」那个包。

$ErrorActionPreference = 'Continue'

# ---------- 根目录与解释器：优先 config.json，回落工作区布局 ----------
$root = Split-Path $PSScriptRoot -Parent
if (-not (Test-Path (Join-Path $root 'agent'))) { $root = 'A:\工作区\photoshop' }

$cfgFile = Join-Path $root 'config.json'
$cfg = $null
if (Test-Path $cfgFile) {
  try { $cfg = Get-Content $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
}

$py = $null
if ($env:YG_PYTHON) { $py = $env:YG_PYTHON }
if (-not $py -and $cfg -and $cfg.python) { $py = [string]$cfg.python }
if (-not $py) {
  $venvPy = Join-Path $root 'venv\Scripts\python.exe'
  if (Test-Path $venvPy) { $py = $venvPy }
}
if (-not $py) {
  $sPy = 'S:\yg-apps\PS-九尾\包体\venv\Scripts\python.exe'
  if (Test-Path $sPy) { $py = $sPy }
}
if (-not $py) {
  $c = Get-Command python.exe -ErrorAction SilentlyContinue
  if ($c) { $py = $c.Source }
}

$agent = Join-Path $root 'agent\psagent.py'
$logDir = Join-Path $root 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir 'keepalive.log'

function L($m) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Add-Content -Path $log -Encoding UTF8 }

function Test-Port([int]$port) {
  $c = New-Object Net.Sockets.TcpClient
  try {
    $ar = $c.BeginConnect('127.0.0.1', $port, $null, $null)
    if (-not $ar.AsyncWaitHandle.WaitOne(1200)) { return $false }
    $c.EndConnect($ar)
    return $true
  } catch {
    return $false
  } finally {
    try { $c.Close() } catch { }
  }
}

L "---- keepalive(纯净版) 启动 pid=$PID ----"
L "root=$root"
L "python=$py"
if (-not $py) { L '严重: 找不到 python.exe' }
elseif (-not (Test-Path $py)) { L "严重: python 不存在 $py" }
if (-not (Test-Path $agent)) { L "严重: psagent.py 不存在 $agent" }

$restartAgent = 0
$lastAgent = $null

while ($true) {
  # ---------- 8771 控制面 ----------
  $a = Test-Port 8771
  if ($a -ne $lastAgent) {
    L ("8771 " + $(if ($a) { '在线' } else { '掉线' }))
    $lastAgent = $a
  }
  if (-not $a -and $py) {
    $restartAgent++
    if ($restartAgent -le 200 -or ($restartAgent % 50) -eq 0) { L "8771 第 $restartAgent 次拉起" }
    try {
      # -WindowStyle Hidden 与 -RedirectStandardOutput 冲突（前者要 UseShellExecute，
      # 后者要带管道的 CreateProcess），改成 -NoNewWindow + 重定向。
      Start-Process -FilePath $py `
        -ArgumentList @('-X', 'utf8', $agent) `
        -WorkingDirectory (Join-Path $root 'agent') `
        -NoNewWindow `
        -RedirectStandardOutput (Join-Path $logDir 'psagent.out.log') `
        -RedirectStandardError (Join-Path $logDir 'psagent.err.log')
      Start-Sleep -Seconds 8
      if (Test-Port 8771) { L "8771 拉起成功" } else { L "8771 拉起后仍不在线（看 logs\psagent.err.log）" }
    } catch {
      L "8771 起失败: $($_.Exception.Message)"
    }
  }

  Start-Sleep -Seconds 20
}
