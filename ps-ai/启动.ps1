# start.ps1 —— 启动 Adobe Photoshop 2027 九尾版（全程后台，不抢前台）
$ErrorActionPreference = 'Continue'
# 窗口标题（只影响标题栏那一行字；无控制台的宿主会抛异常，吞掉）
try { $Host.UI.RawUI.WindowTitle = 'Adobe Photoshop 2027 九尾版 V91.2' } catch { }
. (Join-Path $PSScriptRoot 'ps-jiuwei-discover.ps1')

$root = $script:YgRoot
$PSW = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
function Say($m) { Write-Host $m }

Say '== Adobe Photoshop 2027 九尾版 V91.2 启动 =='
Say "根目录: $root"
Say '（全程后台运行：不抢前台、不遮挡你的窗口）'

# ---------- 0) 探测 ----------
$psExe = Find-Photoshop
$pyExe = Find-Python
if (-not $psExe) { Say '· [!!] 找不到 Photoshop.exe，先跑 install.cmd，或设环境变量 YG_PS_EXE' }
else { Say "· Photoshop: $psExe" }
if ($pyExe) { Say "· Python: $pyExe" } else { Say '· [!!] 找不到 python.exe' }

# ---------- 1) 控制面 8771 ----------
$ag = $null
try { $ag = Invoke-RestMethod 'http://127.0.0.1:8771/health' -TimeoutSec 3 } catch { }
if (-not $ag) {
  Say '· 控制面未运行 → 计划任务 YG-PSAgent 拉起（免 UAC）'
  & schtasks.exe /run /tn "YG-PSAgent" | Out-Null
  for ($i = 0; $i -lt 25; $i++) {
    Start-Sleep -Seconds 2
    try { $ag = Invoke-RestMethod 'http://127.0.0.1:8771/health' -TimeoutSec 3; break } catch { }
  }
}
if ($ag) { Say "· 控制面就绪  methods=$(@($ag.methods).Count)" }
else { Say '· [!!] 控制面没起来，先跑 install.cmd，或看 logs\psagent.err.log' }

# ---------- 2) Photoshop ----------
$ps = Get-Process Photoshop -ErrorAction SilentlyContinue |
      Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $ps) {
  if ($psExe) {
    Say '· 启动 Photoshop（最小化直启，约 20–40 秒）'
    try { & "$root\tools\ps-env-apply.cmd" | Out-Null } catch { }
    $deadline = (Get-Date).AddSeconds(150)
    while ((Get-Date) -lt $deadline) {
      Start-Sleep -Seconds 3
      $p = Get-Process Photoshop -ErrorAction SilentlyContinue |
           Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
      if ($p) { Say "· Photoshop 就绪 pid=$($p.Id)"; break }
    }
  }
} else { Say "· Photoshop 已在运行 pid=$($ps.Id)" }

try { & "$PSW" -NoProfile -ExecutionPolicy Bypass -File "$root\tools\quiet-ps.ps1" | Out-Null } catch { }

# ---------- 3) CEP 面板 ----------
$aliveNow = $false
try {
  $body = '{"jsonrpc":"2.0","id":1,"method":"panel.state","params":{}}'
  $r = Invoke-WebRequest 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' `
    -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 5 -UseBasicParsing
  $aliveNow = [bool](($r.Content | ConvertFrom-Json).result.alive)
} catch { }
if ($aliveNow) { Say '· CEP 面板在线（进程内通道）' }
else {
  Say '· CEP 面板未打开 —— 靠 ps.exec 的那类方法暂不可用'
  Say '   PS 窗口 → 菜单 窗口(W) → 扩展 (旧版) → YG Agent'
  Say '   点完 PS 会记住工作区，以后自动恢复'
}

# ---------- 4) AI 桥 ----------
Say '· 启动 AI 桥'
try { & "$root\ai\start_bridge.ps1" | Out-Null } catch { Say '  AI 桥没起来（不影响 PS 操作类能力）' }

# ---------- 5) 体检 ----------
Say ''
if (Test-Path "$root\tools\doctor.ps1") { & "$root\tools\doctor.ps1" } 
$code = $LASTEXITCODE
Say ''
if ($code -eq 0) { Say '启动完成：全部就绪（后台运行中）' } else { Say '启动完成：有项目未通过，见上表' }
exit $code
