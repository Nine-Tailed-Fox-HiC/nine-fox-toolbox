param([switch]$KeepAgent)
$ErrorActionPreference = 'Continue'
$log = 'A:\工作区\photoshop\logs\killall.log'
function L($m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Add-Content $log }
L '---- killall ----'

Get-Process Photoshop, PhotoshopPortable -ErrorAction SilentlyContinue | ForEach-Object {
  try { $_.Kill(); L "killed $($_.ProcessName) $($_.Id)" } catch { L "kill fail $($_.ProcessName): $($_.Exception.Message)" }
}

$bridge = 'A:\工作区\photoshop\dist\PS-九尾\ai\start_bridge.ps1'
if (Test-Path $bridge) { try { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $bridge -Stop | Out-Null; L 'bridge stopped' } catch { L "bridge stop fail" } }

if (-not $KeepAgent) {
  $conn = Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($conn) {
    $apid = $conn.OwningProcess
    L "agent pid=$apid -> detached kill"
    Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" `
      -ArgumentList '/c', "timeout /t 2 /nobreak >nul & taskkill /F /PID $apid" -WindowStyle Hidden
  } else { L 'agent not listening' }
}
L 'done'
'done'
