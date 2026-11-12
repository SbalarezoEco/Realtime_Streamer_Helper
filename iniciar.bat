@echo off
setlocal
rem Arranque de Realtime Streamer Helper en Windows.
rem Activa .venv (lo crea e instala requirements.txt si no existe), abre el panel y ejecuta run.py.

cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto activar

echo Creando entorno virtual .venv ...
where py >nul 2>nul
if errorlevel 1 goto sin_launcher
py -3.11 -m venv .venv
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
goto comprobar_venv

:sin_launcher
python -m venv .venv

:comprobar_venv
if exist ".venv\Scripts\python.exe" goto instalar
echo No se pudo crear .venv. Instala Python 3.11 y vuelve a intentarlo.
pause
exit /b 1

:instalar
call ".venv\Scripts\activate.bat"
echo Instalando dependencias de requirements.txt ...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Fallo la instalacion de dependencias.
    pause
    exit /b 1
)
goto arrancar

:activar
call ".venv\Scripts\activate.bat"

:arrancar
rem Abre el panel unos segundos despues, cuando el servidor ya escucha.
start "" /b cmd /c "timeout /t 5 /nobreak >nul & start "" http://localhost:8000/config"

python run.py

echo.
echo El servidor se detuvo.
pause
