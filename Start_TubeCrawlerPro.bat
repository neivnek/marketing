@echo off
cd /d "d:\ADS\crawVideoYoutube"
if exist "d:\ADS\crawVideoYoutube\venv\Scripts\pythonw.exe" (
    start "" "d:\ADS\crawVideoYoutube\venv\Scripts\pythonw.exe" "d:\ADS\crawVideoYoutube\app.py"
) else if exist "d:\ADS\crawVideoYoutube\venv\Scripts\python.exe" (
    start "" "d:\ADS\crawVideoYoutube\venv\Scripts\python.exe" "d:\ADS\crawVideoYoutube\app.py"
) else (
    start "" python "d:\ADS\crawVideoYoutube\launch_gui.py"
)
