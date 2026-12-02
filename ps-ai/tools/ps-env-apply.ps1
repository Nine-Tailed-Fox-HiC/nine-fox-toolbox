param([switch]$NoLaunch)
$ErrorActionPreference = 'Continue'
$log = 'A:\工作区\photoshop\logs\ps-env.log'
function L($m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content $log }
L '==== ps-env-apply (PS 2027 / 28.0) ===='

$base = 'S:\Photoshop\包体\Adobe Photoshop 2027'
$exe  = Join-Path $base 'Photoshop.exe'

# 0) 关掉残留实例。规矩：优先 WM_CLOSE，不许上来就 taskkill。
#    只有 WM_CLOSE 明确无响应（主线程死锁时常见）才转硬杀，并在日志里写清楚。
$left = @(Get-Process Photoshop -ErrorAction SilentlyContinue)
if ($left.Count -gt 0) {
  Add-Type -Namespace YG -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr h, uint m, IntPtr w, IntPtr l);
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr l);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
[DllImport("user32.dll")] public static extern int GetClassNameW(IntPtr h, System.Text.StringBuilder s, int n);
public delegate bool EnumWindowsProc(IntPtr h, IntPtr l);
'@ -ErrorAction SilentlyContinue
  foreach ($proc in $left) {
    $targetPid = $proc.Id
    $main = [IntPtr]::Zero
    $cb = [YG.Win+EnumWindowsProc]{
      param($h, $l)
      $p = 0
      [YG.Win]::GetWindowThreadProcessId($h, [ref]$p) | Out-Null
      if ($p -eq $script:targetPid) {
        $sb = New-Object System.Text.StringBuilder 128
        [YG.Win]::GetClassNameW($h, $sb, 128) | Out-Null
        if ($sb.ToString() -eq 'Photoshop') { $script:main = $h; return $false }
      }
      return $true
    }
    $script:targetPid = $targetPid
    [YG.Win]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
    $h = $script:main
    if ($h -ne [IntPtr]::Zero) {
      L "WM_CLOSE -> Photoshop pid=$targetPid hwnd=$h"
      [YG.Win]::PostMessageW($h, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
    } else {
      L "找不到主窗口，pid=$targetPid 直接进硬杀分支"
    }
    $waited = 0
    while (-not $proc.HasExited -and $waited -lt 20) { Start-Sleep -Milliseconds 500; $waited += 0.5; $proc.Refresh() }
    if (-not $proc.HasExited) {
      L "WM_CLOSE 20 秒无响应（主线程可能死锁），转硬杀 pid=$targetPid"
      try { $proc.Kill(); L "killed Photoshop $targetPid" } catch { L "kill fail: $($_.Exception.Message)" }
    } else {
      L "WM_CLOSE 生效，pid=$targetPid 已退出（等了 $waited 秒）"
    }
  }
  Start-Sleep -Seconds 3
}

# 1) Generator 的 yg.agent 插件必须就位，否则 8772 起不来、psagent 只剩 COM 兜底
$plugDir = Join-Path $base 'Plug-ins\Generator'
$agent   = Join-Path $plugDir 'yg.agent'
if (-not (Test-Path $agent)) {
  $src = Join-Path 'U:\PS-2026-backup\Photoshop\App\Program Files\Adobe\Adobe Photoshop 2026\Plug-ins\Generator\yg.agent'
  if (Test-Path $src) {
    if (-not (Test-Path $plugDir)) { New-Item -ItemType Directory -Path $plugDir -Force | Out-Null }
    Copy-Item $src $agent -Recurse -Force
    L "copied yg.agent from backup"
  } else {
    L "WARN yg.agent 缺失且备份里也没有：$src"
  }
} else {
  L 'yg.agent ok'
}

# 2) 暂存目录：优先 config.json 的 data_dir，其次包根\数据，最后才回落 S:\PS-Scratch
#    2026-11-20 改：原来写死 S:\PS-Scratch，与实际「数据」分类不符（S:\Photoshop\数据 一直空着）。
#    现在 PS 的 Photoshop Temp* 会落到 config.json 里写的 data_dir，默认就是包根的 数据\。
$YgRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ScratchDir = $null
$cfgFile = Join-Path $YgRoot 'config.json'
if (Test-Path $cfgFile) {
  try {
    $cfg = Get-Content $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.data_dir) { $ScratchDir = [string]$cfg.data_dir }
  } catch { }
}
if (-not $ScratchDir) {
  $cand = Join-Path $YgRoot '数据'
  if (Test-Path $cand) { $ScratchDir = $cand }
}
if (-not $ScratchDir -and (Test-Path 'S:\PS-Scratch')) { $ScratchDir = 'S:\PS-Scratch' }
if (-not $ScratchDir) { $ScratchDir = Join-Path $YgRoot '数据' }
if (-not (Test-Path $ScratchDir)) { New-Item -ItemType Directory -Path $ScratchDir -Force | Out-Null }
$OldTemp = $env:TEMP
$env:TEMP = $ScratchDir
$env:TMP  = $ScratchDir
L ('scratch -> ' + $ScratchDir + '  (old TEMP: ' + $OldTemp + ')')

# 3) 清 Photoshop Temp* 残留：崩溃残留会让 Adobe IPM 转交失败 -> COM 0x80080005
Start-Sleep -Seconds 2
for ($try = 1; $try -le 3; $try++) {
  $left = @(Get-ChildItem $ScratchDir, $OldTemp -Filter 'Photoshop Temp*' -Force -ErrorAction SilentlyContinue)
  if ($left.Count -eq 0) { break }
  foreach ($f in $left) {
    try { Remove-Item $f.FullName -Force -ErrorAction Stop }
    catch { Write-Host ('  [warn] drop ' + $f.Name + ': ' + $_.Exception.Message) }
  }
  Start-Sleep -Seconds 2
}
$still = @(Get-ChildItem $ScratchDir, $OldTemp -Filter 'Photoshop Temp*' -Force -ErrorAction SilentlyContinue)
if ($still.Count -gt 0) {
  Write-Host ('  [warn] still ' + $still.Count + ' Photoshop Temp* left')
} else {
  Write-Host '  [ok] Photoshop Temp* cleaned'
}

# 4) 启动（28.0 是官方安装版，工作目录就用安装目录）
if (-not $NoLaunch) {
  if (-not (Test-Path $exe)) {
    Write-Host ('  [ERR] 找不到 ' + $exe)
    L ('ERR exe missing: ' + $exe)
  } else {
    # 关键：绝对不能加 -WindowStyle Minimized。
    # 在这个 PS 版本上它不是「最小化」而是主窗口整个隐藏（IsWindowVisible=False 且 IsIconic=False）。
    # 窗口一隐藏，COM 服务器 Photoshop.Application 就握手超时，DCOM 会每 30 秒重试激活一次 ——
    # 表现成「PS 反复启动」，同时所有 keybd_event 快捷键也会因为没有键盘焦点而全部打空。
    # 正确做法：正常启动，等主窗口出现，再用 SW_SHOWMINNOACTIVE(7) 最小化但不抢前台。
    L ('launch ' + $exe)
    Start-Process -FilePath $exe -WorkingDirectory $base
    Add-Type -Namespace YG2 -Name W -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr l);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
[DllImport("user32.dll")] public static extern int GetClassNameW(IntPtr h, System.Text.StringBuilder s, int n);
public delegate bool EnumWindowsProc(IntPtr h, IntPtr l);
'@ -ErrorAction SilentlyContinue
    # 不在 PowerShell 里玩 EnumWindows 委托了（$script: 作用域、IntPtr 空值、
    # 委托回传都踩过坑）。改成启动后直接问 8771 —— psagent 的 window.metrics
    # 已经验证好用，它内部同样枚举窗口，但结果可靠得多。
    $hwnd = [IntPtr]::Zero
    for ($i = 0; $i -lt 120; $i++) {
      Start-Sleep -Milliseconds 500
      $proc = Get-Process Photoshop -ErrorAction SilentlyContinue | Select-Object -First 1
      if (-not $proc) { continue }
      try {
        $body = '{"jsonrpc":"2.0","id":1,"method":"window.metrics","params":{}}'
        $m = Invoke-RestMethod -Uri 'http://127.0.0.1:8771/rpc' -Method Post `
             -Body $body -ContentType 'application/json' -TimeoutSec 15
        if ($m -and $m.result -and $m.result.hwnd) {
          $hwnd = [IntPtr][int64]$m.result.hwnd
          L ("主窗口 hwnd=$hwnd visible=" + $m.result.visible + " (第 " + ($i + 1) + " 轮)")
          if (-not $m.result.visible) {
            $body2 = '{"jsonrpc":"2.0","id":1,"method":"window.activate","params":{"explicit":true,"action":"restore"}}'
            Invoke-RestMethod -Uri 'http://127.0.0.1:8771/rpc' -Method Post `
              -Body $body2 -ContentType 'application/json' -TimeoutSec 25 | Out-Null
            L '已请求 window.activate 把它显出来'
          }
          break
        }
      } catch { }
    }
    if ($hwnd -eq [IntPtr]::Zero) {
      L '120 轮没等到主窗口（PS 可能还在初始化）'
    }
  }
}
L '==== done ===='

# PS 每次启动都会弹一个「无法完成请求，因为程序错误。」之类的恢复框。
# 框在的时候 ExtendScript 全部超时，报出来的却是「COM 通道 40 秒无响应」，
# 极易误判成 COM 坏了（2026-11-19 实际踩了两次，各浪费十几分钟）。
# 这里在启动后自动按回车把它关掉，并等 Generator 通道就绪。
if (-not $NoLaunch) {
  $rpc = 'http://127.0.0.1:8771/rpc'
  function Rpc-Call($method, $paramsJson, $timeoutSec) {
    $body = '{"jsonrpc":"2.0","id":1,"method":"' + $method + '","params":' + $paramsJson + '}'
    try {
      return Invoke-RestMethod -Uri $rpc -Method Post -Body $body `
             -ContentType 'application/json' -TimeoutSec $timeoutSec
    } catch { return $null }
  }

  # 1) 关启动恢复框
  for ($k = 0; $k -lt 4; $k++) {
    $d = Rpc-Call 'dialog.list' '{}' 20
    $cnt = 0
    if ($d -and $d.result) { $cnt = [int]$d.result.count }
    if ($cnt -le 0) { break }
    L ("发现 $cnt 个启动恢复框，按回车关掉（第 " + ($k + 1) + " 次）")
    Rpc-Call 'dialog.answer' '{"action":"key","vk":13,"wait":6}' 40 | Out-Null
    Start-Sleep -Milliseconds 900
  }
  $d2 = Rpc-Call 'dialog.list' '{}' 20
  $left2 = 0
  if ($d2 -and $d2.result) { $left2 = [int]$d2.result.count }
  if ($left2 -gt 0) { L "还有 $left2 个框没关掉" } else { L '框已清空' }

  # 2) 等 Generator 通道就绪（PS 刚启动时插件要十几秒才连上）
  for ($k = 0; $k -lt 60; $k++) {
    $p = Rpc-Call 'ping' '{}' 15
    $usable = $null
    if ($p -and $p.result -and $p.result.channels) { $usable = $p.result.channels.usable }
    if ($usable) { L "通道就绪 usable=$usable"; break }
    Start-Sleep -Milliseconds 1500
  }
  # 3) 自检一次 jsx
  $j = Rpc-Call 'jsx.eval' '{"source":"String(app.version)"}' 45
  if ($j -and $j.result -and $j.result.out) {
    $ver = [string]$j.result.out
    $msec = [string]$j.result.ms
    L ('jsx 自检 ok -> ' + $ver + '  (' + $msec + ' ms)')
  } else {
    L 'jsx 自检失败：看看是不是还有框没关，或者 Generator 插件没加载'
  }
  L '==== env done ===='

  # 4) 把 COM 的 ProgID 掐掉，别让 DCOM 反复拉起 PS 抢前台（2026-11-19 加）
  #    Photoshop 每次启动都会把自己重新注册一遍：Photoshop.Application 这个 ProgID
  #    的 CLSID 会写回 {1271048C-E6B0-4EB2-96C5-F5EEC769A313}。
  #    但 DCOM 是 SYSTEM 身份去激活它（读 HKLM 的 LocalServer32），PS 注册不上就
  #    报 10010，然后每 30 秒到 2 分钟重试一次，每次都拉一个新 PS 到前台。
  #    所以启动完成后必须再掐一次，否则上一个回合改的会被覆盖。
  $prog = 'HKCU:\Software\Classes\Photoshop.Application\CLSID'
  $dead = '{00000000-0000-0000-0000-0000DEADBEEF}'
  try {
    $cur = (Get-ItemProperty -Path $prog -ErrorAction Stop).'(default)'
    if ($cur -ne $dead) {
      Set-ItemProperty -Path $prog -Name '(default)' -Value $dead -ErrorAction Stop
      L ('已把 ' + $prog + ' 掐到 ' + $dead + '（原值 ' + $cur + '）')
    } else {
      L 'ProgID 本来就是掐掉状态'
    }
  } catch {
    L ('掐 ProgID 失败：' + $_.Exception.Message)
  }
}
