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
using Microsoft.Web.WebView2.WinForms;

namespace OneShot
{
    // Compiled with the production shell sources: exercise the real WebView2
    // document, injected compatibility API, stdio transport and Python worker.
    internal static class BridgeSmoke
    {
        private static readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private static string projectRoot;
        private static string workspace;
        private static string stateDirectory;
        private static string shutdownOrder;
        private static int backendPid;
        private static int exitCode = 1;
        private const string secret = "sk-bridge-smoke-test-only";
        private static WebView2 browser;

        [STAThread]
        private static int Main()
        {
            projectRoot = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", ".."));
            workspace = Path.Combine(projectRoot, ".tmp", "shell-bridge-smoke-" + Guid.NewGuid().ToString("N"));
            stateDirectory = Path.Combine(workspace, "中文 状态");
            Prepare();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (ShellForm form = new ShellForm(stateDirectory))
            {
                form.ShowInTaskbar = false;
                form.Opacity = 0;
                browser = (WebView2)typeof(ShellForm).GetField("webView",
                    BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form);
                form.Shown += async delegate
                {
                    try { await CheckAsync(form); exitCode = 0; }
                    catch (Exception exception) { Console.Error.WriteLine(exception); }
                    finally { form.Close(); }
                };
                Application.Run(form);
            }
            if (exitCode == 0)
            {
                try
                {
                    string history = File.ReadAllText(Path.Combine(stateDirectory, "orders.json"));
                    object[] records = (object[])json.DeserializeObject(history);
                    bool cancelled = false;
                    foreach (Dictionary<string, object> record in records)
                        if (Equals(record["orderId"], shutdownOrder)) cancelled = Equals(record["status"], "cancelled");
                    Require(cancelled, "Closing the shell did not cancel the active build.");
                    Require(Directory.GetFileSystemEntries(Path.Combine(workspace, "输出 目录", ".work")).Length == 0,
                        "Closing the shell left a work directory behind.");
                    try
                    {
                        using (Process child = Process.GetProcessById(backendPid))
                            Require(child.HasExited, "Backend process remained after closing the shell.");
                    }
                    catch (ArgumentException) { }
                    Require(!File.ReadAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,
                        "OneShotShell.log")).Contains(secret), "API key leaked into shell logs.");
                    Console.WriteLine("PASS: real UI build, UTF-8 settings, reproducibility, cancellation, timeout, disconnect and shutdown.");
                    Console.WriteLine("Smoke workspace: " + workspace);
                }
                catch (Exception exception) { Console.Error.WriteLine(exception); exitCode = 1; }
            }
            return exitCode;
        }

        private static void Require(bool condition, string message)
        {
            if (!condition) throw new InvalidOperationException(message);
        }

        private static void Prepare()
        {
            string baseFolder = Path.Combine(workspace, "bases", "standard");
            Directory.CreateDirectory(baseFolder);
            Directory.CreateDirectory(stateDirectory);
            File.WriteAllBytes(Path.Combine(baseFolder, "OneShot.exe"), Encoding.UTF8.GetBytes("test base, never executed"));
            File.WriteAllText(Path.Combine(baseFolder, "base.json"), WireJson.Encode(new {
                edition = "standard", version = "smoke-1", builtAt = "2026-10-31T00:00:00+08:00",
                capabilities = new[] { "shell", "fs_read" }, entry = "OneShot.exe"
            }), new UTF8Encoding(false));
            byte[] payload = new byte[8 * 1024 * 1024];
            using (RandomNumberGenerator random = RandomNumberGenerator.Create()) random.GetBytes(payload);
            File.WriteAllBytes(Path.Combine(baseFolder, "payload.bin"), payload);
            File.WriteAllText(Path.Combine(stateDirectory, "settings.json"), WireJson.Encode(new {
                defaultModel = new { baseUrl = "https://example.com/v1", model = "smoke-model" },
                defaultRecipient = "测试接收人", basesDir = Path.Combine(workspace, "bases"),
                outputDir = Path.Combine(workspace, "输出 目录")
            }), new UTF8Encoding(false));
        }

        private static async Task<object> Evaluate(string script)
        {
            string result = await browser.CoreWebView2.ExecuteScriptAsync(script);
            return json.DeserializeObject(result);
        }

        private static async Task WaitFor(string expression, int milliseconds = 25000)
        {
            Stopwatch timer = Stopwatch.StartNew();
            while (timer.ElapsedMilliseconds < milliseconds)
            {
                if (browser.CoreWebView2 != null && Equals(await Evaluate(expression), true)) return;
                await Task.Delay(50);
            }
            throw new TimeoutException("UI condition was not met: " + expression);
        }

        private static async Task<object> Call(string expression)
        {
            await Evaluate("window.__bridgeSmokeResult = null; (async () => { try { "
                + "window.__bridgeSmokeResult = {ok:true,value:await (" + expression + ")};"
                + " } catch (error) { window.__bridgeSmokeResult = {ok:false,error:String(error)}; } })();");
            await WaitFor("window.__bridgeSmokeResult !== null");
            Dictionary<string, object> result = WireJson.Decode((string)await Evaluate("JSON.stringify(window.__bridgeSmokeResult)"));
            Require(Equals(result["ok"], true), "JavaScript smoke expression failed.");
            return result["value"];
        }

        private static Dictionary<string, object> Success(object result)
        {
            Dictionary<string, object> response = (Dictionary<string, object>)result;
            Require(Equals(response["ok"], true), "API call failed: " + WireJson.Encode(response));
            return response;
        }

        private static async Task CheckAsync(ShellForm form)
        {
            await WaitFor("document.getElementById('environment-label')?.textContent === '本地服务已连接'");
            Require(Equals(await Evaluate("USE_MOCK"), false), "The shell still uses mock data.");
            Require(Convert.ToInt32(await Evaluate("Object.keys(window.pywebview.api).length")) == 14,
                "Compatibility API is incomplete.");
            Console.WriteLine("PASS: live WebView2 frontend connected to Python.");

            // Concurrent calls must preserve request/response matching.
            object[] concurrent = (object[])await Call("Promise.all([window.pywebview.api.getSettings(),"
                + "window.pywebview.api.bases(),window.pywebview.api.orders()])");
            Require(Success(concurrent[0])["data"] is Dictionary<string, object>, "Settings response mismatched.");
            Require(((object[])Success(concurrent[1])["data"]).Length == 3, "Bases response mismatched.");
            Require(((object[])Success(concurrent[2])["data"]).Length == 0, "Orders response mismatched.");
            Dictionary<string, object> invalidPicker = (Dictionary<string, object>)await Call("window.pywebview.api.pickFile('invalid')");
            Require(Equals(invalidPicker["ok"], false), "Native picker arguments were not validated.");

            await Evaluate("document.querySelector('[data-page=settings]').click();");
            await WaitFor("!document.getElementById('page-settings').hidden");
            await Evaluate("document.getElementById('default-recipient').value='中文持久化测试';"
                + "document.getElementById('save-settings').click();");
            await WaitFor("!document.getElementById('save-settings').disabled");
            Dictionary<string, object> settings = (Dictionary<string, object>)Success(
                await Call("window.pywebview.api.getSettings()"))["data"];
            Require(Equals(settings["defaultRecipient"], "中文持久化测试"), "UI settings did not persist.");

            await Evaluate("document.querySelector('[data-page=new]').click(); document.getElementById('draft-form').requestSubmit();");
            await WaitFor("document.querySelectorAll('.field.has-error').length > 0");
            await Evaluate("for(const [id,value] of Object.entries({objective:'桥接真实构建',criteria:'产出可校验任务包',"
                + "'api-key':'" + secret + "'})){const input=document.getElementById(id); input.value=value;"
                + "input.dispatchEvent(new Event('input',{bubbles:true}));} document.getElementById('draft-form').requestSubmit();");
            await WaitFor("document.getElementById('build-state').textContent === '已完成'");
            Dictionary<string, object> order = (Dictionary<string, object>)((object[])Success(
                await Call("window.pywebview.api.orders()"))["data"])[0];
            string zipPath = (string)order["zipPath"];
            Require(File.Exists(zipPath) && zipPath.StartsWith(workspace), "UI did not produce an isolated real ZIP.");
            using (SHA256 sha = SHA256.Create())
            using (FileStream stream = File.OpenRead(zipPath))
            {
                string digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
                Require(Equals(order["sha256"], digest), "ZIP hash differs from UI result.");
            }
            Require(Equals(await Evaluate("document.querySelectorAll('.page-heading').length"), 0), "Removed headings returned.");
            Require(Equals(await Evaluate("getComputedStyle(document.body).overflow === 'hidden' && "
                + "document.querySelector('.workspace-footer').getBoundingClientRect().bottom <= innerHeight + 1"), true),
                "Footer is outside the viewport.");

            await Evaluate("document.querySelector('[data-page=new]').click();");
            Require(Equals(await Evaluate("(() => {const card=document.querySelector('.summary');"
                + "const note=card.querySelector('.summary-note').getBoundingClientRect();"
                + "const main=document.getElementById('main').getBoundingClientRect();"
                + "return card.scrollHeight <= card.clientHeight + 1 && note.bottom <= main.bottom;})()"), true),
                "Output summary does not fit in the actual viewport.");
            Console.WriteLine("PASS: UI validation, settings, signed ZIP, footer and complete output summary.");

            await Evaluate("window.__smokeDraft={edition:'standard',goal:{objective:'桥接重复构建',successCriteria:['可复现'],"
                + "maxRounds:20,deadlineMinutes:45},model:{baseUrl:'https://example.com/v1',model:'smoke-model',apiKey:'"
                + secret + "'},diagnostics:{enabled:true,recipient:'测试'}};");
            object[] builds = (object[])await Call("(async()=>{const api=window.pywebview.api;"
                + "const checked=await api.validate(window.__smokeDraft);window.__smokeDraft=checked.data.normalized;"
                + "const results=[];for(let n=0;n<2;n++){const built=await api.build(window.__smokeDraft);"
                + "let status;do{await new Promise(r=>setTimeout(r,25));status=(await api.status(built.data.orderId)).data;}"
                + "while(!['done','failed','cancelled'].includes(status.state));results.push(status);}return results;})()");
            Dictionary<string, object> first = (Dictionary<string, object>)builds[0];
            Dictionary<string, object> second = (Dictionary<string, object>)builds[1];
            Require(Equals(first["state"], "done") && Equals(second["state"], "done"), "Repeat build failed.");
            Require(Equals(((Dictionary<string, object>)first["result"])["sha256"],
                ((Dictionary<string, object>)second["result"])["sha256"]), "Build output is not reproducible.");

            // A larger local fixture keeps cancellation deterministic without sleeps in production.
            using (FileStream large = File.Create(Path.Combine(workspace, "bases", "standard", "large.bin")))
                large.SetLength(128 * 1024 * 1024);
            Dictionary<string, object> cancelled = (Dictionary<string, object>)await Call("(async()=>{const api=window.pywebview.api;"
                + "const built=await api.build(window.__smokeDraft);const cancel=await api.cancel(built.data.orderId);"
                + "let status;do{await new Promise(r=>setTimeout(r,25));status=(await api.status(built.data.orderId)).data;}"
                + "while(!['done','failed','cancelled'].includes(status.state));return {cancel,status};})()");
            Require(Equals(((Dictionary<string, object>)cancelled["status"])["state"], "cancelled"),
                "Cancellation did not reach Python.");

            // Verify timeout recovery and unexpected process death using a separate isolated worker.
            using (BackendBridge transport = new BackendBridge())
            {
                transport.Start(projectRoot, stateDirectory);
                object timeout = await transport.CallAsync("getSettings", new object[0], 0);
                Require(Equals(WireJson.Decode(WireJson.Encode(timeout))["ok"], false), "Timeout did not produce an envelope.");
                Success(await transport.CallAsync("getSettings", new object[0]));
                Process process = (Process)typeof(BackendBridge).GetField("process",
                    BindingFlags.Instance | BindingFlags.NonPublic).GetValue(transport);
                process.Kill();
                process.WaitForExit();
                object disconnected = await transport.CallAsync("getSettings", new object[0]);
                Require(Equals(WireJson.Decode(WireJson.Encode(disconnected))["ok"], false), "Disconnected call was not rejected.");
                await transport.StopAsync();
            }

            Dictionary<string, object> active = Success(await Call("window.pywebview.api.build(window.__smokeDraft)"));
            shutdownOrder = (string)((Dictionary<string, object>)active["data"])["orderId"];
            ShellApi shellApi = (ShellApi)typeof(ShellForm).GetField("api",
                BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form);
            BackendBridge nativeBackend = (BackendBridge)typeof(ShellApi).GetField("backend",
                BindingFlags.Instance | BindingFlags.NonPublic).GetValue(shellApi);
            backendPid = ((Process)typeof(BackendBridge).GetField("process",
                BindingFlags.Instance | BindingFlags.NonPublic).GetValue(nativeBackend)).Id;
        }
    }
}
