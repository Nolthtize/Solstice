@echo off
setlocal
for %%I in ("%~dp0..\..") do set "RELEASE_ROOT=%%~fI"
set "RELEASE_PYTHON=%RELEASE_ROOT%\.runtime\build-env\Scripts\python.exe"
if not exist "%RELEASE_PYTHON%" (
    echo ERROR: Create .runtime\build-env and install builder\release\requirements-build.txt first.
    exit /b 1
)
pushd "%RELEASE_ROOT%"
call "%RELEASE_ROOT%\builder\shell\build-shell.cmd"
if errorlevel 1 (
    popd
    exit /b 1
)
"%RELEASE_PYTHON%" -B -m builder.release --shell-ready %*
set "RELEASE_CODE=%ERRORLEVEL%"
popd
exit /b %RELEASE_CODE%
