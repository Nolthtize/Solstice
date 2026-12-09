using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Management;
using System.Net;
using System.Net.Sockets;
using System.Net.WebSockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

// This standalone driver starts the shipped single EXE unchanged. It needs
// only Windows/.NET; CDP talks to the real receiver rather than a test host.
internal static class SingleFileReceiverAcceptance
{
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
    private const string Answer = "已核对，中文完全一致，继续完成。 😀";
    private static string workspace, executable, stage = "arguments";
    private static int startupBudget = 300000, previewBudget = 240000, runBudget = 240000;
    private static readonly List<object> checks = new List<object>();
    private static readonly List<object> progress = new List<object>();
    private static readonly Stopwatch elapsed = Stopwatch.StartNew();
    private static Dictionary<string, object> final = new Dictionary<string, object>();

    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        int exit = 1;
        try { Run(args).GetAwaiter().GetResult(); exit = 0; }
        catch (Exception error)
        {
            final["failure"] = new { stage = stage, type = error.GetType().Name,
                hresult = "0x" + error.HResult.ToString("X8"), message = error.Message,
                interpretation = "Observed failure at the recorded stage; no environment/product attribution inferred from elapsed time alone." };
        }
        finally
        {
            final["passed"] = exit == 0; final["engine"] = "fake";
            final["realModelCalled"] = false; final["desktopToolsCalled"] = false;
            if (!final.ContainsKey("productionExecutableUnmodified")) final["productionExecutableUnmodified"] = false;
            final["checks"] = checks; final["progress"] = progress;
            final["elapsedMs"] = elapsed.ElapsedMilliseconds;
            if (workspace != null)
            {
                Directory.CreateDirectory(workspace);
                File.WriteAllText(Path.Combine(workspace, "singlefile-acceptance.json"), Json.Serialize(final), new UTF8Encoding(false));
            }
            Console.WriteLine(Json.Serialize(new { passed = exit == 0, stage = stage,
                evidence = workspace == null ? null : Path.Combine(workspace, "singlefile-acceptance.json") }));
        }
        return exit;
    }

    private static void Require(bool condition, string message)
    { if (!condition) throw new InvalidOperationException(message); }

    private static void Stage(string next)
    {
        stage = next;
        progress.Add(new { stage = next, elapsedMs = elapsed.ElapsedMilliseconds });
        if (workspace != null) File.WriteAllText(Path.Combine(workspace, "progress.json"), Json.Serialize(progress), new UTF8Encoding(false));
    }

    private static string Digest(string path)
    {
        using (SHA256 hash = SHA256.Create())
        using (FileStream stream = File.OpenRead(path))
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    private static async Task Run(string[] args)
    {
        string source = null, scenarios = "complete,reject";
        for (int i = 0; i < args.Length; i++)
        {
            if (i + 1 == args.Length) throw new ArgumentException("An option value is missing.");
            string option = args[i], value = args[++i];
            if (option == "--exe") source = Path.GetFullPath(value);
            else if (option == "--workspace") workspace = Path.GetFullPath(value);
            else if (option == "--scenarios") scenarios = value;
            else if (option == "--startup-ms") startupBudget = Int32.Parse(value);
            else if (option == "--preview-ms") previewBudget = Int32.Parse(value);
            else if (option == "--run-ms") runBudget = Int32.Parse(value);
            else throw new ArgumentException("Unknown option: " + option);
        }
        Require(source != null && File.Exists(source) && workspace != null, "--exe and --workspace are required.");
        Require(!File.Exists(Path.Combine(workspace, "singlefile-acceptance.json")), "Use a fresh acceptance workspace.");
        Require(startupBudget > 0 && previewBudget > 0 && runBudget > 0, "Stage budgets must be positive.");
        final["budgetsMs"] = new { startup = startupBudget, preview = previewBudget, run = runBudget };
        Directory.CreateDirectory(workspace);
        Stage("copy-single-executable");
        string application = Path.Combine(workspace, "application");
        Directory.CreateDirectory(application);
        executable = Path.Combine(application, "OneShot-task.exe");
        Require(!File.Exists(executable), "The isolated application already exists.");
        File.Copy(source, executable, false);
        string sourceHash = Digest(source);
        Require(Digest(executable) == sourceHash && Directory.GetFiles(application).Length == 1,
            "The isolated product must be the exact single production EXE.");
        final["sourceSha256"] = sourceHash; final["singleFileBytes"] = new FileInfo(executable).Length;
        final["initialApplicationFileCount"] = 1;
        final["systemRuntimeAbsenceIndependentlyChecked"] = false;
        foreach (string scenario in scenarios.Split(','))
        {
            Require(scenario == "complete" || scenario == "reject" || scenario == "default-output", "Unknown scenario.");
            await Scenario(scenario);
        }
        Require(Digest(executable) == sourceHash && Digest(source) == sourceHash, "The production EXE changed during acceptance.");
        final["productionExecutableUnmodified"] = true;
        Stage("complete");
    }

    private static async Task Scenario(string scenario)
    {
        string root = Path.Combine(workspace, scenario);
        Require(!Directory.Exists(root), "Use a fresh scenario directory.");
        Directory.CreateDirectory(root);
        string temporary = Path.Combine(root, "temporary");
        Directory.CreateDirectory(temporary);
        string runs = Path.Combine(root, "runs"), reports = Path.Combine(root, "reports");
        int port;
        TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start(); port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop();
        ProcessStartInfo start = new ProcessStartInfo(executable);
        start.Arguments = "--engine fake --run-dir " + Quote(runs);
        if (scenario != "default-output") start.Arguments += " --output-dir " + Quote(reports);
        start.WorkingDirectory = Path.GetDirectoryName(executable);
        start.UseShellExecute = false;
        start.EnvironmentVariables["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] =
            "--remote-debugging-port=" + port + " --remote-debugging-address=127.0.0.1";
        start.EnvironmentVariables.Remove("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER");
        start.EnvironmentVariables.Remove("WEBVIEW2_USER_DATA_FOLDER");
        start.EnvironmentVariables["TEMP"] = temporary; start.EnvironmentVariables["TMP"] = temporary;
        Stage(scenario + ":launch-production-exe");
        DateTime launchedAt = DateTime.UtcNow;
        using (Process product = Process.Start(start))
        using (OwnedJob job = new OwnedJob(product))
        {
            Cdp cdp = null;
            List<ObservedProcess> observed = new List<ObservedProcess>();
            string owned = null, browserExecutable = null;
            Dictionary<string, object> check = new Dictionary<string, object>();
            check["scenario"] = scenario; check["passed"] = false;
            checks.Add(check);
            try
            {
                Stopwatch startup = Stopwatch.StartNew();
                Uri target = await WaitForTarget(port, product, startupBudget);
                Stage(scenario + ":connect-real-receiver-cdp");
                cdp = new Cdp(); await cdp.Connect(target);
                await cdp.Command("Runtime.enable", new { });
                await cdp.Command("Log.enable", new { });
                await cdp.Command("Page.enable", new { });
                List<ProcessInfo> processes = SnapshotProcesses();
                HashSet<int> descendants = Descendants(processes, product.Id);
                ProcessInfo browser = null;
                foreach (ProcessInfo item in processes)
                {
                    if (!descendants.Contains(item.Id)) continue;
                    if (item.Name.Equals("msedgewebview2.exe", StringComparison.OrdinalIgnoreCase) &&
                        item.CommandLine != null && item.CommandLine.Contains("--remote-debugging-port=" + port) &&
                        !item.CommandLine.Contains("--type=")) browser = item;
                }
                ObserveProcesses(processes, descendants, observed);
                Require(browser != null, "No browser broker owned by the launched production EXE was found.");
                using (Process process = Process.GetProcessById(browser.Id)) browserExecutable = process.MainModule.FileName;
                string webview = Path.GetDirectoryName(browserExecutable);
                Require(Path.GetFileName(browserExecutable).Equals("msedgewebview2.exe", StringComparison.OrdinalIgnoreCase) &&
                    Path.GetFileName(webview).Equals("webview2", StringComparison.OrdinalIgnoreCase) &&
                    Path.GetFileName(Path.GetDirectoryName(webview)).Equals("runtime", StringComparison.OrdinalIgnoreCase),
                    "The actual browser executable did not come from the bundled runtime/webview2.");
                string package = Path.GetDirectoryName(Path.GetDirectoryName(webview));
                owned = Path.GetDirectoryName(package);
                string token = File.ReadAllText(Path.Combine(owned, ".owned"));
                Require(token.Length == 32 && Path.GetFileName(owned) == "os-sfx-" + token,
                    "The browser runtime was not inside this launcher's owned extraction.");
                check["actualBrowserExecutable"] = browserExecutable;
                check["ownedExtraction"] = owned; check["actualBrowserFromOwnedRuntime"] = true;
                check["browserDescendsFromProductionLauncher"] = true;
                check["startupToCdpMs"] = startup.ElapsedMilliseconds;
                Stage(scenario + ":wait-for-verified-consent");
                await WaitFor(cdp, product,
                    "document.documentElement.dataset.ready==='true'&&!document.getElementById('accept').disabled", previewBudget);
                Require(Equals(await cdp.Evaluate("document.body.dataset.state==='idle'&&document.body.dataset.engine==='fake'&&!document.getElementById('consent').hidden"), true),
                    "The actual application did not show verified idle consent with FakeEngine explicitly selected.");
                Require(!Directory.Exists(runs) && !Directory.Exists(reports), "Preview created an execution scene or report before consent.");
                ObserveProcesses(SnapshotProcesses(), product.Id, observed);
                bool backendObserved = false;
                foreach (ObservedProcess child in observed) if (child.Name.Equals("OneShotReceiverBackend.exe", StringComparison.OrdinalIgnoreCase)) backendObserved = true;
                Require(backendObserved, "The consent preview did not use the production frozen backend.");
                check["verifiedIdleConsent"] = true; check["noExecutionBeforeConsent"] = true;
                check["productionFrozenBackendObserved"] = true;
                await Capture(cdp, Path.Combine(root, "consent.png"));
                if (scenario == "reject")
                {
                    Stage(scenario + ":reject");
                    await cdp.Evaluate("setTimeout(()=>document.getElementById('reject').click(),100);true");
                    await WaitExit(product, 60000);
                    Require(!Directory.Exists(runs) && !Directory.Exists(reports), "Rejection left execution/report directories.");
                    check["noRunOrReportOnReject"] = true;
                }
                else
                {
                    Stage(scenario + ":accept-without-native-picker");
                    await cdp.Evaluate("document.getElementById('accept').click();true");
                    await WaitFor(cdp, product,
                        "document.getElementById('consent').hidden&&document.body.dataset.state==='waiting_user'&&!document.getElementById('question').hidden", runBudget);
                    ObserveProcesses(SnapshotProcesses(), product.Id, observed);
                    check["consentToQuestionWithoutPicker"] = true;
                    Require(Equals(await cdp.Evaluate("document.querySelectorAll('#question:not([hidden])').length===1&&document.querySelectorAll('#question button').length===1"), true),
                        "The receiver offered extra question options or a skip action.");
                    await Capture(cdp, Path.Combine(root, "question.png"));
                    Stage(scenario + ":answer-chinese-emoji");
                    await cdp.Evaluate("document.getElementById('answer').value=" + Json.Serialize(Answer) + ";document.getElementById('submit-answer').click();true");
                    await WaitFor(cdp, product,
                        "document.body.dataset.state==='done'&&!document.getElementById('outcome').hidden&&!document.getElementById('report-card').hidden", runBudget);
                    Require(Equals(await cdp.Evaluate("document.getElementById('report-error').hidden"), true), "The receiver displayed a report error.");
                    string report = Convert.ToString(await cdp.Evaluate("document.getElementById('report-path').textContent"));
                    Require(File.Exists(report), "The report shown by the real UI does not exist.");
                    string expected = scenario == "default-output" ? Path.GetDirectoryName(executable) : reports;
                    Require(String.Equals(Path.GetDirectoryName(Path.GetFullPath(report)), expected, StringComparison.OrdinalIgnoreCase),
                        "The report did not use the expected automatic location outside the owned extraction.");
                    Require(!Path.GetFullPath(report).StartsWith(owned + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase),
                        "The report was saved inside the disposable extraction.");
                    AuditReport(report, check);
                    check["reportPath"] = report; check["reportBytes"] = new FileInfo(report).Length;
                    check["defaultOutputTested"] = scenario == "default-output";
                    await Capture(cdp, Path.Combine(root, "done.png"));
                    await cdp.Evaluate("setTimeout(()=>document.getElementById('finish').click(),100);true");
                    Stage(scenario + ":wait-for-product-exit");
                    await WaitExit(product, 60000);
                }
                Require(product.ExitCode == 0, "The production launcher exited unsuccessfully.");
                Require(!Directory.Exists(owned), "The production launcher left its owned extraction after exit.");
                if (scenario != "reject")
                {
                    string install = Convert.ToString(check["installDirectory"]);
                    Require(!Directory.Exists(install), "The installed task directory remained after the backend exited.");
                    check["installRemovedAfterExit"] = true;
                }
                foreach (ObservedProcess child in observed) Require(child.WaitForExit(5000), "An observed owned child remained after exit.");
                Require(Directory.GetFileSystemEntries(temporary).Length == 0, "The isolated TEMP contains residual product files.");
                Require(cdp.Errors == 0, "The real browser reported console/runtime errors.");
                check["consoleErrors"] = cdp.Errors; check["launcherExitCode"] = product.ExitCode;
                check["ownedExtractionRemoved"] = true; check["observedChildrenExited"] = true;
                check["isolatedTempEmpty"] = true; check["passed"] = true;
                Stage(scenario + ":passed");
            }
            catch
            {
                // Collect before closing the owned Job destroys the failed scene.
                // Restrict this to the test launcher, its descendants and TEMP;
                // command lines and unrelated desktop windows are never recorded.
                CollectFailureDiagnostics(product, temporary, root, launchedAt, check);
                throw;
            }
            finally
            {
                if (cdp != null) cdp.Dispose();
                foreach (ObservedProcess child in observed) child.Dispose();
                // This job owns only this test's launcher tree. Closing it also
                // contains an interrupted/failed test; it never targets host apps.
            }
        }
    }

    private static void CollectFailureDiagnostics(Process product, string temporary, string root,
        DateTime launchedAt, Dictionary<string, object> check)
    {
        try
        {
            List<ProcessInfo> processes = SnapshotProcesses();
            HashSet<int> owned = Descendants(processes, product.Id);
            List<object> children = new List<object>();
            foreach (ProcessInfo item in processes)
                if (owned.Contains(item.Id)) children.Add(new { id = item.Id, parent = item.Parent, name = item.Name });
            List<object> windows = new List<object>();
            EnumWindows(delegate(IntPtr window, IntPtr unused)
            {
                uint pid; GetWindowThreadProcessId(window, out pid);
                if (owned.Contains((int)pid) && IsWindowVisible(window))
                {
                    StringBuilder title = new StringBuilder(256), kind = new StringBuilder(64);
                    GetWindowText(window, title, title.Capacity); GetClassName(window, kind, kind.Capacity);
                    windows.Add(new { process = pid, title = title.ToString(), windowClass = kind.ToString() });
                }
                return true;
            }, IntPtr.Zero);
            List<object> extractions = new List<object>();
            foreach (string directory in Directory.GetDirectories(temporary, "os-sfx-*"))
            {
                List<object> files = new List<object>();
                foreach (string relative in new [] { ".owned", "OneShot/OneShot.exe", "OneShot/ui/index.html",
                    "OneShot/runtime/OneShotReceiverBackend.exe", "OneShot/runtime/webview2/msedgewebview2.exe" })
                {
                    string path = Path.Combine(directory, relative.Replace('/', Path.DirectorySeparatorChar));
                    FileInfo item = new FileInfo(path);
                    files.Add(new { path = relative, exists = item.Exists, bytes = item.Exists ? item.Length : 0 });
                }
                extractions.Add(new { directory = Path.GetFileName(directory), files = files });
            }
            List<string> savedLogs = new List<string>();
            int sequence = 0;
            foreach (string path in new [] { Path.Combine(Path.GetDirectoryName(executable), "OneShot-launch-error.txt"),
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "OneShot", "logs", "launcher-error.txt") })
            {
                if (!File.Exists(path) || File.GetLastWriteTimeUtc(path) < launchedAt) continue;
                string name = "launcher-error-" + (++sequence) + ".txt";
                using (StreamReader reader = File.OpenText(path))
                {
                    char[] buffer = new char[16384]; int count = reader.Read(buffer, 0, buffer.Length);
                    File.WriteAllText(Path.Combine(root, name), new string(buffer, 0, count), new UTF8Encoding(false));
                }
                savedLogs.Add(name);
            }
            object diagnostics = new { stage = stage, launcherExited = product.HasExited,
                processes = children, windows = windows, extractions = extractions, launcherLogs = savedLogs };
            check["failureDiagnostics"] = diagnostics;
            File.WriteAllText(Path.Combine(root, "failure-diagnostics.json"), Json.Serialize(diagnostics), new UTF8Encoding(false));
        }
        catch (Exception error) { check["diagnosticCollectionError"] = error.GetType().Name; }
    }

    private static async Task<Uri> WaitForTarget(int port, Process product, int milliseconds)
    {
        Stopwatch wait = Stopwatch.StartNew();
        while (wait.ElapsedMilliseconds < milliseconds)
        {
            if (product.HasExited)
            {
                string code;
                try { code = product.ExitCode.ToString(); }
                catch (InvalidOperationException) { code = "unavailable"; }
                throw new InvalidOperationException("The production EXE exited before the receiver debug target appeared; exitCode=" + code);
            }
            CheckNoNativeDialog(product.Id);
            try
            {
                HttpWebRequest request = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + port + "/json/list");
                request.Proxy = null; request.Timeout = request.ReadWriteTimeout = 1500;
                using (WebResponse response = request.GetResponse())
                using (StreamReader reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                {
                    foreach (Dictionary<string, object> page in (object[])Json.DeserializeObject(reader.ReadToEnd()))
                    {
                        object address, socket;
                        if (page.TryGetValue("url", out address) && Convert.ToString(address).StartsWith("https://receiver.local/", StringComparison.Ordinal) &&
                            page.TryGetValue("webSocketDebuggerUrl", out socket))
                        {
                            Uri uri = new Uri(Convert.ToString(socket));
                            Require(uri.IsLoopback && uri.Port == port && uri.Scheme == "ws", "CDP returned an unexpected endpoint.");
                            return uri;
                        }
                    }
                }
            }
            catch (WebException) { }
            await Task.Delay(200);
        }
        throw new TimeoutException("The startup stage exceeded its explicit budget without a receiver CDP target.");
    }

    private static async Task WaitFor(Cdp cdp, Process product, string expression, int milliseconds)
    {
        Stopwatch wait = Stopwatch.StartNew();
        while (wait.ElapsedMilliseconds < milliseconds)
        {
            Require(!product.HasExited, "The production launcher exited while waiting for the actual UI.");
            CheckNoNativeDialog(product.Id);
            if (Equals(await cdp.Evaluate(expression), true)) return;
            if (Equals(await cdp.Evaluate("document.body.dataset.state==='failed'||(!document.getElementById('consent-error').hidden&&document.getElementById('consent-error').textContent.trim().length>0)"), true))
                throw new InvalidOperationException("The real receiver displayed a failure at the recorded stage.");
            await Task.Delay(150);
        }
        throw new TimeoutException("The recorded UI stage exceeded its explicit budget.");
    }

    private static async Task WaitExit(Process process, int milliseconds)
    {
        Stopwatch wait = Stopwatch.StartNew();
        while (!process.HasExited && wait.ElapsedMilliseconds < milliseconds) await Task.Delay(100);
        Require(process.HasExited, "The production launcher did not exit within its explicit shutdown budget.");
    }

    private static async Task Capture(Cdp cdp, string file)
    {
        Dictionary<string, object> result = await cdp.Command("Page.captureScreenshot", new { format = "png", fromSurface = true });
        File.WriteAllBytes(file, Convert.FromBase64String(Convert.ToString(result["data"])));
    }

    private static string ReadEntry(ZipArchive archive, string name)
    {
        ZipArchiveEntry entry = archive.GetEntry(name);
        Require(entry != null, "A required report entry is missing: " + name);
        using (StreamReader reader = new StreamReader(entry.Open(), new UTF8Encoding(false, true))) return reader.ReadToEnd();
    }

    private static void AuditReport(string path, Dictionary<string, object> check)
    {
        using (FileStream stream = File.OpenRead(path))
        using (ZipArchive archive = new ZipArchive(stream, ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in archive.Entries)
                using (Stream input = entry.Open()) { byte[] buffer = new byte[65536]; while (input.Read(buffer, 0, buffer.Length) != 0) { } }
            Dictionary<string, object> session = (Dictionary<string, object>)Json.DeserializeObject(ReadEntry(archive, "data/session.json"));
            Dictionary<string, object> evidence = (Dictionary<string, object>)Json.DeserializeObject(ReadEntry(archive, "data/evidence.json"));
            Require(Convert.ToString(session["state"]) == "done" && Convert.ToString(session["reason"]) == "COMPLETED" && Convert.ToInt32(session["rounds"]) == 4,
                "The actual report did not record done/COMPLETED at four rounds.");
            Require(Convert.ToString(evidence["engine"]) == "fake" && Equals(evidence["simulated"], true) && Convert.ToInt32(evidence["rounds"]) == 4,
                "The report is not a consistent, explicitly simulated FakeEngine result.");
            bool answerFound = false;
            foreach (string line in ReadEntry(archive, "data/session.jsonl").Split('\n'))
            {
                if (String.IsNullOrWhiteSpace(line)) continue;
                Dictionary<string, object> item = (Dictionary<string, object>)Json.DeserializeObject(line);
                if (Convert.ToString(item["kind"]) == "answer")
                    answerFound |= Convert.ToString(((Dictionary<string, object>)item["data"])["text"]) == Answer;
            }
            Require(answerFound, "The report did not preserve the submitted Chinese/emoji answer exactly.");
            Dictionary<string, object> cleanup = (Dictionary<string, object>)session["cleanup"];
            string work = Convert.ToString(cleanup["workDirectory"]), install = Convert.ToString(cleanup["installDirectory"]);
            Require(!Directory.Exists(work), "Completed work directory remained.");
            ReadEntry(archive, "index.html"); ReadEntry(archive, "summary.md"); ReadEntry(archive, "data/actions.json"); ReadEntry(archive, "task.pack");
            check["state"] = "done"; check["reason"] = "COMPLETED"; check["rounds"] = 4;
            check["chineseEmojiAnswerExact"] = true; check["reportZipEntries"] = archive.Entries.Count;
            check["reportEngine"] = "fake"; check["simulated"] = true;
            check["workRemoved"] = true; check["installDirectory"] = install;
            check["installRemovalDeferredUntilProcessExit"] = true;
        }
    }

    private sealed class Cdp : IDisposable
    {
        private readonly ClientWebSocket socket = new ClientWebSocket();
        private int sequence;
        internal int Errors;
        internal async Task Connect(Uri uri)
        {
            socket.Options.Proxy = null;
            using (CancellationTokenSource cancel = new CancellationTokenSource(15000)) await socket.ConnectAsync(uri, cancel.Token);
        }
        internal async Task<Dictionary<string, object>> Command(string method, object parameters)
        {
            int id = ++sequence;
            byte[] message = Encoding.UTF8.GetBytes(Json.Serialize(new { id = id, method = method, @params = parameters }));
            using (CancellationTokenSource cancel = new CancellationTokenSource(30000))
            {
                await socket.SendAsync(new ArraySegment<byte>(message), WebSocketMessageType.Text, true, cancel.Token);
                while (true)
                {
                    using (MemoryStream buffer = new MemoryStream())
                    {
                        byte[] part = new byte[65536];
                        WebSocketReceiveResult received;
                        do
                        {
                            received = await socket.ReceiveAsync(new ArraySegment<byte>(part), cancel.Token);
                            if (received.MessageType == WebSocketMessageType.Close) throw new IOException("The receiver CDP socket closed unexpectedly.");
                            buffer.Write(part, 0, received.Count);
                            Require(buffer.Length <= 32 * 1024 * 1024, "The CDP response exceeded the driver bound.");
                        } while (!received.EndOfMessage);
                        Dictionary<string, object> response = (Dictionary<string, object>)Json.DeserializeObject(Encoding.UTF8.GetString(buffer.ToArray()));
                        object receivedId;
                        if (response.TryGetValue("id", out receivedId) && Convert.ToInt32(receivedId) == id)
                        {
                            Require(!response.ContainsKey("error"), "The CDP command failed: " + method);
                            return (Dictionary<string, object>)response["result"];
                        }
                        CountError(response);
                    }
                }
            }
        }
        internal async Task<object> Evaluate(string expression)
        {
            Dictionary<string, object> response = await Command("Runtime.evaluate", new { expression = expression, returnByValue = true, awaitPromise = true });
            Require(!response.ContainsKey("exceptionDetails"), "A driver DOM expression failed.");
            Dictionary<string, object> result = (Dictionary<string, object>)response["result"];
            object value; return result.TryGetValue("value", out value) ? value : null;
        }
        private void CountError(Dictionary<string, object> response)
        {
            object name, value;
            if (!response.TryGetValue("method", out name)) return;
            if (Convert.ToString(name) == "Runtime.exceptionThrown") { Errors++; return; }
            if (!response.TryGetValue("params", out value)) return;
            Dictionary<string, object> parameters = (Dictionary<string, object>)value;
            if (Convert.ToString(name) == "Runtime.consoleAPICalled" && parameters.TryGetValue("type", out value) && Convert.ToString(value) == "error") Errors++;
            if (Convert.ToString(name) == "Log.entryAdded" && parameters.TryGetValue("entry", out value))
            {
                Dictionary<string, object> entry = (Dictionary<string, object>)value;
                if (entry.TryGetValue("level", out value) && Convert.ToString(value) == "error") Errors++;
            }
        }
        public void Dispose() { socket.Dispose(); }
    }

    private sealed class ProcessInfo
    { internal int Id, Parent; internal string Name, CommandLine; }

    private sealed class ObservedProcess : IDisposable
    {
        internal readonly int Id;
        internal readonly string Name;
        private IntPtr handle;
        [DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr OpenProcess(uint access, bool inherit, int id);
        [DllImport("kernel32.dll")] private static extern uint WaitForSingleObject(IntPtr value, uint milliseconds);
        [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr value);
        internal ObservedProcess(ProcessInfo process)
        {
            Id = process.Id; Name = process.Name;
            // SYNCHRONIZE only: renderer AppContainers do not need to grant
            // the driver's account PROCESS_ALL_ACCESS to prove their exit.
            handle = OpenProcess(0x00100000, false, Id);
            if (handle == IntPtr.Zero)
            {
                int error = Marshal.GetLastWin32Error();
                if (error != 87 && error != 1168) throw new System.ComponentModel.Win32Exception(error, "Cannot observe an owned product process.");
            }
        }
        internal bool WaitForExit(int milliseconds) { return handle == IntPtr.Zero || WaitForSingleObject(handle, (uint)milliseconds) == 0; }
        public void Dispose() { if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; } }
    }

    private static void ObserveProcesses(List<ProcessInfo> processes, int root, List<ObservedProcess> observed)
    { ObserveProcesses(processes, Descendants(processes, root), observed); }

    private static void ObserveProcesses(List<ProcessInfo> processes, HashSet<int> descendants, List<ObservedProcess> observed)
    {
        HashSet<int> seen = new HashSet<int>();
        foreach (ObservedProcess child in observed) seen.Add(child.Id);
        foreach (ProcessInfo process in processes)
            if (descendants.Contains(process.Id) && seen.Add(process.Id))
            {
                Require(!process.Name.Equals("OneShotWindowsUseWorker.exe", StringComparison.OrdinalIgnoreCase) &&
                    !process.Name.Equals("node.exe", StringComparison.OrdinalIgnoreCase) && !process.Name.Equals("notepad.exe", StringComparison.OrdinalIgnoreCase),
                    "The FakeEngine acceptance launched a real engine or desktop tool process.");
                observed.Add(new ObservedProcess(process));
            }
    }

    private static List<ProcessInfo> SnapshotProcesses()
    {
        List<ProcessInfo> values = new List<ProcessInfo>();
        using (ManagementObjectSearcher search = new ManagementObjectSearcher("SELECT ProcessId,ParentProcessId,Name,CommandLine FROM Win32_Process"))
        using (ManagementObjectCollection results = search.Get())
            foreach (ManagementObject value in results)
                using (value) values.Add(new ProcessInfo { Id = Convert.ToInt32(value["ProcessId"]), Parent = Convert.ToInt32(value["ParentProcessId"]),
                    Name = Convert.ToString(value["Name"]), CommandLine = Convert.ToString(value["CommandLine"]) });
        return values;
    }

    private static HashSet<int> Descendants(List<ProcessInfo> values, int root)
    {
        HashSet<int> found = new HashSet<int> { root };
        bool changed;
        do { changed = false; foreach (ProcessInfo value in values) if (found.Contains(value.Parent) && found.Add(value.Id)) changed = true; } while (changed);
        return found;
    }

    private delegate bool WindowCallback(IntPtr handle, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr data);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr handle, StringBuilder name, int length);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr handle, StringBuilder text, int length);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, WindowCallback callback, IntPtr data);

    private static void CheckNoNativeDialog(int root)
    {
        if (dialogRoot != root || elapsed.ElapsedMilliseconds - dialogSnapshotAt >= 1000)
        {
            dialogProcesses = Descendants(SnapshotProcesses(), root);
            dialogSnapshotAt = elapsed.ElapsedMilliseconds; dialogRoot = root;
        }
        HashSet<int> owned = dialogProcesses;
        bool found = false;
        List<string> dialogText = new List<string>();
        EnumWindows(delegate(IntPtr window, IntPtr unused)
        {
            uint process; GetWindowThreadProcessId(window, out process);
            if (owned.Contains((int)process) && IsWindowVisible(window))
            {
                StringBuilder name = new StringBuilder(64); GetClassName(window, name, name.Capacity);
                if (name.ToString() == "#32770")
                {
                    found = true;
                    StringBuilder title = new StringBuilder(1024); GetWindowText(window, title, title.Capacity);
                    if (title.Length > 0) dialogText.Add(title.ToString());
                    EnumChildWindows(window, delegate(IntPtr child, IntPtr state)
                    {
                        StringBuilder text = new StringBuilder(4096); GetWindowText(child, text, text.Capacity);
                        if (text.Length > 0) dialogText.Add(text.ToString());
                        return true;
                    }, IntPtr.Zero);
                }
            }
            return true;
        }, IntPtr.Zero);
        Require(!found, "The production program displayed an unexpected native dialog: " + String.Join(" | ", dialogText));
    }

    private static int dialogRoot;
    private static long dialogSnapshotAt;
    private static HashSet<int> dialogProcesses;

    private static string Quote(string value) { return "\"" + value.Replace("\"", "\\\"") + "\""; }

    private sealed class OwnedJob : IDisposable
    {
        private IntPtr handle;
        [StructLayout(LayoutKind.Sequential)] private struct Basic { internal long PerProcess, PerJob; internal uint Flags; internal UIntPtr Minimum, Maximum; internal uint Active; internal UIntPtr Affinity; internal uint Priority, Scheduling; }
        [StructLayout(LayoutKind.Sequential)] private struct Io { internal ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes; }
        [StructLayout(LayoutKind.Sequential)] private struct Extended { internal Basic Basic; internal Io Io; internal UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory; }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr job, int type, IntPtr info, uint size);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr value);
        internal OwnedJob(Process process)
        {
            handle = CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            Extended information = new Extended(); information.Basic.Flags = 0x3000;
            int size = Marshal.SizeOf(information); IntPtr pointer = Marshal.AllocHGlobal(size);
            try
            {
                Marshal.StructureToPtr(information, pointer, false);
                if (!SetInformationJobObject(handle, 9, pointer, (uint)size) || !AssignProcessToJobObject(handle, process.Handle))
                    throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            }
            catch
            {
                Dispose();
                try { if (!process.HasExited) { process.Kill(); process.WaitForExit(5000); } } catch (InvalidOperationException) { }
                throw;
            }
            finally { Marshal.FreeHGlobal(pointer); }
        }
        public void Dispose() { if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; } }
    }
}
