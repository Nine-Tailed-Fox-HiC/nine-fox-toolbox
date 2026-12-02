# 让 PS 安静待在后台：最小化、不激活、不抢焦点
# 用法: powershell -File tools\quiet-ps.ps1 [-Minimize] [-Hide] [-Status]
param(
  [switch]$Minimize = $true,
  [switch]$Hide,
  [switch]$Status
)
$ErrorActionPreference = 'Continue'
Add-Type -TypeDefinition @'
using System;using System.Runtime.InteropServices;
public class QZ {
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr c);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  // SW_SHOWMINNOACTIVE = 7（最小化且不激活）, SW_HIDE = 0, SW_SHOWNOACTIVATE = 4, SW_RESTORE = 9
  public static void MinNoActivate(IntPtr h) { ShowWindow(h, 7); }
  public static void HideWin(IntPtr h) { ShowWindow(h, 0); }
}
'@
[QZ]::SetProcessDpiAwarenessContext([IntPtr](-4)) | Out-Null

$ps = Get-Process Photoshop -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $ps) { 'PS_NOT_RUNNING'; exit 2 }
$h = $ps.MainWindowHandle

if ($Status) {
  "pid=$($ps.Id) hwnd=$h minimized=$([QZ]::IsIconic($h)) visible=$([QZ]::IsWindowVisible($h)) foreground=$([QZ]::GetForegroundWindow() -eq $h)"
  exit 0
}

if ($Hide) { [QZ]::HideWin($h); 'PS 已隐藏（仍在运行，任务栏可能不显示）' }
else { [QZ]::MinNoActivate($h); 'PS 已最小化（不激活，不抢前台）' }
Start-Sleep -Milliseconds 500
"minimized=$([QZ]::IsIconic($h)) foreground=$([QZ]::GetForegroundWindow() -eq $h)"
