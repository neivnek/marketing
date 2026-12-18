@echo off
setlocal
cd /d "%~dp0"

set "PY312=C:\Users\ACER\AppData\Local\Programs\Python\Python312\python.exe"
if exist "%PY312%" (
    "%PY312%" "%~dp0launch_web.py" %*
) else (
    py -3.12 "%~dp0launch_web.py" %*
)

if errorlevel 1 (
    echo.
    echo [WebStudio] Khoi chay that bai. Nhan phim bat ky de dong...
    pause >nul
)
endlocal
