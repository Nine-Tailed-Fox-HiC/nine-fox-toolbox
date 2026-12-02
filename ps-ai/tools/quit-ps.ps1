$ErrorActionPreference='Continue'
$jsx = "while(app.documents.length>0){ app.documents[0].close(SaveOptions.DONOTSAVECHANGES); } app.quit();"
$obj = @{ jsonrpc='2.0'; id=1; method='jsx.eval'; params=@{ source=$jsx } }
$json = $obj | ConvertTo-Json -Compress -Depth 6
$b=[Text.Encoding]::UTF8.GetBytes($json)
try { Invoke-WebRequest -Uri 'http://127.0.0.1:8771/' -Method Post -ContentType 'application/json; charset=utf-8' -Body $b -TimeoutSec 25 -UseBasicParsing | Out-Null } catch { }
for($i=0;$i -lt 10;$i++){
  Start-Sleep -Seconds 3
  if (-not (Get-Process Photoshop -ErrorAction SilentlyContinue)) { Write-Host "Photoshop 已退出（$((($i+1)*3)) 秒）"; break }
}
if (Get-Process Photoshop -ErrorAction SilentlyContinue) {
  Write-Host 'jsx 没能退出，尝试计划任务外的强杀'
  try { Stop-Process -Name Photoshop -Force -ErrorAction Stop; Write-Host '已强制结束' } catch { Write-Host "强杀失败: $($_.Exception.Message)" }
}