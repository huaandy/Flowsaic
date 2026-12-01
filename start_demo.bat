@echo off
rem Start Flowsaic for the demo (Windows), in one double-click.
rem DEMO_MODE=true: saved SAU data only (no mySAU sign-in, no requests to SAU), and Flow answers
rem the scripted demo prompts from saved answers if Gemini can't be reached. DEV_PAGES=false: only
rem the product answers. Then it does everything start.cmd does: starts Docker and the database,
rem the backend and the front end, prints the startup check, and opens http://localhost:8443/.
rem Usage:  start_demo.bat           start for the demo
rem         start_demo.bat -Reset    reset the demo data first (it asks before deleting), then start
rem Keep this file plain ASCII with Windows line endings (see AGENTS.md).
setlocal
set "ROOT=%~dp0"
set "DEMO_MODE=true"
set "DEV_PAGES=false"

rem A Flowsaic already running WITHOUT demo mode would just be reused by start.cmd. Say so instead.
for /f "usebackq delims=" %%M in (`powershell -NoProfile -Command "try { (Invoke-RestMethod -Uri http://127.0.0.1:8000/health -TimeoutSec 2).demo_mode } catch { 'none' }"`) do set "RUNNING=%%M"
if /i "%RUNNING%"=="False" (
  echo Flowsaic is already running, but not in demo mode.
  echo Close the other start.cmd window first ^(or press Ctrl+C in it^), then double-click start_demo.bat again.
  echo.
  pause
  exit /b 1
)

if /i "%~1"=="-Reset" (
  echo Starting the database for the reset...
  docker compose -f "%ROOT%docker-compose.yml" up -d --wait
  if errorlevel 1 (
    echo The database didn't start. Open Docker Desktop, wait until it says it's running, and try again.
    pause
    exit /b 1
  )
  pushd "%ROOT%backend"
  uv run python ..\scripts\reset_demo.py
  popd
  call "%ROOT%start.cmd"
  exit /b
)
call "%ROOT%start.cmd" %*
