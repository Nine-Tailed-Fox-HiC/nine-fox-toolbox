# ps-jiuwei-discover.ps1 —— 路径探测（被 安装.ps1 / 启动.ps1 共用）
# 装的机器不同，PS 位置、Python 位置都不一样。这里统一探测，结果写进 config.json。
# 解析顺序：环境变量 > config.json > 自动探测

$script:YgRoot = $PSScriptRoot
$script:PyHasDeps = $false
$script:YgConfigPath = Join-Path $script:YgRoot 'config.json'

function Get-YgConfig {
    if (Test-Path $script:YgConfigPath) {
        try {
            return (Get-Content $script:YgConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json)
        } catch { }
    }
    return $null
}

function Save-YgConfig($cfg) {
    $json = $cfg | ConvertTo-Json -Depth 6
    [IO.File]::WriteAllText($script:YgConfigPath, $json, (New-Object Text.UTF8Encoding($false)))
}

function Find-Photoshop {
    # a) 环境变量
    if ($env:YG_PS_EXE -and (Test-Path $env:YG_PS_EXE)) { return (Resolve-Path $env:YG_PS_EXE).Path }
    # b) config.json
    $cfg = Get-YgConfig
    if ($cfg -and $cfg.ps_exe -and (Test-Path $cfg.ps_exe)) { return $cfg.ps_exe }
    # c) 注册表：HKLM/HKCU\SOFTWARE\Adobe\Photoshop\<version>\ApplicationPath
    foreach ($hive in @('HKLM:', 'HKCU:')) {
        $base = "$hive\SOFTWARE\Adobe\Photoshop"
        if (-not (Test-Path $base)) { continue }
        $vers = Get-ChildItem $base -ErrorAction SilentlyContinue |
                Sort-Object { try { [int]($_.PSChildName -split '\.')[0] } catch { 0 } } -Descending
        foreach ($v in $vers) {
            try {
                $ap = (Get-ItemProperty -Path $v.PSPath -Name 'ApplicationPath' -ErrorAction Stop).ApplicationPath
                if ($ap) {
                    $exe = Join-Path $ap 'Photoshop.exe'
                    if (Test-Path $exe) { return (Resolve-Path $exe).Path }
                }
            } catch { }
        }
    }
    # d) 常见安装目录（找最新的一个）
    $cands = @()
    foreach ($d in @('C:', 'D:', 'E:', 'S:', 'A:', 'F:', 'G:')) {
        foreach ($pf in @('Program Files', 'Program Files (x86)')) {
            $cands += Get-ChildItem (Join-Path "$d\" (Join-Path $pf 'Adobe')) -Filter 'Adobe Photoshop *' -Directory -ErrorAction SilentlyContinue |
                      ForEach-Object { Join-Path $_.FullName 'Photoshop.exe' }
        }
    }
    $hit = $cands | Where-Object { Test-Path $_ } | Sort-Object { (Get-Item $_).LastWriteTime } -Descending
    if ($hit) { return (Resolve-Path $hit[0]).Path }
    return $null
}

function Test-PyDeps($py) {
    # 能不能 import fastapi 与 uvicorn —— AI 桥要靠这两个
    if (-not $py) { return $false }
    try {
        $out = & $py -c "import fastapi, uvicorn; print('ok')" 2>$null
        return ($out -match 'ok')
    } catch { return $false }
}

function Find-Python {
    # a) 环境变量
    if ($env:YG_PYTHON -and (Test-Path $env:YG_PYTHON)) { return (Resolve-Path $env:YG_PYTHON).Path }
    # b) config.json
    $cfg = Get-YgConfig
    if ($cfg -and $cfg.python -and (Test-Path $cfg.python)) { return $cfg.python }
    # c) 包内自带
    foreach ($rel in @('python\python.exe', 'runtime\python.exe', '.venv\Scripts\python.exe')) {
        $p = Join-Path $script:YgRoot $rel
        if (Test-Path $p) { return (Resolve-Path $p).Path }
    }
    # d) 收集系统上所有能看到的 Python
    $cands = @()
    foreach ($n in @('python.exe', 'python3.exe', 'python3.13.exe', 'python3.12.exe',
                     'python3.11.exe', 'python3.10.exe')) {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c -and $c.Source -and ($cands -notcontains $c.Source)) { $cands += $c.Source }
    }
    try {
        $py = Get-Command 'py.exe' -ErrorAction SilentlyContinue
        if ($py) {
            $list = & $py.Source -0p 2>$null
            foreach ($line in @($list)) {
                if ($line -match '([A-Za-z]:\\.*?python\.exe)') {
                    $q = $Matches[1].Trim()
                    if ((Test-Path $q) -and ($cands -notcontains $q)) { $cands += $q }
                }
            }
        }
    } catch { }
    # e) 常见安装位置（用户级）
    foreach ($v in @('313', '312', '311', '310')) {
        $g = Join-Path $env:LOCALAPPDATA ('Programs\Python\Python' + $v + '\python.exe')
        if ((Test-Path $g) -and ($cands -notcontains $g)) { $cands += $g }
    }
    # f) 优先挑「真能 import fastapi」的
    foreach ($c in $cands) {
        if (Test-PyDeps $c) {
            $script:PyHasDeps = $true
            return $c
        }
    }
    # g) 一个都不齐，返回第一个能用的，交给 install.ps1 提示怎么装
    $script:PyHasDeps = $false
    if ($cands.Count -gt 0) { return $cands[0] }
    return $null
}

function Find-FreePort($start, $end) {
    for ($p = $start; $p -le $end; $p++) {
        $used = $false
        try {
            $null = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction Stop
            $used = $true
        } catch { $used = $false }
        if (-not $used) { return $p }
    }
    return $null
}
