@echo off
cd /d "%~dp0"
powershell -NoProfile -NoExit -ExecutionPolicy Bypass -File "%~dp0step2_test_restart_cleanup.ps1"
