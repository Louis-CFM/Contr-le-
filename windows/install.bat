@echo off
setlocal
set DIR=%~dp0
set VENV=%DIR%venv

echo Creating virtual environment...
python -m venv "%VENV%"

echo Installing dependencies...
"%VENV%\Scripts\pip.exe" install -q -r "%DIR%requirements_win.txt"

echo Generating tray icon...
"%VENV%\Scripts\python.exe" "%DIR%make_icon_win.py"

echo.
echo Installation finished.
echo.
echo To start the app silently (no console window):
echo   "%VENV%\Scripts\pythonw.exe" "%DIR%clipboard_manager_win.py"
echo.
echo To enable "Start at login", open the tray menu -^> Parametres -^> Demarrer au login.
endlocal
