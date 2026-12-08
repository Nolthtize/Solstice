@echo off
setlocal
set "ONESHOT_CSC=C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
for %%I in ("%~dp0..\..") do set "ONESHOT_ROOT=%%~fI"
if not exist "%ONESHOT_ROOT%\.runtime" mkdir "%ONESHOT_ROOT%\.runtime"
if errorlevel 1 exit /b 1
"%ONESHOT_CSC%" /nologo /target:winexe /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 ^
  /win32manifest:"%~dp0app.manifest" /out:"%ONESHOT_ROOT%\.runtime\OneShotLauncher.exe" ^
  /reference:System.dll /reference:System.Core.dll /reference:System.Windows.Forms.dll ^
  /reference:System.Drawing.dll /reference:System.IO.Compression.dll "%~dp0Launcher.cs"
if errorlevel 1 exit /b 1
echo Built: "%ONESHOT_ROOT%\.runtime\OneShotLauncher.exe"
exit /b 0
