@echo off
setlocal
for %%I in ("%~dp0..") do set "RX_ROOT=%%~fI"
set "RX_BIN=%RX_ROOT%\builder\receiver\shell\bin"
set "RX_WV=%RX_ROOT%\.runtime\webview2"
"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 /out:"%RX_BIN%\OneShotReceiverVisual.exe" /reference:System.dll /reference:System.Core.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll /reference:"%RX_WV%\Microsoft.Web.WebView2.Core.dll" /reference:"%RX_WV%\Microsoft.Web.WebView2.WinForms.dll" "%~dp0ReceiverVisual.cs"
if errorlevel 1 exit /b 1
"%RX_BIN%\OneShotReceiverVisual.exe" "%RX_ROOT%" %*
exit /b %errorlevel%
