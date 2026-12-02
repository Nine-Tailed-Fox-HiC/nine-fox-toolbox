# 安装.ps1 —— 在一台新机器上装好 Adobe Photoshop 2027 九尾版
#
# 做四件事：
#   1) 探测 Photoshop.exe 与 Python 的位置，写进 config.json
#   2) 建 logs / 数据 两个目录
#   3) 注册计划任务 YG-PSAgent（最高权限、免 UAC、后台常驻）
#   4) 体检：脚本、模型文件、端口
#
# 探测结果写在 <包根>\config.json，随时可以手改。
# 也可以用环境变量覆盖：YG_PS_EXE / YG_PYTHON / YG_HOME / YG_DATA

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'ps-jiuwei-discover.ps1')

function Say($m) { Write-Host $m }
function Bad($m) { Write-Host ('  [!!] ' + $m) -ForegroundColor Yellow }
function Ok($m)  { Write-Host ('  [ok] ' + $m) -ForegroundColor Green }

Say ''
Say '==== Adobe Photoshop 2027 九尾版 安装 ===='
Say ('包根: ' + $script:YgRoot)
Say ''

# ---------- 1) 探测 ----------
Say '[1/4] 探测环境'

$cfg = Get-YgConfig
if (-not $cfg) { $cfg = [pscustomobject]@{} }

$ps1 = Find-Photoshop
if ($ps1) { Ok ('Photoshop: ' + $ps1) } else { Bad '找不到 Photoshop.exe —— 装好 PS 再跑本脚本，或手改 config.json 的 ps_exe' }

$py = Find-Python
if ($py) { Ok ('Python: ' + $py) } else { Bad '找不到 python.exe —— 装 Python 3.8+ 再跑，或手改 config.json 的 python' }

# 端口：只有 8771 控制面（纯净版没有 AI 桥 8770）
$pAgent = 8771
if (Get-NetTCPConnection -LocalPort 8771 -State Listen -ErrorAction SilentlyContinue) {
    Say '  (8771 已被占用，可能是上次装的还在跑，安装不受影响)'
}
Ok ('端口: 控制面 ' + $pAgent + '（纯净版不含 AI 桥）')

# 写回 config.json —— 2026-11-26 修：以前这里只写 7 个字段，会把已有的
# display_name / product_name / edition / version_tag 全冲掉。
# 改成「先全量合并旧值，再覆盖本次探测到的三项」。纯净版没有 port_ai / python_ai。
$new = [ordered]@{}
if ($cfg) {
    foreach ($pr in $cfg.PSObject.Properties) { $new[$pr.Name] = $pr.Value }
}
$new['ps_exe']      = $ps1
$new['python']      = $py
$new['port_agent']  = $pAgent
$new['installed_at'] = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
if ($new.Contains('port_ai'))   { $new.Remove('port_ai') }
if ($new.Contains('python_ai')) { $new.Remove('python_ai') }
if (-not $new['data_dir']) { $new['data_dir'] = (Join-Path $script:YgRoot '数据') }
if (-not $new['product_name']) { $new['product_name'] = 'Adobe Photoshop 2027 九尾版' }
if (-not $new['version_tag']) { $new['version_tag'] = 'V91.2' }
if (-not $new['display_name']) { $new['display_name'] = ('Adobe Photoshop 2027 九尾版 ' + $new['version_tag'] + ' 纯净版').Replace('  ', ' ') }
if (-not $new['version']) { $new['version'] = '91.2' }
$new['edition'] = 'pure'
if (-not $new['update_url']) { $new['update_url'] = 'http://123.207.179.61/ps-ai/update.json' }
Save-YgConfig ([pscustomobject]$new)
Ok ('config.json 已写: ' + $script:YgConfigPath)

# 数据目录与日志目录必须存在，且要能被写
foreach ($d in @('logs', '数据')) {
    $full = Join-Path $script:YgRoot $d
    if (-not (Test-Path $full)) { New-Item -ItemType Directory -Force -Path $full | Out-Null }
    $probe = Join-Path $full '.write-test'
    try {
        [IO.File]::WriteAllText($probe, 'ok')
        Remove-Item $probe -Force -ErrorAction SilentlyContinue
        Ok ('目录可写: ' + $d)
    } catch { Bad ('目录不可写: ' + $d) }
}

# ---------- 2) 关键文件体检 ----------
Say ''
Say '[2/4] 检查包内文件'
$need = @(
    'agent\psagent.py',
    'mcp\ps_mcp_server.py',
    'mcp\pscli.py',
    'tools\ps_ui.py',
    'install.ps1',
    'requirements.txt'
)
foreach ($f in $need) {
    $full = Join-Path $script:YgRoot $f
    if (Test-Path $full) {
        $sz = [math]::Round((Get-Item $full).Length / 1MB, 2)
        Ok ("$f  ($sz MB)")
    } else { Bad "缺文件：$f" }
}

# Python 依赖：纯净版只要四个包。没装齐就提示怎么装。
Say ''
Say '  Python 依赖检查'
if ($py) {
    $probe = @'
import sys
mods = {"fastapi":"fastapi","uvicorn":"uvicorn",
        "multipart":"python-multipart","requests":"requests"}
missing = []
for m, pkg in mods.items():
    try:
        __import__(m)
    except Exception:
        missing.append(pkg)
print(",".join(missing))
'@
    $tmpPy = Join-Path $env:TEMP ('ygdep_' + [guid]::NewGuid().ToString('N') + '.py')
    [IO.File]::WriteAllText($tmpPy, $probe, (New-Object Text.UTF8Encoding($false)))
    $miss = (& $py -X utf8 $tmpPy 2>$null | Select-Object -Last 1)
    Remove-Item $tmpPy -Force -ErrorAction SilentlyContinue
    if ([string]::IsNullOrWhiteSpace($miss)) {
        Ok '依赖齐了（Photoshop 控制面可以用）'
    } else {
        Bad ('缺依赖：' + $miss)
        # 先看本机还有没有别的「装齐了」的 Python，有就直接告诉用户换过去，
        # 免得他对着「缺依赖」发呆不知道该装到哪个解释器上。
        $alts = @()
        foreach ($n in @('python.exe', 'python3.exe')) {
            $c = Get-Command $n -ErrorAction SilentlyContinue
            if ($c -and $c.Source -and $c.Source -ne $py) { $alts += $c.Source }
        }
        try {
            $pyc = Get-Command 'py.exe' -ErrorAction SilentlyContinue
            if ($pyc) {
                foreach ($line in @(& $pyc.Source -0p 2>$null)) {
                    if ($line -match '([A-Za-z]:\\.*?python\.exe)') {
                        $q = $Matches[1].Trim()
                        if ((Test-Path $q) -and $q -ne $py -and ($alts -notcontains $q)) { $alts += $q }
                    }
                }
            }
        } catch { }
        $good = @()
        foreach ($a in $alts) { if (Test-PyDeps $a) { $good += $a } }
        if ($good.Count -gt 0) {
            Say '    本机这些 Python 已经装齐了，可以直接换过去：'
            foreach ($g in $good) { Say ('      ' + $g) }
            Say '    换法：把 config.json 里的 python 改成上面第一个路径，再重跑 install.cmd'
            Say '    或者把缺的装到当前这个上：'
        } else {
            Say '    本机没找到别的装齐的 Python，把缺的装到当前这个上：'
        }
        Say ('      "' + $py + '" -m pip install -r "' + (Join-Path $script:YgRoot 'requirements.txt') + '"')
        Say '    （纯净版只要这四个包，约 30 MB。要用 AI 去背/放大/补图，装 Ps-AI优化 那个包）'
    }
} else { Bad '没有 python，跳过依赖检查' }

# ---------- 3) 计划任务 ----------
Say ''
Say '[3/4] 注册计划任务'
$agentCmd = Join-Path $script:YgRoot 'tools\restart-agent.cmd'
if (-not (Test-Path $agentCmd)) {
    Bad ('缺 ' + $agentCmd + '，跳过计划任务')
} else {
    try {
        # 先看有没有已存在的任务、它指向哪。指向别处就明说，别默默改掉 ——
        # 2026-11-25 踩过一次：验证时在运行中的机器上跑了一遍，任务被从工作区
        # 改到 K 盘的临时解压目录，全程没有提示。验证目录一删，自动重启就断了。
        $oldTask = Get-ScheduledTask -TaskName 'YG-PSAgent' -ErrorAction SilentlyContinue
        if ($oldTask) {
            $oldPath = ("$($oldTask.Actions[0].Arguments)" -replace '^/c\s+"?', '') -replace '"?$', ''
            if ($oldPath -and $oldPath -ne $agentCmd) {
                Say ('    原来指向：' + $oldPath)
                Say ('    现在改成：' + $agentCmd)
                Say '    同一台机器只该有一个 YG-PSAgent。旧位置如果还要用，先别在这儿装。'
            } elseif ($oldPath) {
                Say '    已有任务指向同一个位置，只是覆盖一下设置'
            }
        }
        $act1 = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c "' + $agentCmd + '"')
        $set1 = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        $pr1  = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
                    -LogonType Interactive -RunLevel Highest
        Register-ScheduledTask -TaskName 'YG-PSAgent' -Action $act1 -Settings $set1 `
                    -Principal $pr1 -Force -ErrorAction Stop | Out-Null
        Ok '计划任务 YG-PSAgent 已注册（最高权限、免 UAC）'
    } catch {
        Bad ('注册计划任务失败：' + $_.Exception.Message)
        Say '    原因通常是「不是管理员」。三个办法任选一个：'
        Say '      ① 右键 install.cmd → 以管理员身份运行'
        Say '      ② 在管理员 PowerShell 里跑：powershell -File "' + $PSCommandPath + '"'
        Say '      ③ 不注册也行：手工双击 tools\restart-agent.cmd（每次开机点一下）'
    }
}

# ---------- 4) 收尾 ----------
Say ''
Say '[4/4] 完成'
Say ''
Say '下一步：'
Say '  1) 双击 启动.cmd（或 start.cmd）'
Say '  2) 等 PS 起来、控制面 8771 就绪'
Say '  3) 双击 验收.cmd 看是不是全绿'
Say ''
Say '要给豆包/别的 Agent 用，看 mcp\接入说明.md，把 MCP 配置贴进它的配置里。'
Say ''

# ---------- 5) 记安装位置（供后续装优化包时自动发现） ----------
try {
    $key = 'HKCU:\Software\AdobePythonShop2027'
    if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
    Set-ItemProperty -Path $key -Name 'InstallDir' -Value $PSScriptRoot -Force
    Set-ItemProperty -Path $key -Name 'Version' -Value 'V91.2-pure' -Force
    Ok ('已记安装位置：HKCU\Software\AdobePythonShop2027\InstallDir = ' + $PSScriptRoot)
} catch {
    Say ('    [!!] 记安装位置失败（不影响使用）：' + $_.Exception.Message)
}

