@echo off
REM YG-OpenPanel 计划任务的动作脚本（占位）。
REM 结论：CEP 面板在本构建上做不到「不抢前台自动调起」—— 十二条路全封死，
REM 唯一干净解是用户在 PS 里手动点一次 窗口(W) → 扩展(旧版) → YG Agent。
REM 点完之后 PS 会把工作区存进 Workspace Prefs.psp，下次冷启动自动带面板。
REM 所以这个任务不再尝试点击，只做只读预检，把结论打到日志。
setlocal
set "CACHE=A:\工作区\photoshop\dist\PS-九尾\tools\cep-check.ps1"
set "LOG=A:\工作区\photoshop\dist\PS-九尾\logs\open-panel-task.log"
if not exist "%CACHE%" (
  echo [ERR] 找不到 %CACHE%
  exit /b 2
)
echo === %DATE% %TIME% === >> "%LOG%"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%CACHE%" >> "%LOG%" 2>&1
echo [INFO] 面板需人工点一次：PS 窗口(W) -> 扩展(旧版) -> YG Agent。点完重启 PS 会自动带回来。>> "%LOG%"
exit /b 0
