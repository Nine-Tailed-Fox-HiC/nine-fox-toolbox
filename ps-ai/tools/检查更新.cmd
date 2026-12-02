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
echo   PS-AI : check update
echo ============================================================
echo.
if "%~1"=="" (
  "%PY%" -X utf8 "%CLI%" check
) else (
  "%PY%" -X utf8 "%CLI%" check "%~1"
)
echo.
echo ------------------------------------------------------------
echo   To apply an update, run:
echo     tools\psai-cli.py update core ^<url^> [sha256]
echo     tools\psai-cli.py update plugin ^<url^> [sha256]
echo     tools\psai-cli.py update models ^<url^> [sha256]
echo ------------------------------------------------------------
echo.
pause
exit /b 0
