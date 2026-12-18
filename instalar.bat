@echo off
title Instalar DriveFlow
cd /d "%~dp0"

where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo No se encontro Python en tu computadora.
    echo Descargalo desde https://www.python.org/downloads/ y marca "Add Python to PATH".
    pause
    exit /b 1
)

echo Instalando librerias necesarias para DriveFlow...
python -m pip install -r "%~dp0requirements.txt"
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Hubo un problema instalando las librerias.
    pause
    exit /b 1
)

echo.
echo ====================================================
echo   DriveFlow listo! Ya puedes abrir iniciar_app.bat
echo ====================================================
echo.
pause
