using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using OneShot.Receiver;

// Compile against production sources; DOM actions exercise the real WebView2,
// native transport and core. No model or desktop tools are used by this test.
internal static class ReceiverSmoke
{
    private static readonly JavaScriptSerializer json = new JavaScriptSerializer();
    private static string project, workspace, package;
    private static int exitCode;
    private static ReceiverForm form;
    private static int errors;
    private static int lastBackend;
    private static IntPtr lastBackendHandle;
    private static readonly List<object> checks = new List<object>();
    private static readonly List<object> cleanupChecks = new List<object>();
    [DllImport("user32.dll")]
    private static extern IntPtr SendMessage(IntPtr window, uint message, IntPtr wparam, IntPtr lparam);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, int processId);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    [STAThread]
    private static int Main(string[] args)
    {
        project = Path.GetFullPath(args[0]);
        workspace = Path.GetFullPath(args[1]);
        package = args.Length > 2 ? Path.GetFullPath(args[2]) : Path.Combine(project, "tests", "demo", "orders",
            "OneShot-standard-T-20261029-001.zip");
        string[] scenarios = args.Length > 3 ? args[3].Split(',') :
            new[] { "complete", "cancel", "emergency", "disconnect", "start-failed", "reject" };
        foreach (string scenario in scenarios)
            if (scenario != "complete" && scenario != "cancel" && scenario != "emergency" && scenario != "disconnect"
                    && scenario != "start-failed" && scenario != "reject") throw new ArgumentException("Unknown smoke scenario.");
        Directory.CreateDirectory(workspace);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        foreach (string scenario in scenarios)
        {
            lastBackend = 0;
            lastBackendHandle = IntPtr.Zero;
            string root = Path.Combine(workspace, scenario);
            Directory.CreateDirectory(root);
            Options options = new Options { Package = package, Engine = "fake",
                RunDirectory = Path.Combine(root, "runs"), OutputDirectory = Path.Combine(root, "reports") };
            using (form = new ReceiverForm(options, Path.Combine(root, "reports", scenario == "start-failed" ? "invalid.txt" : "中文记录.zip")))
            {
                form.ShowInTaskbar = false;
                form.Opacity = 0;
                form.Shown += async delegate
                {
                    try { await Check(scenario, root); }
                    catch (Exception exception) { Console.Error.WriteLine(exception); exitCode = 1; }
                    // A test failure must still release the owned session.
                    try { await Evaluate("document.getElementById('reject').click()"); } catch (Exception) { }
                    typeof(ReceiverForm).GetField("closeAuthorized", BindingFlags.Instance | BindingFlags.NonPublic).SetValue(form, true);
                    form.Close();
                };
                Application.Run(form);
                string scratch = (string)typeof(ReceiverForm).GetField("scratch", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form);
                form.CleanupScratch();
                try
                {
                    Require(!Directory.Exists(scratch), "Receiver left its private browser profile after exit.");
                    // Keep the actual kernel object from the live process.
                    // Reopening an exited PID can fail with AccessDenied (or
                    // observe a reused PID), neither proves a live backend.
                    if (lastBackend != 0)
                    {
                        Require(lastBackendHandle != IntPtr.Zero, "Backend exit was not observable through an owned process handle.");
                        Require(WaitForSingleObject(lastBackendHandle, 3000) == 0, "Receiver backend remained after exit.");
                    }
                    cleanupChecks.Add(new { scenario = scenario, backendExited = true, backendPid = lastBackend,
                        backendNeverStarted = lastBackend == 0, observedThroughHandle = lastBackendHandle != IntPtr.Zero,
                        profileRemoved = true, profile = scratch });
                }
                catch (Exception exception) { Console.Error.WriteLine(exception); exitCode = 1; }
                finally
                {
                    if (lastBackendHandle != IntPtr.Zero) { CloseHandle(lastBackendHandle); lastBackendHandle = IntPtr.Zero; }
                }
            }
            if (exitCode != 0) break;
        }
        File.WriteAllText(Path.Combine(workspace, "webview-smoke.json"), json.Serialize(new {
            passed = exitCode == 0, consoleErrors = errors, engine = "fake", modelCalled = false,
            package = package, checks = checks, cleanupChecks = cleanupChecks
        }), new UTF8Encoding(false));
        return exitCode;
    }

    private static void Require(bool value, string message)
    {
        if (!value) throw new InvalidOperationException(message);
    }
    private static async Task<object> Evaluate(string script)
    {
        return json.DeserializeObject(await form.Browser.CoreWebView2.ExecuteScriptAsync(script));
    }
    private static void ObserveBackend()
    {
        int backend = form.BackendPid;
        if (backend == 0 || lastBackendHandle != IntPtr.Zero) return;
        lastBackend = backend;
        lastBackendHandle = OpenProcess(0x00100000, false, backend); // SYNCHRONIZE only
        if (lastBackendHandle == IntPtr.Zero)
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error(), "Cannot observe the owned backend process.");
    }
    private static async Task WaitFor(string expression, int timeout = 60000)
    {
        Stopwatch watch = Stopwatch.StartNew();
        while (watch.ElapsedMilliseconds < timeout)
        {
            ObserveBackend();
            if (Equals(await Evaluate(expression), true)) return;
            // The harness observes production failures without retrying:
            // preview/start have a 180-second preparation budget; other RPCs
            // retain 45 seconds. Only those preparation waits use 195 seconds.
            if (Equals(await Evaluate("(()=>{const e=document.getElementById('consent-error'), n=document.getElementById('notice'); return Boolean((e && !e.hidden && e.textContent.trim()) || (n && !n.hidden && n.textContent.trim()) || document.body.dataset.state === 'failed')})()"), true))
                throw new InvalidOperationException("Receiver displayed a failure while waiting: " + expression
                    + "; state=" + await Evaluate("document.body.dataset.state")
                    + "; consentError=" + await Evaluate("document.getElementById('consent-error').textContent")
                    + "; notice=" + await Evaluate("document.getElementById('notice').textContent"));
            await Task.Delay(35);
        }
        throw new TimeoutException("Receiver UI condition failed: " + expression + "; body=" + await Evaluate("document.body.dataset.state")
            + "; notice=" + await Evaluate("document.getElementById('consent-error').textContent"));
    }
    private static async Task Capture(string path)
    {
        using (FileStream file = File.Create(path))
            await form.Browser.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, file);
    }
    private static async Task Check(string scenario, string root)
    {
        Stopwatch previewWatch = Stopwatch.StartNew();
        await form.Ready;
        form.Browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Runtime.exceptionThrown").DevToolsProtocolEventReceived += delegate(object sender, CoreWebView2DevToolsProtocolEventReceivedEventArgs e)
        { errors++; Console.Error.WriteLine("Runtime.exceptionThrown " + e.ParameterObjectAsJson); };
        form.Browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Runtime.consoleAPICalled").DevToolsProtocolEventReceived += delegate(object sender, CoreWebView2DevToolsProtocolEventReceivedEventArgs e)
        { if (e.ParameterObjectAsJson.Contains("\"type\":\"error\"")) { errors++; Console.Error.WriteLine("Runtime.consoleAPICalled " + e.ParameterObjectAsJson); } };
        form.Browser.CoreWebView2.GetDevToolsProtocolEventReceiver("Log.entryAdded").DevToolsProtocolEventReceived += delegate(object sender, CoreWebView2DevToolsProtocolEventReceivedEventArgs e)
        { if (e.ParameterObjectAsJson.Contains("\"level\":\"error\"")) { errors++; Console.Error.WriteLine("Log.entryAdded " + e.ParameterObjectAsJson); } };
        await form.Browser.CoreWebView2.CallDevToolsProtocolMethodAsync("Runtime.enable", "{}");
        await form.Browser.CoreWebView2.CallDevToolsProtocolMethodAsync("Log.enable", "{}");
        await WaitFor("document.documentElement.dataset.ready === 'true' && !document.getElementById('accept').disabled", 195000);
        long previewElapsedMs = previewWatch.ElapsedMilliseconds;
        int backend = form.BackendPid;
        ObserveBackend();
        Require(backend != 0, "Preview did not use the actual Python backend.");
        string executable;
        using (Process child = Process.GetProcessById(backend)) executable = child.MainModule.FileName;
        Require(!Directory.Exists(Path.Combine(root, "runs")) && !Directory.Exists(Path.Combine(root, "reports")),
            "Preview created an execution scene before consent.");
        Require(Equals(await Evaluate("document.body.dataset.state"), "idle"), "Consent did not show idle.");
        string bounds = (string)await Evaluate("JSON.stringify((()=>{const r=document.querySelector('.consent-card').getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height,viewport:[innerWidth,innerHeight]}})())");
        Dictionary<string, object> geometry = (Dictionary<string, object>)json.DeserializeObject(bounds);
        Require(Convert.ToDouble(geometry["w"]) == 600 && Convert.ToDouble(geometry["h"]) == 320,
            "Consent dimensions changed.");
        if (scenario == "reject")
        {
            await Evaluate("document.getElementById('reject').click()");
            checks.Add(new { scenario = scenario, verifiedPreview = true, noRunOrReport = true, geometry = geometry,
                previewElapsedMs = previewElapsedMs, backendExecutable = executable });
            Console.WriteLine("PASS: consent rejection with no execution scene.");
            return;
        }
        await Capture(Path.Combine(root, "consent-live.png"));
        Stopwatch startWatch = Stopwatch.StartNew();
        await Evaluate("document.getElementById('accept').click()");
        if (scenario == "start-failed")
        {
            await WaitFor("!document.getElementById('consent-error').hidden && !document.getElementById('reject').disabled");
            Require(!(bool)typeof(ReceiverForm).GetField("hasStarted", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form),
                "A rejected start locked the native form in a running state.");
            Require(!Directory.Exists(Path.Combine(root, "runs")), "Invalid report path created an execution scene.");
            checks.Add(new { scenario = scenario, errorDisplayed = true, rejectionStillAvailable = true,
                previewElapsedMs = previewElapsedMs, backendExecutable = executable });
            Console.WriteLine("PASS: failed start keeps consent rejection available.");
            return;
        }
        await WaitFor("document.getElementById('consent').hidden && document.body.dataset.state === 'running'", 195000);
        long startToRunningMs = startWatch.ElapsedMilliseconds;
        if (scenario == "complete")
        {
            await Evaluate("document.getElementById('pause').click()");
            await WaitFor("document.body.dataset.paused === 'true'");
            string rounds = (string)await Evaluate("document.getElementById('rounds').textContent");
            await Task.Delay(250);
            Require(Equals(await Evaluate("document.getElementById('rounds').textContent"), rounds), "Paused UI advanced rounds.");
            await Evaluate("document.getElementById('pause').click()");
        }
        await WaitFor("document.body.dataset.state === 'waiting_user' && !document.getElementById('question').hidden");
        await Capture(Path.Combine(root, "question-live.png"));
        if (scenario == "disconnect")
        {
            using (Process child = Process.GetProcessById(backend)) { child.Kill(); child.WaitForExit(4000); }
            await WaitFor("!document.getElementById('notice').hidden");
            Require((bool)typeof(ReceiverForm).GetField("backendDisconnected", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(form),
                "Native shell did not recognize the lost backend.");
            await Evaluate("document.getElementById('close').click()");
            checks.Add(new { scenario = scenario, disconnectDisplayed = true, closeRequested = true, backendPid = backend,
                previewElapsedMs = previewElapsedMs, startToRunningMs = startToRunningMs, backendExecutable = executable });
            Console.WriteLine("PASS: backend disconnect permits normal window exit.");
            return;
        }
        Require(Equals(await Evaluate("document.querySelectorAll('#question:not([hidden])').length === 1 && document.querySelectorAll('#question button').length === 1"), true),
            "Question offered an extra answer or skip action.");
        await Evaluate("document.getElementById('submit-answer').click()");
        Require(Equals(await Evaluate("(()=>{const hint=document.getElementById('answer-hint').textContent; return hint.trim().length > 0 && hint === window.OneShotReceiverCopy['ask.err_no_answer']})()"), true), "Empty answer was not rejected.");
        if (scenario == "complete")
        {
            await Evaluate("document.getElementById('answer').value='已核对，中文完全一致，继续完成。 😀'; document.getElementById('submit-answer').click()");
            await WaitFor("document.body.dataset.state === 'done' && !document.getElementById('outcome').hidden");
            Require(Equals(await Evaluate("document.getElementById('report-card').hidden"), false), "The completed report was not shown.");
            Require(Equals(await Evaluate("document.getElementById('logs').textContent.includes('中文完全一致')"), false), "Answer was echoed into the UI log.");
            await Capture(Path.Combine(root, "done-live.png"));
        }
        else if (scenario == "emergency")
        {
            SendMessage(form.Handle, 0x0312, new IntPtr(0x4F53), IntPtr.Zero);
            await WaitFor("document.body.dataset.state === 'cancelled' && !document.getElementById('outcome').hidden");
            Require(Equals(await Evaluate("document.getElementById('stop-dialog').hidden"), true), "Emergency stop asked for confirmation.");
        }
        else
        {
            await Evaluate("document.getElementById('stop').click()");
            await WaitFor("!document.getElementById('stop-dialog').hidden");
            await Evaluate("document.getElementById('continue').click()");
            Require(Equals(await Evaluate("document.body.dataset.state"), "waiting_user"), "Dismissing stop confirmation cancelled the session.");
            await Evaluate("document.getElementById('stop').click(); document.getElementById('confirm-stop').click()");
            await WaitFor("document.body.dataset.state === 'cancelled' && !document.getElementById('outcome').hidden");
            await Capture(Path.Combine(root, "cancelled-live.png"));
        }
        Require(File.Exists(Path.Combine(root, "reports", "中文记录.zip")), "Final report ZIP was not saved.");
        Require(errors == 0, "Browser console contained errors.");
        checks.Add(new { scenario = scenario, verifiedPreview = true, backendPid = backend, backendExecutable = executable, geometry = geometry,
            previewElapsedMs = previewElapsedMs, startToRunningMs = startToRunningMs,
            state = await Evaluate("document.body.dataset.state"), report = Path.Combine(root, "reports", "中文记录.zip") });
        Console.WriteLine("PASS: real WebView2 + native bridge + Python core " + scenario + ".");
    }
}
