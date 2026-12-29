@echo off
setlocal
cd /d "%~dp0"
set "SUBTITLE_DEVICE=cpu"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "tools\start-subtitle-service.ps1" -Desktop cpu
if errorlevel 1 pause
