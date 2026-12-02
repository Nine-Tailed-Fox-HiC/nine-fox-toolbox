# ============================================================
# 让「豆包」操作 Photoshop 的唯一入口（COM 驱动，不靠点鼠标）
#
#   .\ps-run.ps1 -List                        # 看 PS 是否在跑 / 有哪些文档
#   .\ps-run.ps1 -Jsx ps\hello.jsx            # 跑一个 ExtendScript
#   .\ps-run.ps1 -Code "app.activeDocument.resizeImage(1000,1000)"   # 跑一行
#   .\ps-run.ps1 -Action "我的动作"           # 跑一个录制好的动作
#
# 原理: Photoshop 在 Windows 上注册了 COM 服务器 Photoshop.Application，
#       通过 DoJavaScript() 直接在主进程里执行 ExtendScript —— 比 UI 自动化稳 100 倍。
# ============================================================
[CmdletBinding(DefaultParameterSetName = 'Jsx')]
param(
    [Parameter(ParameterSetName = 'Jsx')][string]$Jsx,
    [Parameter(ParameterSetName = 'Code')][string]$Code,
    [Parameter(ParameterSetName = 'Action')][string]$Action,
    [Parameter(ParameterSetName = 'List')][switch]$List,
    [switch]$QuitAfter
)

$here = $PSScriptRoot

$CLSID = '{2682BB05-0A88-430F-8614-EE4E60E6D916}'
$PS_EXE = 'S:\Photoshop\包体\Adobe Photoshop 2027\Photoshop.exe'

# PortableApps 启动器退出时会把它自己写的 COM 注册整段删掉，
# 所以这里每次都自愈一次：HKCU\Software\Classes\CLSID\{…}\LocalServer32 指回 PS。
function Repair-Reg {
    try {
        $cu = [Microsoft.Win32.Registry]::CurrentUser
        $k = $cu.CreateSubKey("Software\Classes\CLSID\$CLSID")
        $k.SetValue('', 'Adobe Photoshop Application')
        $k.CreateSubKey('LocalServer32').SetValue('', ('"' + $PS_EXE + '" /Automation'))
        $k.CreateSubKey('ProgID').SetValue('', 'Photoshop.Application')
        $p = $cu.CreateSubKey('Software\Classes\Photoshop.Application')
        $p.SetValue('', 'Photoshop.Application')
        $p.CreateSubKey('CLSID').SetValue('', $CLSID)
        # 关键：残留的 CurVer 会让 ProgID 解析成 {00000000-…}，必须清掉
        try { $p.DeleteSubKeyTree('CurVer', $false) } catch { }
        return $true
    } catch { return $false }
}

function Get-PS {
    # ① 先按 CLSID 直连（绕开 ProgID 解析，最稳）
    try {
        $t = [Type]::GetTypeFromCLSID([Guid]$CLSID)
        return [Activator]::CreateInstance($t)
    } catch { $e1 = $_.Exception.Message }

    # ② 自愈注册后再试
    if (Repair-Reg) {
        try {
            $t = [Type]::GetTypeFromCLSID([Guid]$CLSID)
            return [Activator]::CreateInstance($t)
        } catch { $e2 = $_.Exception.Message }
    }

    # ③ 最后用 ProgID
    try { return New-Object -ComObject Photoshop.Application }
    catch {
        Write-Error "连不上 Photoshop（COM 未注册 / PS 没跑 / 权限不足）。CLSID: $e1 / 自愈后: $e2 / ProgID: $($_.Exception.Message)"
        exit 3
    }
}

if ($List) {
    $app = Get-PS
    Write-Host "Photoshop : $($app.Name) $($app.Version)"
    Write-Host "已打开文档: $($app.Documents.Count)"
    for ($i = 0; $i -lt $app.Documents.Count; $i++) {
        $d = $app.Documents.Item($i)
        Write-Host ("  [{0}] {1}  {2}x{3}  {4}" -f $i, $d.Name, $d.Width, $d.Height, $d.Mode)
    }
    exit 0
}

$app = Get-PS

if ($Action) {
    # 动作在「动作面板」里必须已存在
    $app.DoAction($Action)
    Write-Host "已执行动作: $Action"
    exit 0
}

if ($Code) { $src = $Code }
elseif ($Jsx) {
    $p = if ([System.IO.Path]::IsPathRooted($Jsx)) { $Jsx } else { Join-Path $here $Jsx }
    if (-not (Test-Path $p)) { Write-Error "找不到脚本: $p"; exit 2 }
    $src = Get-Content $p -Raw -Encoding UTF8
}
else { Write-Error '需要 -Jsx / -Code / -Action / -List 之一'; exit 2 }

# ExtendScript 里不允许 BOM 之外的怪字符，清一下
$src = $src -replace "^\uFEFF", ''

try {
    $ret = $app.DoJavaScript($src)
    Write-Host "----- ExtendScript 返回 -----"
    if ($null -ne $ret -and "$ret" -ne '') { Write-Host $ret } else { Write-Host '(无返回值)' }
    $code = 0
} catch {
    Write-Error "脚本执行失败: $($_.Exception.Message)"
    $code = 1
}

if ($QuitAfter) { try { $app.Quit() } catch {} }
exit $code
