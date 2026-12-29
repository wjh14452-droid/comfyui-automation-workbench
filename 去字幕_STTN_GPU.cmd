@echo off
setlocal
cd /d "%~dp0"
set "SUBTITLE_DEVICE=cuda"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "tools\start-subtitle-service.ps1" -Desktop cuda
if errorlevel 1 pause
