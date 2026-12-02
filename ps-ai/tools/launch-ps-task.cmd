@echo off
REM YG-Photoshop 计划任务的动作脚本。
REM 原来指向已废弃的 launch-ps.ps1（便携启动器状态机坏了），现在直启 ps-env-apply.cmd。
REM 直启 + 注册表 seed + TEMP 指到 S:\PS-Scratch，最小化启动，不抢前台。
setlocal
set "PS_ENV=A:\工作区\photoshop\tools\ps-env-apply.cmd"
if not exist "%PS_ENV%" (
  echo [ERR] 找不到 %PS_ENV%
  exit /b 2
)
call "%PS_ENV%"
exit /b %ERRORLEVEL%
