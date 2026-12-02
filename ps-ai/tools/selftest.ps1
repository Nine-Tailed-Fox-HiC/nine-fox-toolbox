$ErrorActionPreference = 'SilentlyContinue'
function RPC($m, $p) {
    $b = [Text.Encoding]::UTF8.GetBytes((@{ method = $m; params = $p } | ConvertTo-Json -Compress -Depth 8))
    try { Invoke-RestMethod 'http://127.0.0.1:8771/rpc' -Method Post -Body $b -ContentType 'application/json; charset=utf-8' -TimeoutSec 60 }
    catch { @{ error = $_.Exception.Message } }
}

Write-Host '===== Adobe Photoshop 2027 九尾版 自检 =====' -ForegroundColor Cyan
$ok = 0; $fail = 0

try {
    $p = Invoke-RestMethod 'http://127.0.0.1:8771/ping' -TimeoutSec 8
    Write-Host ("[OK]   控制面 :8771  可用通道=" + $p.channels.usable) -ForegroundColor Green; $ok++
} catch {
    Write-Host '[FAIL] 控制面 :8771 不通 -> 先跑 启动.cmd' -ForegroundColor Red; $fail++
}

try {
    $h = Invoke-RestMethod 'http://127.0.0.1:8770/health' -TimeoutSec 8
    Write-Host ("[OK]   AI 桥 :8770  onnx=" + $h.onnxruntime) -ForegroundColor Green; $ok++
} catch {
    Write-Host '[FAIL] AI 桥 :8770 不通' -ForegroundColor Red; $fail++
}

$v = RPC 'jsx.eval' @{ source = 'app.version' }
if ($v.result.ok) {
    $line = ($v.result.out -replace "`r?`n", ' ').Trim()
    Write-Host ("[OK]   ExtendScript  " + $line + "  (" + $v.result.ms + " ms)") -ForegroundColor Green; $ok++
} else {
    Write-Host ("[FAIL] ExtendScript  " + $v.result.error) -ForegroundColor Red; $fail++
}

$d = RPC 'doc.list' @{}
if ($d.result.ok) {
    Write-Host ("[OK]   文档列表  打开 " + $d.result.docs.Count + " 个  (" + $d.result.ms + " ms)") -ForegroundColor Green; $ok++
} else {
    Write-Host '[FAIL] 文档列表' -ForegroundColor Red; $fail++
}

$ai = RPC 'ai.call' @{ op = 'remove_bg'; path = '' }
Write-Host ("[..]   AI 去背接口就绪检查：" + $(if ($ai.result.ok) { 'ok' } else { '需要 path 参数（正常）' }))

Write-Host ''
if ($fail -eq 0) {
    Write-Host '全部通过，豆包可以直接调用。' -ForegroundColor Green
} else {
    Write-Host ("有 $fail 项未通过，先跑 启动.cmd 等 30 秒再试。") -ForegroundColor Yellow
}
Write-Host '===== 自检结束 =====' -ForegroundColor Cyan
