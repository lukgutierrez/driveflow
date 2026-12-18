@echo off
cd /d "%~dp0"

where pythonw >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" pythonw "%~dp0app_desktop.py"
    exit /b 0
)

where pyw >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" pyw "%~dp0app_desktop.py"
    exit /b 0
)

python "%~dp0app_desktop.py"
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Hubo un problema al abrir la aplicacion. Revisa drive_app.log para mas detalles.
    pause
)
