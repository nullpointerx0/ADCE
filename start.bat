@echo off
rem Start the whole ADCE demonstration (double-click). Only Docker Desktop is needed. See docs\CONTAINERS.md.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0docker\start.ps1"
set "ADCE_EXIT=%ERRORLEVEL%"
rem Keep a double-clicked window open so the messages can be read. ADCE_NO_PAUSE=1 skips this.
if not defined ADCE_NO_PAUSE pause
exit /b %ADCE_EXIT%
