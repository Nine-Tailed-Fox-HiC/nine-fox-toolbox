# 以当前（高完整性）身份重启 psagent.py，并可选强杀 Photoshop
# 用法：由已提权的 Photoshop 通过 File.execute() 拉起 tools\restart-agent.cmd 调用，
#       或由计划任务 YG-PSAgent（RunLevel=Highest）直接调用。
$ErrorActionPreference = 'Continue'
$root  = if ($env:YG_HOME) { $env:YG_HOME }
         else { Split-Path $PSScriptRoot -Parent }
$py = if ($env:YG_PYTHON) { $env:YG_PYTHON }
      elseif (Test-Path (Join-Path $PSScriptRoot '..\venv\Scripts\python.exe')) { Join-Path $PSScriptRoot '..\venv\Scripts\python.exe' }
      elseif (Test-Path 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe') { 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe' }
      else { (Get-Command python).Source }
$agent = Join-Path $root 'agent\psagent.py'
$log   = Join-Path $root 'logs\restart-agent.log'

function L($m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content -Path $log -Encoding utf8 }
L '---- restart 开始 ----'

$who = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$isAdmin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
L "user=$who admin=$isAdmin"

# 0) 若存在 logs\kill-ps.flag，先强杀 Photoshop（本脚本高权限，不受中等完整性限制）
$flag = Join-Path $root 'logs\kill-ps.flag'
if (Test-Path $flag) {
    Get-Process Photoshop -ErrorAction SilentlyContinue | ForEach-Object {
        try { Stop-Process -Id $_.Id -Force -ErrorAction Stop; L "killed photoshop pid $($_.Id)" }
        catch { L "kill photoshop 失败: $($_.Exception.Message)" }
    }
    Remove-Item $flag -Force -ErrorAction SilentlyContinue
}

# 1) 干掉占用 8771 的进程，连同它的父进程（venv 的 python.exe 是 launcher，会 fork 出真正的解释器；
#    只杀子进程的话 launcher 还活着，下一轮又 fork 一个，日志里就会出现两三代「psagent 监听」）
$conns = Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue
$toKill = @()
foreach ($c in $conns) { $toKill += $c.OwningProcess }
# 再把所有命令行带 psagent.py 的 python 都加进来（父子都杀）
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'psagent\.py' } |
    ForEach-Object { $toKill += $_.ProcessId }
$toKill = $toKill | Sort-Object -Unique
foreach ($id in $toKill) {
    try { Stop-Process -Id $id -Force -ErrorAction Stop; L "killed pid $id" }
    catch { L "kill $id 失败: $($_.Exception.Message)" }
}
Start-Sleep -Seconds 3
# 确认端口真空出来
$still = Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue
if ($still) { L "WARN 8771 仍被 pid=$($still.OwningProcess) 占着" } else { L 'port free' }

# 2) 起新的
# 2026-11-25 修（这一族坑踩了四次，把结论写清楚）：
#   ① -WindowStyle Hidden + -RedirectStandard*  → 报「系统找不到指定的文件」，300 秒不返回
#   ② -NoNewWindow          + -RedirectStandard* → 计划任务能跑，但调用方用
#      subprocess(capture_output=True) 时会挂死（psagent 是常驻进程，管道永不 EOF）
#   ③ ProcessStartInfo + CreateNoWindow + RedirectStandardOutput=true + BeginOutputReadLine
#      → 脚本自己 15 秒返回，但 psagent 的 8771 变成「端口在听、请求进来就断」
#      （`RemoteDisconnected`），因为 stdout 的宿主是那个已经退出的 PowerShell
#   ④ -WindowStyle Hidden 单独用（不带任何重定向） → 实测完全正常：
#      8771 在听、/health keys 完整、ping x3 usable=generator、jsx.eval 28.0.0 227 ms
# 所以就用 ④：不重定向。psagent 的日志由它自己写（logs\psagent.out.log 由计划任务那份重定向负责）。
try {
    $p = Start-Process -FilePath $py `
        -ArgumentList '-X', 'utf8', $agent `
        -WorkingDirectory (Join-Path $root 'agent') `
        -WindowStyle Hidden `
        -PassThru
    L "started pid=$($p.Id)"
} catch { L "start 失败: $($_.Exception.Message)" }

Start-Sleep -Seconds 5
$c2 = Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue
if ($c2) {
    L "OK LISTEN pid=$($c2.OwningProcess)"
    try {
        $h = Invoke-RestMethod 'http://127.0.0.1:8771/health' -TimeoutSec 8
        L "health methods=$($h.methods.Count)"
    } catch { L "health 失败: $($_.Exception.Message)" }
} else { L 'ERROR 8771 未监听' }
L '---- restart 结束 ----'
