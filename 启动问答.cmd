@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PAUSE_ON_ERROR="
if "%~1"=="" set "PAUSE_ON_ERROR=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing .venv. See README.md section 9.1.
    goto failed
)

rem Keep temporary files out of the project root when Windows TEMP is unavailable.
set "TMPDIR=%CD%\tests\_tmp\windows"
if not exist "%TMPDIR%\" mkdir "%TMPDIR%" || goto failed

:options
if "%~1"=="" goto run
if "%~1"=="--offline" (
    rem The Python flag alone only disables vector retrieval and reranking.
    set "CIVIL_QA_LOCAL_DEMO=1"
    set "CIVIL_QA_PROVIDER=fake"
    set "CIVIL_QA_AUTH_DB=%TMPDIR%\auth.db"
    set "CIVIL_QA_SESSIONS_DB=%TMPDIR%\sessions.db"
    set "CIVIL_QA_OBS_DB=%TMPDIR%\observability.db"
    set "CIVIL_QA_EVAL_DB=%TMPDIR%\eval.db"
    set "CIVIL_QA_GUARD_DB=%TMPDIR%\guard_usage.db"
    set "CIVIL_QA_TRACE_DIR=%TMPDIR%\traces"
    echo Offline demo - simulated answers, separate local data.
)
shift
goto options

:run
"%PY%" scripts\start_platform.py %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
popd
if defined PAUSE_ON_ERROR pause
exit /b 1
