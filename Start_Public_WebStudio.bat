@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY_EXE=C:\Users\ACER\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"
echo [PublicTunnel] Khoi chay Short Video 9:16 Studio + Link HTTPS cong khai mien phi...
"%PY_EXE%" "%~dp0launch_public_tunnel.py"
if errorlevel 1 (
    echo.
    echo [PublicTunnel] Loi khoi chay. Nhan phim bat ky de dong...
    pause >nul
)
