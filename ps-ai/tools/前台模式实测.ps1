# 前台模式 13 项实测：会拿走鼠标/前台 1-2 秒，只在人在场时跑
$ErrorActionPreference = 'Continue'
$py  = if ($env:YG_PYTHON) { $env:YG_PYTHON } else { (Get-Command python).Source }
$t   = Join-Path $PSScriptRoot 'fg_test.py'
Write-Host '==== 前台模式实测（会抢前台约 2 秒）====' -ForegroundColor Yellow
& $py -X utf8 $t
Write-Host ("exit=" + $LASTEXITCODE)