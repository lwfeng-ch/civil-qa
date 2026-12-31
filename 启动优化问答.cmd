@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing .venv. See README.md section 9.1.
    goto failed
)
"%PY%" scripts\start_optimized.py %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
popd
if "%~1"=="" pause
exit /b 1
