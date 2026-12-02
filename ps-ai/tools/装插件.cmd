@echo off
setlocal EnableDelayedExpansion
chcp 936 >nul 2>&1
title Adobe Photoshop 2027 ??? 

set "HERE=%~dp0"
for %%I in ("%HERE%..") do set "ROOT=%%~fI"

rem ---- true = already admin ----
fltmc >nul 2>&1
if not errorlevel 1 goto :admin
echo.
echo [!] Need administrator rights to write the package and registry.
echo     Clicking "Yes" on the next prompt will continue.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs" >nul 2>&1
if errorlevel 1 (
  echo.
  echo [X] Not elevated. Right-click this file and choose "Run as administrator".
  echo.
  pause
)
exit /b
:admin

rem ---- find python ----
set "PY="
if exist "%ROOT%\venv\Scripts\python.exe" set "PY=%ROOT%\venv\Scripts\python.exe"
if not defined PY if exist "%ROOT%\runtime\python.exe" set "PY=%ROOT%\runtime\python.exe"
if not defined PY (
  for %%P in (python.exe) do if not defined PY set "PY=%%~$PATH:P"
)
if not defined PY (
  for %%V in (313 312 311 310) do (
    if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
  )
)
if not defined PY (
  echo [X] Python not found. Install Python 3.10+ and run this again.
  echo     Or edit config.json and set "python" to your python.exe.
  echo.
  pause
  exit /b 1
)

set "CLI=%ROOT%\tools\psai-cli.py"
if not exist "%CLI%" (
  echo [X] Missing %CLI%
  echo     The package looks incomplete. Unzip it again.
  echo.
  pause
  exit /b 1
)

echo ============================================================
echo   PS-AI : install AI plugin
echo ============================================================
echo.
set "SRC=%~1"
if not defined SRC goto :pick

echo   source : %SRC%
if not exist "%SRC%" (
  echo   [X] file not found
  echo.
  pause
  exit /b 1
)
echo.
"%PY%" -X utf8 "%CLI%" install "%SRC%"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" goto :fail
echo   [OK] done. Verify with:  psai-cli.py doctor
echo.
pause
exit /b 0

:pick
echo   No file given. I will open a picker.
echo.
for /f "usebackq delims=" %%F in (`powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.OpenFileDialog; $d.Title='Pick PS-AI plugin zip'; $d.Filter='zip (*.zip)|*.zip|all (*.*)|*.*'; if($d.ShowDialog() -eq 'OK'){$d.FileName}"`) do set "SRC=%%F"
if not defined SRC (
  echo   cancelled.
  echo.
  pause
  exit /b 0
)
echo   picked : %SRC%
echo.
"%PY%" -X utf8 "%CLI%" install "%SRC%"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" goto :fail
echo   [OK] done. Verify with:  psai-cli.py doctor
echo.
pause
exit /b 0

:fail
echo   [X] failed with code %RC%
echo       Check logs\ai-bridge.err.log if AI bridge did not start.
echo.
pause
exit /b 1
