$root = Split-Path $PSScriptRoot -Parent
function Say($m){ Write-Host $m }
Say '== Adobe Photoshop 2027 九尾版 停止 =='
Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
  try { Stop-Process -Id $_.OwningProcess -Force -ErrorAction Stop; Say "· 控制面已停 pid=$($_.OwningProcess)" } catch { Say "· 控制面停止失败：$($_.Exception.Message)" }
}
& "$root\ai\start_bridge.ps1" -Stop
$ps = Get-Process Photoshop -ErrorAction SilentlyContinue
if($ps){
  Say '· 请求 Photoshop 退出'
  try {
    Invoke-RestMethod 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' `
      -Body ([Text.Encoding]::UTF8.GetBytes('{"jsonrpc":"2.0","id":1,"method":"app.quit","params":{}}')) -TimeoutSec 30 | Out-Null
  } catch { }
  Start-Sleep -Seconds 4
  $ps2 = Get-Process Photoshop -ErrorAction SilentlyContinue
  if($ps2){ Say '· 直接结束后台 PS（若仍残留请用 强杀.cmd）' }
}
Say '· 完成'