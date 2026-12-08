@echo off
setlocal
for %%I in ("%~dp0..\..\..") do set "ONESHOT_ROOT=%%~fI"
if not defined ONESHOT_PYTHON set "ONESHOT_PYTHON=C:\Python314\python.exe"
if not defined ONESHOT_EXECUTOR_ENV set "ONESHOT_EXECUTOR_ENV=%ONESHOT_ROOT%\.runtime\executor-env"
if not exist "%ONESHOT_EXECUTOR_ENV%\Scripts\python.exe" (
  "%ONESHOT_PYTHON%" -m venv "%ONESHOT_EXECUTOR_ENV%"
  if errorlevel 1 exit /b 1
)
set "ONESHOT_WHEELS=%ONESHOT_ROOT%\.runtime\executor-research\windows-use\deps"
if exist "%ONESHOT_WHEELS%\resolved.json" (
  "%ONESHOT_EXECUTOR_ENV%\Scripts\python.exe" -m pip install --disable-pip-version-check --no-index --find-links "%ONESHOT_WHEELS%" --find-links "%ONESHOT_ROOT%\.runtime\executor-research\windows-use" --no-deps --require-hashes -r "%~dp0requirements-runtime.txt"
) else (
  "%ONESHOT_EXECUTOR_ENV%\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary=:all: --no-deps --require-hashes -r "%~dp0requirements-runtime.txt"
)
if errorlevel 1 exit /b 1
"%ONESHOT_EXECUTOR_ENV%\Scripts\python.exe" -B "%~dp0windows_use_worker.py" --probe
exit /b %errorlevel%
