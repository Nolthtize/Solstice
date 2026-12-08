@echo off
setlocal
for %%I in ("%~dp0..\..") do set "RECEIVER_ROOT=%%~fI"
cd /d "%RECEIVER_ROOT%"
"%RECEIVER_ROOT%\.runtime\build-env\Scripts\python.exe" -B -m builder.release.build_receiver %*
exit /b %errorlevel%
