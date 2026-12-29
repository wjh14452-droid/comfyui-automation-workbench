@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "R52_EDIT_PY=%~dp0runtime\workbench\python.exe"
if not exist "%R52_EDIT_PY%" set "R52_EDIT_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%R52_EDIT_PY%" (
  echo R52 Python runtime not found. 1>&2
  exit /b 1
)
"%R52_EDIT_PY%" -I -B -X utf8 "%~dp0tools\r52_edit.py" %*
exit /b %errorlevel%
