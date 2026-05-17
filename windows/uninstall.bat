@echo off
setlocal
echo Removing "Start at login" registry entry (if present)...
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v ControlC /f 2>nul

echo Stopping running instances of clipboard_manager_win.py...
taskkill /F /IM pythonw.exe /FI "WINDOWTITLE eq Control+C*" 2>nul

echo.
echo Uninstalled. The history database at %USERPROFILE%\.controlc_history.db has been kept.
echo Delete it manually if you want a clean wipe.
endlocal
