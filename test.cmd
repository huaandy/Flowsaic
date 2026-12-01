@echo off
rem Runs every Flowsaic test in one go:
rem   1. backend   - pytest (DB tests use a separate flowsaic_test database; skipped without Docker)
rem   2. front end - Vitest unit tests, then the TypeScript type check
rem   3. E2E       - Playwright in Edge against the real app (starts it if it isn't running;
rem                  Docker must be running for the database)
rem Usage:  test.cmd           everything
rem         test.cmd -NoE2E    skip the browser tests
rem Keep this file plain ASCII with Windows line endings (see AGENTS.md).
setlocal
set "ROOT=%~dp0"
set "FAILED="

echo.
echo === 1/3 Backend tests (pytest) ===
pushd "%ROOT%backend"
uv run pytest -q
if errorlevel 1 set "FAILED=%FAILED% backend"
popd

echo.
echo === 2/3 Front-end tests (Vitest) and type check ===
pushd "%ROOT%frontend"
call npm test
if errorlevel 1 set "FAILED=%FAILED% frontend-unit"
call npm run typecheck
if errorlevel 1 set "FAILED=%FAILED% frontend-typecheck"
popd

if /i "%~1"=="-NoE2E" goto summary
echo.
echo === 3/3 End-to-end tests (Playwright) ===
pushd "%ROOT%frontend"
call npm run test:e2e
if errorlevel 1 set "FAILED=%FAILED% e2e"
popd

:summary
echo.
if defined FAILED (
  echo FAILED:%FAILED%
  echo Scroll up to the first red test. Each part can be re-run on its own: see README.md, Tests.
  exit /b 1
)
echo All tests passed.
exit /b 0
