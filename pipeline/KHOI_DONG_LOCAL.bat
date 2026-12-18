@echo off
chcp 65001 >nul
cd /d "%~dp0"
"..\.tools\python310\python.exe" launch_local.py
pause
