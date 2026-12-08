@echo off

cd /d "%~dp0"

if /i "%~1"=="-Stop" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launcher.ps1" -Stop
) else if "%~1"=="" (

  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launcher.ps1"

) else (

  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*

)

if errorlevel 1 pause
