@echo off
setlocal
set "CSC=C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
set "SHELL_DIR=%~dp0"
for %%I in ("%SHELL_DIR%..\..\..") do set "ROOT=%%~fI"
set "WEBVIEW2=%ROOT%\.runtime\webview2"
set "OUT=%SHELL_DIR%bin"
if not exist "%CSC%" exit /b 1
for %%F in (Microsoft.Web.WebView2.Core.dll Microsoft.Web.WebView2.WinForms.dll WebView2Loader.dll) do (
  if not exist "%WEBVIEW2%\%%F" exit /b 1
)
if not exist "%OUT%" mkdir "%OUT%"
if errorlevel 1 exit /b 1
"%CSC%" /nologo /target:winexe /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 ^
  /win32manifest:"%SHELL_DIR%app.manifest" /out:"%OUT%\OneShot.exe" ^
  /reference:System.dll /reference:System.Core.dll /reference:System.Windows.Forms.dll ^
  /reference:System.Drawing.dll /reference:System.Web.Extensions.dll ^
  /reference:"%WEBVIEW2%\Microsoft.Web.WebView2.Core.dll" ^
  /reference:"%WEBVIEW2%\Microsoft.Web.WebView2.WinForms.dll" ^
  "%SHELL_DIR%Program.cs" "%SHELL_DIR%BackendBridge.cs"
if errorlevel 1 exit /b 1
copy /b /y "%SHELL_DIR%app.config" "%OUT%\OneShot.exe.config" >nul
if errorlevel 1 exit /b 1
for %%F in (Microsoft.Web.WebView2.Core.dll Microsoft.Web.WebView2.WinForms.dll WebView2Loader.dll) do (
  copy /b /y "%WEBVIEW2%\%%F" "%OUT%\%%F" >nul
  if errorlevel 1 exit /b 1
)
echo Built: "%OUT%\OneShot.exe"
exit /b 0
