@echo off
setlocal enabledelayedexpansion

REM =============================================================================
REM  MPPA Automation — run_tests.cmd
REM  Usage:
REM    run_tests                                              -> full pre-registration suite
REM    run_tests all                                          -> entire suite (agency + admin)
REM    run_tests agency                                       -> agency-only suite (tests\, admin excluded)
REM    run_tests admin                                        -> admin-only suite (tests\admin)
REM    run_tests tests\test_pre_registration.py              -> same, explicit
REM    run_tests tests\                                       -> every test in the project
REM    run_tests tests\test_pre_registration.py -k tc05      -> one TC from a file
REM    run_tests all -m slow                                  -> marked tests across the whole suite
REM =============================================================================

REM ── Switch to the drive and folder containing this script ─────────────────────
%~d0
cd /d "%~dp0"

REM ── Paths ─────────────────────────────────────────────────────────────────────
REM Report folder, file and history are set in allurerc.mjs (Allure 3). The history
REM file reports\allure-history.jsonl is kept across runs on purpose.
set RESULTS_DIR=reports\allure-results
set REPORT_DIR=reports\allure-report
set REPORT_FILE=reports\allure-report.html

REM ── Step 1: Clean previous results ───────────────────────────────────────────
echo.
echo [1/3] Cleaning previous results...
if exist "%RESULTS_DIR%" rmdir /s /q "%RESULTS_DIR%"
if exist "%REPORT_DIR%"  rmdir /s /q "%REPORT_DIR%"
if exist "%REPORT_FILE%" del /q "%REPORT_FILE%"
mkdir "%RESULTS_DIR%"

REM ── Step 2: Resolve test target and extra args ────────────────────────────────
set TEST_TARGET=tests\test_pre_registration.py
set IGNORE_ARGS=
set EXTRA_ARGS=

if not "%~1"=="" (
    if /i "%~1"=="all" (
        set TEST_TARGET=tests
        shift
    ) else if /i "%~1"=="agency" (
        set TEST_TARGET=tests
        set IGNORE_ARGS=--ignore=tests\admin
        shift
    ) else if /i "%~1"=="admin" (
        set TEST_TARGET=tests\admin
        shift
    ) else (
        set TEST_TARGET=%~1
        shift
    )
)

:args_loop
if "%~1"=="" goto :args_done
set EXTRA_ARGS=!EXTRA_ARGS! %~1
shift
goto :args_loop
:args_done

REM ── Step 3: Run pytest ────────────────────────────────────────────────────────
echo.
echo [2/3] Running pytest on: %TEST_TARGET%
if not "!IGNORE_ARGS!"=="" echo       Ignoring:  !IGNORE_ARGS!
if not "!EXTRA_ARGS!"=="" echo       Extra args:!EXTRA_ARGS!
echo.
pytest "%TEST_TARGET%" %IGNORE_ARGS% --alluredir="%RESULTS_DIR%" -v %EXTRA_ARGS%
set PYTEST_EXIT=%ERRORLEVEL%

REM ── Step 4: Generate the Allure 3 report (single HTML file, no Java) ─────────
echo.
echo [3/3] Generating Allure report...
if not exist "node_modules\.bin\allure.cmd" (
    echo.
    echo ERROR: the Allure 3 CLI is not installed. Install it once with:  npm ci
    echo        ^(needs Node.js; the version is pinned in package.json^)
    goto :end
)
call npx --no-install allure generate "%RESULTS_DIR%" --config allurerc.mjs --clean

if not exist "%REPORT_DIR%\index.html" (
    echo.
    echo ERROR: "%REPORT_DIR%\index.html" not found after allure generate.
    goto :end
)
copy /y "%REPORT_DIR%\index.html" "%REPORT_FILE%" >nul
echo.
echo ============================================================
echo  Report ready: %REPORT_FILE%
echo ============================================================

:end
echo.
echo [Done] pytest exit code: %PYTEST_EXIT%
exit /b %PYTEST_EXIT%