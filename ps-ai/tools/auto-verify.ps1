param([int]$TimeoutSec = 10800, [int]$PollSec = 3, [switch]$NoRestart)
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$logDir = Join-Path $root 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir 'auto-verify.log'
$done = Join-Path $logDir 'AUTO-VERIFY-DONE.txt'
$restore = Join-Path $logDir 'AUTO-RESTORE-OK.txt'
$report = Join-Path $logDir ('auto-verify-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.md')
function L($m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content $log -Encoding UTF8 }
function Agent($method, $params) {
  $o = @{ jsonrpc = '2.0'; id = 1; method = $method; params = $params }
  $b = [Text.Encoding]::UTF8.GetBytes(($o | ConvertTo-Json -Compress -Depth 8))
  try { (Invoke-WebRequest 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' -Body $b -TimeoutSec 20 -UseBasicParsing).Content }
  catch { $null }
}
function IsAlive() {
  $r = Agent 'panel.state' @{}
  if (-not $r) { return $false }
  try { return [bool](($r | ConvertFrom-Json).result.alive) } catch { return $false }
}
function Py() {
  foreach ($p in @((Join-Path $root 'ai\.venv\Scripts\python.exe'), 'S:\yg-apps\PS-YG\包体\venv\Scripts\python.exe')) {
    if (Test-Path $p) { return $p }
  }
  return 'python'
}
L "守护启动 pid=$PID 超时=${TimeoutSec}s NoRestart=$NoRestart"
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$wasAlive = $false
while ((Get-Date) -lt $deadline) {
  if (IsAlive -and -not $wasAlive) {
    L '面板已连接 → 2 秒后开始自动验收'
    Start-Sleep -Seconds 2
    $py = Py
    $v5 = & $py -X utf8 (Join-Path $PSScriptRoot 'verify_five.py') 2>&1 | Out-String
    $v5rc = $LASTEXITCODE
    L "verify_five exit=$v5rc"
    $vc = & $py -X utf8 (Join-Path $PSScriptRoot 'verify_channels.py') 2>&1 | Out-String
    $vcrc = $LASTEXITCODE
    L "verify_channels exit=$vcrc"
    $doc = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'doctor.ps1') 2>&1 | Out-String
    $drc = $LASTEXITCODE
    L "doctor exit=$drc"

    # ---------- 阶段 2：验证"重启 PS 后面板自动恢复" ----------
    $r2 = '未执行'
    if (-not $NoRestart) {
      L '阶段2：检查是否有未保存文档'
      $dl = Agent 'doc.list' @{}
      $hasDoc = $true
      try { $j = ($dl | ConvertFrom-Json); if (@($j.result.docs).Count -eq 0) { $hasDoc = $false } } catch { }
      if ($hasDoc) {
        $r2 = '跳过：当前有打开的文档，不敢重启 PS'
        L $r2
      } else {
        L '阶段2：优雅退出 PS'
        Agent 'app.quit' @{} | Out-Null
        $gone = $false
        for ($i = 0; $i -lt 40; $i++) {
          Start-Sleep -Seconds 2
          if (-not (Get-Process Photoshop -ErrorAction SilentlyContinue)) { $gone = $true; break }
        }
        L "PS 已退出=$gone"
        if ($gone) {
          L '阶段2：重新启动 PS（最小化、不激活）'
          $applyExe = Join-Path $PSScriptRoot 'ps-env-apply.cmd'
          & cmd.exe /c $applyExe | Out-Null
          $back = $false
          for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep -Seconds 2
            if (IsAlive) { $back = $true; break }
          }
          L "重启后面板自动恢复=$back"
          if ($back) {
            $r2 = '成功：重启 PS 后面板自己回来了（以后零人工）'
            "ok $(Get-Date -Format 'HH:mm:ss') 重启后 panel alive=true" | Set-Content $restore -Encoding UTF8
          } else {
            $r2 = '失败：重启后 120 秒内面板没回来（说明 PS 没记住这块面板）'
          }
        } else {
          $r2 = '失败：PS 没能在 80 秒内退出'
        }
      }
    }

    $md = @"
# Adobe Photoshop 2027 九尾版 自动验收报告

- 时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
- 面板：已连接（alive=true）

## 1. 五件事 verify_five.py（exit=$v5rc）

``````
$v5
``````

## 2. 三通道 verify_channels.py（exit=$vcrc）

``````
$vc
``````

## 3. 体检 doctor.ps1（exit=$drc）

``````
$doc
``````

## 4. 重启后自动恢复验证

$r2

## 结论

- 五件事：$(if ($v5rc -eq 0) { '全部通过' } else { "未全过（exit=$v5rc）" })
- 三通道：$(if ($vcrc -eq 0) { '全部通过' } else { "未全过（exit=$vcrc）" })
- 体检：$(if ($drc -eq 0) { '全绿' } else { "有未通过项（exit=$drc）" })
- 重启自动恢复：$r2
"@
    [IO.File]::WriteAllText($report, $md, [Text.UTF8Encoding]::new($false))
    "done $(Get-Date -Format 'HH:mm:ss') report=$report verify_five=$v5rc channels=$vcrc doctor=$drc restart=$r2" |
      Set-Content $done -Encoding UTF8
    L "报告已写：$report"
    break
  }
  $wasAlive = IsAlive
  Start-Sleep -Seconds $PollSec
}
L '守护退出'