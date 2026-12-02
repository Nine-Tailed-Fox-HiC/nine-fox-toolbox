@echo off
chcp 65001 >nul
title 豆包自检 - PS-九尾
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "A:\工作区\photoshop\dist\PS-九尾\tools\selftest.ps1"
echo.
pause
