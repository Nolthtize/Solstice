@echo off
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "SHELL_DIR=%ROOT%\builder\shell"
set "OUT=%SHELL_DIR%\bin"
set "WEBVIEW2=%ROOT%\.runtime\webview2"
if not exist "%OUT%" mkdir "%OUT%"
"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /main:OneShot.BridgeSmoke ^
    /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 ^
    /win32manifest:"%SHELL_DIR%\app.manifest" /out:"%OUT%\OneShotBridgeSmoke.exe" ^
    /reference:System.dll /reference:System.Core.dll /reference:System.Windows.Forms.dll ^
    /reference:System.Drawing.dll /reference:System.Web.Extensions.dll ^
    /reference:"%WEBVIEW2%\Microsoft.Web.WebView2.Core.dll" ^
    /reference:"%WEBVIEW2%\Microsoft.Web.WebView2.WinForms.dll" ^
    /resource:"%SHELL_DIR%\BridgeShim.js",OneShot.BridgeShim.js ^
    "%SHELL_DIR%\Program.cs" "%SHELL_DIR%\BackendBridge.cs" "%SHELL_DIR%\ShellApi.cs" "%~dp0ShellBridgeSmoke.cs"
if errorlevel 1 exit /b 1
copy /b /y "%SHELL_DIR%\app.config" "%OUT%\OneShotBridgeSmoke.exe.config" >nul
if errorlevel 1 exit /b 1
for %%F in (Microsoft.Web.WebView2.Core.dll Microsoft.Web.WebView2.WinForms.dll WebView2Loader.dll) do (
    if not exist "%OUT%\%%F" copy /b /y "%WEBVIEW2%\%%F" "%OUT%\%%F" >nul
    if errorlevel 1 exit /b 1
)
"%OUT%\OneShotBridgeSmoke.exe"
exit /b %errorlevel%
