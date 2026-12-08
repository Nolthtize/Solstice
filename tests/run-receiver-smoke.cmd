@echo off
setlocal
for %%I in ("%~dp0..") do set "RX_ROOT=%%~fI"
set "RX_SRC=%RX_ROOT%\builder\receiver\shell"
set "RX_BIN=%RX_SRC%\bin"
set "RX_WV=%RX_ROOT%\.runtime\webview2"
"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 /main:ReceiverSmoke /win32manifest:"%RX_SRC%\app.manifest" /out:"%RX_BIN%\OneShotReceiverSmoke.exe" /reference:System.dll /reference:System.Core.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll /reference:"%RX_WV%\Microsoft.Web.WebView2.Core.dll" /reference:"%RX_WV%\Microsoft.Web.WebView2.WinForms.dll" "%RX_SRC%\Program.cs" "%RX_SRC%\BackendBridge.cs" "%~dp0ReceiverSmoke.cs"
if errorlevel 1 exit /b 1
copy /b /y "%RX_SRC%\app.config" "%RX_BIN%\OneShotReceiverSmoke.exe.config" >nul
"%RX_BIN%\OneShotReceiverSmoke.exe" "%RX_ROOT%" %*
exit /b %errorlevel%
