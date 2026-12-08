using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace OneShot
{
    // Only --real-explorer invokes Windows Shell; normal tests inject navigation.
    internal static class ExplorerNavigationSmoke
    {
        private static readonly List<object> checks = new List<object>();
        private static string workspace, folder, file;
        private static WebView2 browser;
        private static int errors, exitCode = 1;
        private static bool realExplorer, backendExited;
        private static IntPtr backendHandle;

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll")]
        private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr handle);

        [STAThread]
        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            workspace = Path.GetFullPath(args[0]);
            realExplorer = args.Length > 1 && args[1] == "--real-explorer";
            folder = Path.Combine(workspace, "中文 空格,逗号");
            Directory.CreateDirectory(folder);
            file = Path.Combine(folder, "测试 包,非任务.zip");
            // Empty ZIP, not a task, model configuration or user order.
            File.WriteAllBytes(file, new byte[] {80,75,5,6,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0});
            if (args.Length > 1 && (args[1] == "--diagnostics-only" || args[1] == "--diagnostics-open" || args[1] == "--diagnostics-launch"))
            {
                File.WriteAllText(Path.Combine(workspace, "explorer-context-diagnostics.json"),
                    WireJson.Encode(ExplorerDiagnostics.Capture(folder, file, args[1] == "--diagnostics-open", "standalone-sta")), new UTF8Encoding(false));
                if (args[1] == "--diagnostics-launch")
                    File.WriteAllText(Path.Combine(workspace, "explorer-native-launch.json"),
                        WireJson.Encode(ExplorerDiagnostics.LaunchNative(folder, file)), new UTF8Encoding(false));
                return 0;
            }
            try
            {
                UnitChecks();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (ShellForm form = new ShellForm(Path.Combine(workspace, "state")))
                {
                    form.ShowInTaskbar = false;
                    form.Opacity = 0;
                    browser = (WebView2)Field(typeof(ShellForm), "webView").GetValue(form);
                    browser.CoreWebView2InitializationCompleted += async delegate(object sender, CoreWebView2InitializationCompletedEventArgs e)
                    {
                        if (!e.IsSuccess) return;
                        browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Runtime.exceptionThrown").DevToolsProtocolEventReceived += delegate { errors++; };
                        browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Runtime.consoleAPICalled").DevToolsProtocolEventReceived += delegate(object s, CoreWebView2DevToolsProtocolEventReceivedEventArgs value)
                        { if (value.ParameterObjectAsJson.Contains("\"type\":\"error\"")) errors++; };
                        browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Log.entryAdded").DevToolsProtocolEventReceived += delegate(object s, CoreWebView2DevToolsProtocolEventReceivedEventArgs value)
                        { if (value.ParameterObjectAsJson.Contains("\"level\":\"error\"")) errors++; };
                        await browser.CoreWebView2.CallDevToolsProtocolMethodAsync("Runtime.enable", "{}");
                        await browser.CoreWebView2.CallDevToolsProtocolMethodAsync("Log.enable", "{}");
                    };
                    form.Shown += async delegate
                    {
                        try { await RoutingChecks(form); exitCode = 0; }
                        catch (Exception exception) { Console.Error.WriteLine(exception.GetType().Name + ": " + exception.Message); }
                        finally { form.Close(); }
                    };
                    Application.Run(form);
                }
                if (backendHandle != IntPtr.Zero) backendExited = WaitForSingleObject(backendHandle, 5000) == 0;
                Require(backendExited, "Frozen backend did not exit.");
                Require(errors == 0, "WebView console errors occurred.");
            }
            catch (Exception exception)
            { exitCode = 1; Console.Error.WriteLine(exception.GetType().Name + ": " + exception.Message); }
            finally
            {
                if (backendHandle != IntPtr.Zero) CloseHandle(backendHandle);
                File.WriteAllText(Path.Combine(workspace, "explorer-navigation-smoke.json"), WireJson.Encode(new {
                    passed = exitCode == 0, checks = checks, consoleErrors = errors,
                    backendExited = backendExited, realExplorerRequested = realExplorer,
                    visualSelectionVerified = false, modelCalled = false, taskBuilt = false,
                    dummyDirectory = folder, dummyFile = file
                }), new UTF8Encoding(false));
            }
            return exitCode;
        }

        private static FieldInfo Field(Type type, string name)
        { return type.GetField(name, BindingFlags.Instance | BindingFlags.NonPublic); }
        private static void Require(bool condition, string reason)
        { if (!condition) throw new InvalidOperationException(reason); }
        private static Dictionary<string, object> Decode(object response)
        { return WireJson.Decode(WireJson.Encode(response)); }
        private static bool Success(object response)
        { return Equals(Decode(response)["ok"], true); }
        private static string ErrorCode(object response)
        { return (string)((Dictionary<string, object>)Decode(response)["error"])["code"]; }

        private static void UnitChecks()
        {
            string actualFolder = null, actualSelection = null;
            int calls = 0;
            ExplorerNavigation navigation = new ExplorerNavigation(delegate(string f, string s)
            { calls++; actualFolder = f; actualSelection = s; });
            Require(Success(navigation.Open(new object[] { folder }, false)), "Folder open failed.");
            Require(actualFolder == folder && actualSelection == null, "Folder open changed Unicode or punctuation.");
            Require(Success(navigation.Open(new object[] { file }, false)), "File parent open failed.");
            Require(actualFolder == folder && actualSelection == null, "File parent is wrong.");
            Require(Success(navigation.Open(new object[] { file }, true)), "File reveal failed.");
            Require(actualFolder == folder && actualSelection == file, "File reveal changed Unicode or punctuation.");
            Require(Success(navigation.Open(new object[] { folder + Path.DirectorySeparatorChar }, true)), "Directory reveal failed.");
            Require(actualFolder == Path.GetDirectoryName(folder) && actualSelection == folder + Path.DirectorySeparatorChar, "Directory reveal is wrong.");
            string root = Path.GetPathRoot(workspace);
            Require(Success(navigation.Open(new object[] { root }, true)), "Root reveal failed.");
            Require(actualFolder == root && actualSelection == null, "Drive root must open directly.");
            checks.Add(new { kind = "unit-paths", passed = true, unicodeSpaceCommaPreserved = true, fileParent = true, directoryReveal = true, driveRoot = true });

            int before = calls;
            foreach (object[] arguments in new object[][] { null, new object[0], new object[] { 1 }, new object[] { " " }, new object[] { folder, file } })
                Require(ErrorCode(navigation.Open(arguments, false)) == "E_SCHEMA", "Invalid arguments did not return E_SCHEMA.");
            Require(ErrorCode(navigation.Open(new object[] { Path.Combine(folder, "missing.zip") }, true)) == "E_IO", "Missing path did not return E_IO.");
            Require(calls == before, "Invalid path or args reached Windows Shell.");
            checks.Add(new { kind = "unit-rejections", passed = true, noNavigation = true });

            navigation = new ExplorerNavigation(delegate { throw new COMException("test-only", unchecked((int)0x80070005)); });
            Dictionary<string, object> failed = Decode(navigation.Open(new object[] { file }, true));
            Dictionary<string, object> error = (Dictionary<string, object>)failed["error"];
            Dictionary<string, object> detail = (Dictionary<string, object>)error["detail"];
            Require(Equals(failed["ok"], false) && Equals(error["code"], "E_IO") && Equals(detail["operation"], "reveal")
                && Equals(detail["type"], "COMException") && Equals(detail["hresult"], "0x80070005"), "Shell HRESULT detail lost.");
            checks.Add(new { kind = "unit-hresult", passed = true, hresult = "0x80070005", operation = "reveal" });
        }

        private static async Task<object> Evaluate(string script)
        { return WireJson.Decode("{\"value\":" + await browser.CoreWebView2.ExecuteScriptAsync(script) + "}")["value"]; }
        private static async Task WaitFor(string expression)
        {
            Stopwatch timer = Stopwatch.StartNew();
            while (timer.ElapsedMilliseconds < 60000)
            {
                if (browser.CoreWebView2 != null && Equals(await Evaluate(expression), true)) return;
                await Task.Delay(100);
            }
            throw new TimeoutException("WebView condition timed out.");
        }
        private static async Task<Dictionary<string, object>> Call(string method, object[] args)
        {
            await Evaluate("window.__explorerResult=null;(async()=>{window.__explorerResult=await window.pywebview.api["
                + WireJson.Encode(method) + "](..." + WireJson.Encode(args) + ");})();");
            await WaitFor("window.__explorerResult!==null");
            return (Dictionary<string, object>)await Evaluate("window.__explorerResult");
        }

        private static async Task RoutingChecks(ShellForm form)
        {
            await WaitFor("document.getElementById('environment-label')?.textContent==='本地服务已连接'");
            Require(Equals(await Evaluate("USE_MOCK"), false), "Mock frontend was used.");
            ShellApi api = (ShellApi)Field(typeof(ShellForm), "api").GetValue(form);
            BackendBridge backend = (BackendBridge)Field(typeof(ShellApi), "backend").GetValue(api);
            Process process = (Process)Field(typeof(BackendBridge), "process").GetValue(backend);
            string expected = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", "..", ".runtime", "OneShotBackend.exe"));
            Require(Path.GetFullPath(process.MainModule.FileName) == expected, "Application did not use copied frozen backend.");
            backendHandle = OpenProcess(0x00100000, false, process.Id);
            Require(backendHandle != IntPtr.Zero, "Cannot retain backend exit handle.");
            Require(Success(await Call("getSettings", new object[0])), "Frozen backend was not ready.");

            int calls = 0;
            string receivedFolder = null, receivedSelection = null;
            ExplorerNavigation navigation = new ExplorerNavigation(delegate(string f, string s)
            { calls++; receivedFolder = f; receivedSelection = s; });
            Field(typeof(ShellApi), "explorer").SetValue(api, navigation);
            // The normal backend route is now unavailable. Native navigation must still work.
            Field(typeof(BackendBridge), "unavailable").SetValue(backend, true);
            Require(ErrorCode(await Call("getSettings", new object[0])) == "E_IO", "Backend isolation control did not fail.");
            Dictionary<string, object> opened = await Call("openFolder", new object[] { folder });
            Require(Success(opened) && Equals(((Dictionary<string, object>)opened["data"])["ok"], true), "openFolder envelope changed.");
            Require(calls == 1 && receivedFolder == folder && receivedSelection == null, "openFolder did not use native routing.");
            Require(Success(await Call("reveal", new object[] { file })), "reveal failed with unavailable backend.");
            Require(calls == 2 && receivedFolder == folder && receivedSelection == file, "reveal did not use native routing.");
            Require(ErrorCode(await Call("openFolder", new object[0])) == "E_SCHEMA", "Native args did not return E_SCHEMA.");
            Require(ErrorCode(await Call("reveal", new object[] { Path.Combine(folder, "missing.zip") })) == "E_IO", "Native missing path did not return E_IO.");
            Require(calls == 2, "Invalid native request reached navigation.");
            checks.Add(new { kind = "webview-native-route", passed = true, frozenBackendVerified = true,
                backendUnavailableControl = true, methods = new [] { "openFolder", "reveal" }, envelopePreserved = true });

            if (realExplorer)
            {
                File.WriteAllText(Path.Combine(workspace, "explorer-context-diagnostics.json"),
                    WireJson.Encode(ExplorerDiagnostics.Capture(folder, file, false, "webview-ui-sta")), new UTF8Encoding(false));
                Field(typeof(ShellApi), "explorer").SetValue(api, new ExplorerNavigation(WindowsExplorer.Open));
                Require(Success(await Call("openFolder", new object[] { folder })), "Real Shell folder call failed.");
                await Task.Delay(500);
                Require(Success(await Call("reveal", new object[] { file })), "Real Shell selection call failed.");
                checks.Add(new { kind = "real-explorer-shell-api", passed = true, onlyOwnedDummyPaths = true,
                    shellApiAccepted = true, visualSelectionVerified = false });
            }
            Console.WriteLine("PASS: navigation paths/errors, real WebView native routing, frozen backend isolation.");
        }
    }
}
