@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Adobe Photoshop 2027 jiuwei edition V91.2 - installer entry
rem 2026-11-24: auto-elevate via UAC when not admin.
rem NOTE: this file must stay pure ASCII + CRLF. No UTF-8 BOM (cmd treats BOM as a command).

fltmc >nul 2>&1
if not errorlevel 1 goto :run

echo.
echo   Administrator rights required (to register the auto-start scheduled task).
echo   A UAC prompt will appear - click Yes.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
if errorlevel 1 (
    echo.
    echo   [!] Elevation cancelled. Three options:
    echo       1) Right-click this file - Run as administrator
    echo       2) Install without the task: powershell -File "%~dp0install.ps1" -NoTask
    echo       3) Just run start.cmd to try it, skip the task
    echo.
    pause
)
exit /b

:run
echo   [admin] installing...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
