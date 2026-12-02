#requires -Version 5.1
<#
  install-agent.ps1 —— 把 YG Agent 装进 Photoshop（CE面板 + 启动脚本 + 注册表）
  用法：
      .\install-agent.ps1 -Check        只体检，不改任何东西
      .\install-agent.ps1               安装（用户级，无需管理员）
      .\install-agent.ps1 -System       装到全局（需管理员）
      .\install-agent.ps1 -Uninstall    卸载（有备份则还原）
      .\install-agent.ps1 -List         看当前装了哪些扩展
  设计：全部集中在自己目录下，删除即净；任何覆盖前先备份 .bak_<时间戳>
#>
param(
  [switch]$Check,
  [switch]$System,
  [switch]$Uninstall,
  [switch]$List
)

$ErrorActionPreference = 'Stop'
$Root   = 'A:\工作区\photoshop'
$Src    = Join-Path $Root 'agent\cep'
$Backup = Join-Path $Root 'agent\_backup'

function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }
function EnsureDir($p) { if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null } }

function Get-ExtDirs {
  $list = @(
    @{ Path = Join-Path $env:APPDATA 'Adobe\CEP\extensions';              Scope = '用户' },
    @{ Path = 'C:\Program Files (x86)\Common Files\Adobe\CEP\extensions'; Scope = '全局' },
    @{ Path = 'C:\Program Files\Common Files\Adobe\CEP\extensions';       Scope = '全局' }
  )
  $list
}

# ---------- 体检 ----------
function Invoke-Check {
  Say "=== YG Agent 体检 ===" Cyan
  Say ("源目录: {0}  ({1})" -f $Src, (Test-Path $Src))

  $ps = Get-ChildItem 'A:\Adobe','C:\Program Files\Adobe','C:\Program Files (x86)\Adobe' -Filter 'Photoshop.exe' -Recurse -ErrorAction SilentlyContinue
  if ($ps) { $ps | ForEach-Object { Say ("PS: {0}  (v{1})" -f $_.FullName, $_.VersionInfo.ProductVersion) 'Green' } }
  else { Say 'PS: 未安装（先装 PS 再装面板）' 'Yellow' }

  foreach ($d in Get-ExtDirs) {
    $exists = Test-Path $d.Path
    Say ("CEP 目录[{0}]: {1}  exists={2}" -f $d.Scope, $d.Path, $exists)
  }

  $k = 'HKCU:\Software\Adobe\CSXS.9'
  $has = Test-Path $k
  Say ("PlayerDebugMode 键: HKCU:\Software\Adobe\CSXS.9  exists={0}" -f $has)

  Say ''
  Say '端口占用:' Cyan
  foreach ($p in 8770, 8771) {
    $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    Say ("  {0}: {1}" -f $p, $(if ($c) { "LISTENING pid=$($c.OwningProcess)" } else { '空闲' }))
  }
}

# ---------- 列已装扩展 ----------
function Invoke-List {
  foreach ($d in Get-ExtDirs) {
    if (-not (Test-Path $d.Path)) { continue }
    Say ("--- {0} ---" -f $d.Path) Cyan
    Get-ChildItem $d.Path -Directory | ForEach-Object {
      $mf = Join-Path $_.FullName 'CSXS\manifest.xml'
      $id = if (Test-Path $mf) { ([xml](Get-Content $mf -Raw)).ExtensionManifest.ExtensionBundleId } else { '(无 manifest)' }
      Say ("  {0}  →  {1}" -f $_.Name, $id)
    }
  }
}

# ---------- 安装 ----------
function Invoke-Install {
  if (-not (Test-Path $Src)) { throw "找不到面板源目录: $Src" }

  $target = if ($System) { 'C:\Program Files (x86)\Common Files\Adobe\CEP\extensions' }
            else { Join-Path $env:APPDATA 'Adobe\CEP\extensions' }
  EnsureDir $target

  $dest = Join-Path $target 'yg.agent'
  if (Test-Path $dest) {
    EnsureDir $Backup
    $bak = Join-Path $Backup ("yg.agent.{0}.bak" -f (Get-Date -Format 'yyyyMMdd_HHmmss'))
    Say "已存在，先备份 → $bak" Yellow
    Copy-Item $dest $bak -Recurse -Force
    Remove-Item $dest -Recurse -Force
  }

  Copy-Item $Src $dest -Recurse -Force
  Say "面板已装: $dest" Green

  # 打开调试模式（CE 面板在正式版 PS 里默认不加载未签名扩展）
  foreach ($v in 9, 10, 11, 12) {
    $key = "HKCU:\Software\Adobe\CSXS.$v"
    EnsureDir $key
    New-ItemProperty -Path $key -Name 'PlayerDebugMode' -Value '1' -PropertyType String -Force | Out-Null
  }
  Say 'PlayerDebugMode=1 已写入 CSXS.9~12' Green

  # 启动脚本：PS 一开就自举一份 jsx（可选）
  $scriptsDir = Join-Path $Root 'ps'
  if (Test-Path $scriptsDir) { Say "启动脚本目录: $scriptsDir（PS 装了以后把 .jsx 放进去或改 Startup Scripts）" }

  Say ''
  Say '下一步：' Cyan
  Say '  1) 起 AI 桥： A:\工作区\photoshop\ai\start_bridge.ps1'
  Say '  2) 起代理：   python A:\工作区\photoshop\agent\psagent.py'
  Say '  3) 开 PS → 窗口 → 扩展功能 → YG Agent'
}

# ---------- 卸载 ----------
function Invoke-Uninstall {
  $removed = 0
  foreach ($d in Get-ExtDirs) {
    $dest = Join-Path $d.Path 'yg.agent'
    if (Test-Path $dest) {
      Remove-Item $dest -Recurse -Force
      Say "已移除: $dest" Green
      $removed++
    }
  }
  if (Test-Path $Backup) {
    $latest = Get-ChildItem $Backup -Directory | Sort-Object Name -Descending | Select-Object -First 1
    if ($latest) {
      $target = Join-Path $env:APPDATA 'Adobe\CEP\extensions'
      EnsureDir $target
      Copy-Item $latest.FullName (Join-Path $target 'yg.agent') -Recurse -Force
      Say "已从备份还原: $($latest.Name)" Green
    }
  }
  if ($removed -eq 0) { Say '没有找到 yg.agent 扩展' Yellow }
}

switch ($true) {
  $Check     { Invoke-Check; break }
  $List      { Invoke-List; break }
  $Uninstall { Invoke-Uninstall; break }
  default    { Invoke-Install }
}
