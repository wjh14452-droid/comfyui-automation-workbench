@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" -I -B -X utf8 "%~dp0tools\model_weights.py" --interactive
) else (
  py -3.12 -I -B -X utf8 "%~dp0tools\model_weights.py" --interactive
)
set "exitCode=%ERRORLEVEL%"
pause
exit /b %exitCode%
