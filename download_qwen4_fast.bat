@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -X utf8 -u -m tools.install_normal_qwen4 --fast
if errorlevel 1 (
  echo Installation incomplete. See the message above. Run again to retry.
) else (
  echo See the installation status above.
)
pause
