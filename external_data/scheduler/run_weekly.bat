@echo off
REM Weekly: Naver shopping -> YouTube keyword candidates -> Musinsa crawling (external_data\)
REM If one step fails, the next steps still run. Exit code 1 if any step failed.
REM Log: <project root>\logs\external_data\weekly_YYYYMMDD.log
setlocal
REM Python: the PY environment variable if set (e.g. setx PY "C:\path\to\python.exe"), otherwise python on PATH
if not defined PY set "PY=python"
cd /d "%~dp0.."
set "LOGDIR=%~dp0..\..\logs\external_data"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "TODAY=%%d"
set "LOG=%LOGDIR%\weekly_%TODAY%.log"
set "FAILED=0"

call :step naver_keyword_trend.py
call :step youtube_keyword_candidates.py
call :step musinsa_crawler.py

call :now
echo ===== [%NOW%] done, failed=%FAILED% >> "%LOG%"
exit /b %FAILED%

:step
call :now
echo ===== [%NOW%] %~1 >> "%LOG%"
"%PY%" -X utf8 %~1 >> "%LOG%" 2>&1
set "RC=%errorlevel%"
call :now
echo ===== [%NOW%] %~1 exit code %RC% >> "%LOG%"
REM exit code 75 = skipped because the same collector is already running (not a failure)
if not "%RC%"=="0" if not "%RC%"=="75" set "FAILED=1"
exit /b 0

:now
REM Log timestamp in a fixed format (yyyy-MM-dd HH:mm:ss) regardless of the Windows date settings.
REM %date% %time% differ per PC locale, and the admin dashboard reads these lines.
for /f "delims=" %%t in ('powershell -NoProfile -Command "Get-Date -Format \"yyyy-MM-dd HH:mm:ss\""') do set "NOW=%%t"
exit /b 0
