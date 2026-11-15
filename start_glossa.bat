@echo off
setlocal
cd /d "%~dp0"
wscript.exe "%~dp0start_glossa_hidden.vbs"
endlocal
exit /b
