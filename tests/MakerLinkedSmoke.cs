using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace OneShot
{
    // Same production shell sources; published UI and frozen backend are copied
    // into an isolated application. Bases stay read-only in the release folder.
    internal static class MakerLinkedSmoke
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
        private static readonly List<object> Checks = new List<object>();
        private static string workspace, backendExecutable;
        private static WebView2 browser;
        private static int backendPid, errors, exitCode = 1;
        private static bool visible;
        private static bool earlyNewOrderOpened, earlyDraftPreserved;
        private static long earlyNewOrderElapsedMs;
        private static int buildTimeoutMilliseconds = 1800000;
        private static string stage = "startup", failure;
        private const string TestKey = "TEST-ONLY-NO-LIVE-MODEL";

        [STAThread]
        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            workspace = Path.GetFullPath(args[0]);
            visible = Array.IndexOf(args, "--visible") >= 0;
            string budget = Environment.GetEnvironmentVariable("ONESHOT_SMOKE_BUILD_TIMEOUT_SECONDS");
            if (!String.IsNullOrEmpty(budget))
            {
                int seconds;
                if (!Int32.TryParse(budget, out seconds) || seconds <= 0 || seconds > Int32.MaxValue / 1000)
                    throw new ArgumentException("The build timeout must be a positive number of seconds.");
                buildTimeoutMilliseconds = seconds * 1000;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (ShellForm form = new ShellForm(Path.Combine(workspace, "state")))
            {
                form.ShowInTaskbar = visible;
                form.Opacity = visible ? 1 : 0;
                browser = (WebView2)typeof(ShellForm).GetField("webView", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form);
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
                    try { await Check(form); exitCode = 0; }
                    catch (Exception exception)
                    {
                        failure = exception.GetType().Name + ": " + exception.Message;
                        Console.Error.WriteLine(stage + ": " + failure);
                    }
                    finally { form.Close(); }
                };
                Application.Run(form);
            }
            bool exited = backendPid != 0;
            if (backendPid != 0)
            {
                try { using (Process process = Process.GetProcessById(backendPid)) exited = process.HasExited; }
                catch (ArgumentException) { }
            }
            if (!exited) exitCode = 1;
            string log = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "OneShotShell.log");
            bool keyAbsent = !File.Exists(log) || !File.ReadAllText(log).Contains(TestKey);
            if (!keyAbsent || errors != 0) exitCode = 1;
            File.WriteAllText(Path.Combine(workspace, "webview-link-smoke.json"), Json.Serialize(new {
                passed = exitCode == 0, consoleErrors = errors, checks = Checks,
                backendPid = backendPid, backendExecutable = backendExecutable, backendExited = exited,
                keyAbsentFromShellLog = keyAbsent, modelCalled = false, desktopActions = false,
                cleanMachineValidated = false, visibleTestWindow = visible,
                earlyNewOrderOpened = earlyNewOrderOpened, earlyDraftPreserved = earlyDraftPreserved,
                earlyNewOrderElapsedMs = earlyNewOrderElapsedMs,
                stage = stage, failure = failure, buildTimeoutMilliseconds = buildTimeoutMilliseconds
            }), new UTF8Encoding(false));
            return exitCode;
        }

        private static void Require(bool condition, string reason)
        { if (!condition) throw new InvalidOperationException(reason); }

        private static async Task<object> Evaluate(string script)
        { return Json.DeserializeObject(await browser.CoreWebView2.ExecuteScriptAsync(script)); }

        private static async Task WaitFor(string expression, int milliseconds = 360000)
        {
            Stopwatch timer = Stopwatch.StartNew();
            while (timer.ElapsedMilliseconds < milliseconds)
            {
                if (browser.CoreWebView2 != null && Equals(await Evaluate(expression), true)) return;
                await Task.Delay(100);
            }
            throw new TimeoutException("UI condition timed out.");
        }

        private static async Task<object> Call(string expression)
        {
            await Evaluate("window.__linkResult=null;(async()=>{try{window.__linkResult={ok:true,value:await(" + expression + ")};}catch{window.__linkResult={ok:false};}})();");
            await WaitFor("window.__linkResult!==null");
            Dictionary<string, object> value = (Dictionary<string, object>)await Evaluate("window.__linkResult");
            Require(Equals(value["ok"], true), "JavaScript bridge call failed.");
            return value["value"];
        }

        private static Dictionary<string, object> Data(object value)
        {
            Dictionary<string, object> response = (Dictionary<string, object>)value;
            Require(Equals(response["ok"], true), "Backend API failed.");
            return (Dictionary<string, object>)response["data"];
        }

        private static async Task Check(ShellForm form)
        {
            await WaitFor("typeof USE_MOCK!=='undefined'&&document.getElementById('environment-label')?.textContent!=='正在连接'");
            Stopwatch firstClick = Stopwatch.StartNew();
            await Evaluate("document.getElementById('new-order').click()");
            await WaitFor("!document.getElementById('page-new').hidden", 10000);
            earlyNewOrderOpened = true;
            earlyNewOrderElapsedMs = firstClick.ElapsedMilliseconds;
            await Evaluate("(()=>{const i=document.getElementById('objective');i.value='启动期间填写的草稿';i.dispatchEvent(new Event('input',{bubbles:true}));})()");
            await WaitFor("document.getElementById('environment-label')?.textContent==='本地服务已连接'");
            earlyDraftPreserved = Equals(await Evaluate("!document.getElementById('page-new').hidden&&document.getElementById('objective').value==='启动期间填写的草稿'"), true);
            Require(earlyDraftPreserved, "Startup response changed the current draft or page.");
            Require(Equals(await Evaluate("USE_MOCK"), false), "Mock frontend was used.");
            ShellApi api = (ShellApi)typeof(ShellForm).GetField("api", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form);
            BackendBridge bridge = (BackendBridge)typeof(ShellApi).GetField("backend", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(api);
            List<string[]> explorerCalls = new List<string[]>();
            typeof(ShellApi).GetField("explorer", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(api,
                new ExplorerNavigation(delegate(string folder, string selection) { explorerCalls.Add(new[] { folder, selection }); }));
            Process process = (Process)typeof(BackendBridge).GetField("process", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(bridge);
            backendPid = process.Id;
            backendExecutable = process.MainModule.FileName;
            Require(Path.GetFullPath(backendExecutable) == Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", "..", ".runtime", "OneShotBackend.exe")),
                "Application did not use its copied frozen backend.");
            Dictionary<string, object> bootstrap = Data(await Call("window.pywebview.api.bootstrap()"));
            Dictionary<string, object> settings = (Dictionary<string, object>)bootstrap["settings"];
            string expectedBases = Environment.GetEnvironmentVariable("ONESHOT_SMOKE_EXPECTED_BASES");
            Require(!String.IsNullOrEmpty(expectedBases) && Path.GetFullPath((string)settings["basesDir"]) == Path.GetFullPath(expectedBases),
                "The backend did not use the explicitly configured test bases directory.");
            Dictionary<string, bool> availability = new Dictionary<string, bool>();
            foreach (Dictionary<string, object> value in (object[])bootstrap["bases"])
                availability[(string)value["edition"]] = Equals(value["ok"], true);
            Require(availability["lite"] && availability["standard"] && !availability["full"], "Unexpected edition availability.");
            await Evaluate("document.getElementById('new-order').click();");
            await WaitFor("document.querySelectorAll('#edition-cards input').length===3");
            Require(Equals(await Evaluate("['lite','standard'].every(e=>!document.querySelector(`#edition-cards input[value=${e}]`).disabled)&&document.querySelector('#edition-cards input[value=full]').disabled"), true),
                "Actual edition controls did not reflect base availability.");
            await Evaluate("document.querySelector('[data-page=settings]').click();");
            await WaitFor("!document.getElementById('page-settings').hidden");
            await Evaluate("document.querySelector('[data-page=new]').click();");
            await WaitFor("!document.getElementById('page-new').hidden");
            Console.WriteLine("PASS: real WebView2 + native bridge + frozen maker; lite/standard enabled, full disabled.");
            foreach (string edition in new [] { "lite", "standard" })
            {
                stage = "submit-" + edition;
                await Evaluate("document.querySelector('[data-page=orders]').click();");
                await WaitFor("!document.getElementById('page-orders').hidden");
                await Evaluate("document.getElementById('new-order').click();");
                await WaitFor("!document.getElementById('page-new').hidden");
                await Evaluate("(()=>{const f=document.getElementById('draft-form');if(!document.getElementById('rounds')){const i=document.createElement('input');i.id='rounds';i.type='hidden';f.appendChild(i);}})()");
                await Evaluate("(() => {const r=document.querySelector('#edition-cards input[value=" + edition + "]');r.click();"
                    + "for(const [id,value] of Object.entries({objective:'界面联通自检 " + edition + "',criteria:'生成有效签名包，不执行任务','base-url':'https://example.invalid/v1','model-name':'test-only-no-live-model','api-key':'" + TestKey + "','rounds':'4','deadline':'5'})){const i=document.getElementById(id);i.value=value;i.dispatchEvent(new Event('input',{bubbles:true}));}"
                    + "const d=document.querySelector('[data-field=\"diagnostics.enabled\"]');d.checked=false;d.dispatchEvent(new Event('change',{bubbles:true}));})()");
                string before = Convert.ToString(await Evaluate("document.getElementById('build-order-id').textContent"));
                await Evaluate("document.getElementById('draft-form').requestSubmit();");
                await WaitFor("!document.getElementById('page-build').hidden&&document.getElementById('build-order-id').textContent!==" + Json.Serialize(before));
                stage = "build-" + edition;
                await WaitFor("!document.getElementById('build-result').hidden&&['已完成','失败','已取消'].includes(document.getElementById('build-state').textContent)", buildTimeoutMilliseconds);
                string identity = Convert.ToString(await Evaluate("document.getElementById('build-order-id').textContent"));
                Dictionary<string, object> status = Data(await Call("window.pywebview.api.status(" + Json.Serialize(identity) + ")"));
                Require(Equals(status["state"], "done"), "UI build failed for " + edition + ".");
                stage = "verify-result-" + edition;
                Dictionary<string, object> result = (Dictionary<string, object>)status["result"];
                string path = (string)result["zipPath"];
                Require(File.Exists(path) && Path.GetFullPath(path).StartsWith(workspace + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase), "Output is outside isolated workspace.");
                string digest;
                using (SHA256 hash = SHA256.Create())
                using (FileStream stream = File.OpenRead(path)) digest = BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
                Require(Equals(result["sha256"], digest), "UI ZIP digest mismatch.");
                int beforeNavigation = explorerCalls.Count;
                await Evaluate("Array.from(document.querySelectorAll('#build-result button')).find(b=>b.textContent==='打开文件夹').click()");
                Stopwatch navigationTimer = Stopwatch.StartNew();
                while (explorerCalls.Count == beforeNavigation && navigationTimer.ElapsedMilliseconds < 60000) await Task.Delay(100);
                Require(explorerCalls.Count == beforeNavigation + 1 && explorerCalls[beforeNavigation][0] == Path.GetDirectoryName(path)
                    && explorerCalls[beforeNavigation][1] == null, "Actual open-directory button did not use native navigation.");
                await Evaluate("Array.from(document.querySelectorAll('#build-result button')).find(b=>b.textContent==='选中文件').click()");
                navigationTimer.Restart();
                while (explorerCalls.Count == beforeNavigation + 1 && navigationTimer.ElapsedMilliseconds < 60000) await Task.Delay(100);
                Require(explorerCalls.Count == beforeNavigation + 2 && explorerCalls[beforeNavigation + 1][0] == Path.GetDirectoryName(path)
                    && explorerCalls[beforeNavigation + 1][1] == path, "Actual select-file button did not use native navigation.");
                Checks.Add(new { edition = edition, state = "done", zipPath = path, sha256 = digest, sizeBytes = new FileInfo(path).Length,
                    actualFormSubmitted = true, actualOpenDirectoryButton = true, actualSelectFileButton = true, navigationInjected = true });
                Console.WriteLine("PASS: " + edition + " actual form submit -> validate/build/status -> real signed ZIP.");
                Console.WriteLine("PASS: " + edition + " actual result buttons -> native navigation (injected, no Explorer window).");
            }
            Require(errors == 0, "Browser console reported an error.");
            stage = "complete";
        }
    }
}
