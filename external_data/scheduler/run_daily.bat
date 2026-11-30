@echo off
REM Daily: YouTube keyword total views (external_data\youtube_keyword_views.py)
REM Log: <project root>\logs\external_data\daily_YYYYMMDD.log
setlocal
REM Python: the PY environment variable if set (e.g. setx PY "C:\path\to\python.exe"), otherwise python on PATH
if not defined PY set "PY=python"
cd /d "%~dp0.."
set "LOGDIR=%~dp0..\..\logs\external_data"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "TODAY=%%d"
set "LOG=%LOGDIR%\daily_%TODAY%.log"

call :now
echo ===== [%NOW%] youtube_keyword_views.py >> "%LOG%"
"%PY%" -X utf8 youtube_keyword_views.py >> "%LOG%" 2>&1
set "RC=%errorlevel%"
call :now
echo ===== [%NOW%] exit code %RC% >> "%LOG%"
REM exit code 75 = skipped because the same collector is already running (not a failure)
if "%RC%"=="75" exit /b 0
exit /b %RC%

:now
REM Log timestamp in a fixed format (yyyy-MM-dd HH:mm:ss) regardless of the Windows date settings.
REM %date% %time% differ per PC locale, and the admin dashboard reads these lines.
for /f "delims=" %%t in ('powershell -NoProfile -Command "Get-Date -Format \"yyyy-MM-dd HH:mm:ss\""') do set "NOW=%%t"
exit /b 0
