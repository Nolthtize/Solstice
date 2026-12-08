@echo off
setlocal
for %%I in ("%~dp0..\..\..") do set "ONESHOT_ROOT=%%~fI"
if not defined ONESHOT_EXECUTOR_ENV set "ONESHOT_EXECUTOR_ENV=%ONESHOT_ROOT%\.runtime\executor-env"
"%ONESHOT_EXECUTOR_ENV%\Scripts\python.exe" -B "%~dp0windows_use_worker.py" --probe
exit /b %errorlevel%
