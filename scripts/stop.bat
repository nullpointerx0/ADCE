@echo off
rem Stop the ADCE demonstration (double-click). Containers, volumes, keys and data are kept.
cd /d "%~dp0.."
docker compose --profile tools stop
set "ADCE_EXIT=%ERRORLEVEL%"
if not defined ADCE_NO_PAUSE pause
exit /b %ADCE_EXIT%
