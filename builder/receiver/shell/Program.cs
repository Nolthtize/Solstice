using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: TargetFramework(".NETFramework,Version=v4.8")]

namespace OneShot.Receiver
{
    internal sealed class Options
    {
        internal string Package, RunDirectory, OutputDirectory;
        internal string Engine = "auto";
        internal static Options Parse(string[] args)
        {
            Options result = new Options();
            for (int i = 0; i < args.Length; i++)
            {
                if (i + 1 >= args.Length) throw new ArgumentException("Incomplete argument: " + args[i]);
                string name = args[i], value = args[++i];
                if (name == "--package") result.Package = Path.GetFullPath(value);
                else if (name == "--engine") result.Engine = value;
                else if (name == "--run-dir") result.RunDirectory = Path.GetFullPath(value);
                else if (name == "--output-dir") result.OutputDirectory = Path.GetFullPath(value);
                else throw new ArgumentException("Unknown argument: " + name);
            }
            if (result.Engine != "auto" && result.Engine != "fake" && result.Engine != "windows-use" && result.Engine != "dsh")
                throw new ArgumentException("Unknown engine.");
            if (result.Package == null && File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "config", "task.pack.json")))
                result.Package = AppDomain.CurrentDomain.BaseDirectory;
            return result;
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            ReceiverForm form = null;
            try
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Options options = Options.Parse(args);
                if (options.Package == null)
                {
                    using (OpenFileDialog picker = new OpenFileDialog())
                    {
                        picker.Title = "打开 OneShot 任务包";
                        picker.Filter = "OneShot 任务包 (*.zip)|*.zip";
                        picker.CheckFileExists = true;
                        if (picker.ShowDialog() != DialogResult.OK) return;
                        options.Package = picker.FileName;
                    }
                }
                using (form = new ReceiverForm(options)) Application.Run(form);
            }
            catch (Exception exception)
            {
                MessageBox.Show(Failure("Application startup", exception), "OneShot", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Environment.ExitCode = 1;
            }
            finally
            {
                if (form != null) form.CleanupScratch();
            }
            Environment.Exit(Environment.ExitCode);
        }
        internal static string Failure(string step, Exception exception)
        {
            // Display diagnostics in memory only; no requests, keys or disk log.
            return "Step: " + step + "\nException: " + exception.GetType().FullName
                + "\nHRESULT: 0x" + exception.HResult.ToString("X8") + "\nMessage: " + exception.Message;
        }
    }

    internal sealed class ReceiverForm : Form
    {
        private readonly Options options;
        private readonly WebView2 webView = new WebView2();
        private readonly BackendBridge backend = new BackendBridge();
        private readonly string projectRoot;
        private string scratch, reportPath, reportDiagnostics, chosenReport, taskId;
        private CoreWebView2Environment environment;
        private bool ready, closing, shutdownComplete, closeAuthorized, hasStarted, terminal, hotkeyRegistered, backendDisconnected;
        private int browserProcessId;
        private bool handlingStart;
        private string browserExecutableFolder, browserProcessExecutablePath;
        private readonly TaskCompletionSource<bool> readyCompletion = new TaskCompletionSource<bool>();
        internal WebView2 Browser { get { return webView; } }
        internal Task Ready { get { return readyCompletion.Task; } }
        internal int BackendPid { get { return backend.ProcessId; } }
        internal string BrowserExecutableFolder { get { return browserExecutableFolder; } }
        internal string BrowserProcessExecutablePath { get { return browserProcessExecutablePath; } }
        internal string ChosenReportPath { get { return chosenReport; } }
        private const int HotKeyId = 0x4F53;
        private static readonly HashSet<string> BackendMethods = new HashSet<string> {
            "preview", "start", "answer", "pause", "resume", "cancel", "status", "shutdown" };

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool RegisterHotKey(IntPtr window, int id, uint modifiers, uint key);
        [DllImport("user32.dll")]
        private static extern bool UnregisterHotKey(IntPtr window, int id);
        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();
        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr window, uint message, IntPtr wparam, IntPtr lparam);
        [DllImport("gdi32.dll")]
        private static extern IntPtr CreateRoundRectRgn(int left, int top, int right, int bottom, int ellipseWidth, int ellipseHeight);
        [DllImport("gdi32.dll")]
        private static extern bool DeleteObject(IntPtr value);

        internal ReceiverForm(Options options, string reportPathOverride = null)
        {
            this.options = options;
            // An internal constructor seam lets the same-assembly integration
            // harness select its report. Production chooses a unique writable
            // default without asking the recipient to configure the session.
            chosenReport = reportPathOverride;
            projectRoot = FindProject();
            Text = "OneShot";
            AutoScaleDimensions = new SizeF(96, 96);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(856, 700);
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.White;
            webView.Dock = DockStyle.Fill;
            Controls.Add(webView);
            backend.EventReceived += ReceiveBackendEvent;
            backend.Disconnected += delegate
            {
                OnUi(delegate { backendDisconnected = true; Post(new { @event = "disconnected", data = new { code = "E_IO" } }); });
            };
        }

        private static string FindProject()
        {
            for (DirectoryInfo path = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory); path != null; path = path.Parent)
                if (File.Exists(Path.Combine(path.FullName, "builder", "executor", "session.py"))) return path.FullName;
            return null;
        }
        private static bool IsTrusted(string value)
        {
            Uri uri;
            return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == "https" &&
                uri.Host == "receiver.local" && uri.Port == 443 && uri.UserInfo.Length == 0;
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            Rectangle work = Screen.FromHandle(Handle).WorkingArea;
            MaximizedBounds = work;
            double dpi = DeviceDpi / 96.0;
            double fit = Math.Min(1.0, Math.Min(work.Width * .9 / (856 * dpi), work.Height * .9 / (700 * dpi)));
            Size initial = new Size((int)Math.Round(856 * dpi * fit), (int)Math.Round(700 * dpi * fit));
            StartPosition = FormStartPosition.Manual;
            Bounds = new Rectangle(work.Left + (work.Width - initial.Width) / 2,
                work.Top + (work.Height - initial.Height) / 2, initial.Width, initial.Height);
            UpdateRegion();
        }

        protected override async void OnShown(EventArgs e)
        {
            base.OnShown(e);
            string ui = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "ui");
            if (!File.Exists(Path.Combine(ui, "index.html"))) ui = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "..", "..", "ui"));
            if (!Step("Locate receiver UI", delegate
            {
                if (!File.Exists(Path.Combine(ui, "index.html"))) throw new FileNotFoundException("Missing receiver ui/index.html.");
                scratch = CreateScratch();
            })) return;
            if (!await StepAsync("CoreWebView2Environment.CreateAsync", async delegate
            {
                browserExecutableFolder = SelectBrowserExecutableFolder(AppDomain.CurrentDomain.BaseDirectory);
                Debug.WriteLine(browserExecutableFolder == null
                    ? "WebView2 development fallback: installed system runtime."
                    : "WebView2 bundled runtime: " + browserExecutableFolder);
                environment = await CoreWebView2Environment.CreateAsync(browserExecutableFolder, Path.Combine(scratch, "profile"), null);
            })) return;
            if (!await StepAsync("WebView2.EnsureCoreWebView2Async", delegate { return webView.EnsureCoreWebView2Async(environment); })) return;
            if (!Step("Verify CoreWebView2", delegate
            {
                if (webView.CoreWebView2 == null) throw new InvalidOperationException("CoreWebView2 is null after EnsureCoreWebView2Async.");
                if (String.IsNullOrEmpty(environment.BrowserVersionString)) throw new InvalidOperationException("BrowserVersion is unavailable.");
                browserProcessId = (int)webView.CoreWebView2.BrowserProcessId;
                using (Process browserProcess = Process.GetProcessById(browserProcessId))
                    browserProcessExecutablePath = browserProcess.MainModule.FileName;
                if (browserExecutableFolder != null && !String.Equals(Path.GetFullPath(browserProcessExecutablePath),
                    Path.Combine(browserExecutableFolder, "msedgewebview2.exe"), StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("The browser did not start from this application's bundled runtime.");
                Debug.WriteLine("WebView2 browser process: " + browserProcessExecutablePath);
            })) return;
            if (!Step("Configure trusted receiver origin", delegate
            {
                CoreWebView2 core = webView.CoreWebView2;
                core.Settings.AreDevToolsEnabled = true;
                core.Settings.AreBrowserAcceleratorKeysEnabled = true;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = false;
                core.SetVirtualHostNameToFolderMapping("receiver.local", ui, CoreWebView2HostResourceAccessKind.DenyCors);
                core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs args)
                {
                    // Reloading must not reset the authorization UI around a running session.
                    if (!IsTrusted(args.Uri) || ready) args.Cancel = true;
                };
                core.FrameNavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs args) { args.Cancel = true; };
                core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs args) { args.Handled = true; };
                core.PermissionRequested += delegate(object sender, CoreWebView2PermissionRequestedEventArgs args) { args.State = CoreWebView2PermissionState.Deny; };
                core.DownloadStarting += delegate(object sender, CoreWebView2DownloadStartingEventArgs args) { args.Cancel = true; };
                core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
                core.WebResourceRequested += delegate(object sender, CoreWebView2WebResourceRequestedEventArgs args)
                {
                    if (!IsTrusted(args.Request.Uri)) args.Response = environment.CreateWebResourceResponse(null, 403, "Blocked", "");
                };
                core.WebMessageReceived += OnWebMessage;
                core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs args)
                {
                    if (!args.IsSuccess) { Fail("Navigate receiver index", new InvalidOperationException(args.WebErrorStatus.ToString())); return; }
                    ready = true;
                    readyCompletion.TrySetResult(true);
                };
                UpdateZoom();
            })) return;
            if (!Step("Register Ctrl+Alt+Q emergency stop", delegate
            {
                hotkeyRegistered = RegisterHotKey(Handle, HotKeyId, 0x4003, 0x51);
                if (!hotkeyRegistered) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error(), "Ctrl+Alt+Q is unavailable. Close the other OneShot window or conflicting application before continuing.");
            })) return;
            Step("Navigate receiver index", delegate { webView.CoreWebView2.Navigate("https://receiver.local/index.html"); });
        }

        internal static string SelectBrowserExecutableFolder(string applicationDirectory)
        {
            string root = Path.GetFullPath(applicationDirectory);
            string bundled = Path.Combine(root, "runtime", "webview2");
            if (File.Exists(Path.Combine(bundled, "msedgewebview2.exe")))
            {
                foreach (string path in new[] { root, Path.Combine(root, "runtime"), bundled,
                    Path.Combine(bundled, "msedgewebview2.exe") })
                    if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                        throw new IOException("The bundled browser must not be a reparse point.");
                return bundled;
            }
            if (File.Exists(Path.Combine(root, "runtime", "OneShotReceiverBackend.exe")) ||
                File.Exists(Path.Combine(root, "READY")) || File.Exists(Path.Combine(root, "base-manifest.json")) ||
                File.Exists(Path.Combine(root, "config", "task.pack.json")))
                throw new FileNotFoundException("OneShot 随包浏览器文件不完整，请重新取得完整程序。无需安装系统 WebView2。",
                    Path.Combine(bundled, "msedgewebview2.exe"));
            // The source-tree developer shell may use the installed runtime;
            // every released receiver must use its own fixed runtime instead.
            return null;
        }

        private string CreateScratch()
        {
            List<string> roots = new List<string> { Path.GetTempPath() };
            if (projectRoot != null) roots.Add(projectRoot);
            roots.Add(AppDomain.CurrentDomain.BaseDirectory);
            foreach (string root in roots)
            {
                string candidate = Path.Combine(root, "os-rx-" + Guid.NewGuid().ToString("N").Substring(0, 12));
                // The frozen backend unpacks below this root. Keep its prefix
                // short independently of the user's task/run directory depth.
                if (candidate.Length > 100) continue;
                try
                {
                    Directory.CreateDirectory(candidate);
                    using (FileStream probe = new FileStream(Path.Combine(candidate, ".owned"), FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
                    return candidate;
                }
                catch (UnauthorizedAccessException) { TryRemoveEmpty(candidate); }
                catch (IOException) { TryRemoveEmpty(candidate); }
            }
            throw new IOException("Cannot create a private writable receiver temporary directory.");
        }
        private static void TryRemoveEmpty(string path)
        {
            try { Directory.Delete(path, false); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }

        private bool Step(string name, Action action)
        {
            if (closing || IsDisposed) return false;
            try { action(); return true; } catch (Exception exception) { Fail(name, exception); return false; }
        }
        private async Task<bool> StepAsync(string name, Func<Task> action)
        {
            if (closing || IsDisposed) return false;
            try { await action(); return !closing && !IsDisposed; } catch (Exception exception) { Fail(name, exception); return false; }
        }
        private void Fail(string name, Exception exception)
        {
            if (closing || IsDisposed) return;
            MessageBox.Show(this, Program.Failure(name, exception), "OneShot", MessageBoxButtons.OK, MessageBoxIcon.Error);
            readyCompletion.TrySetException(exception);
            Environment.ExitCode = 1;
            closeAuthorized = true;
            Close();
        }

        private void EnsureBackend()
        {
            if (!backend.Started)
            {
                if (options.RunDirectory == null) options.RunDirectory = SelectRunDirectory();
                if (options.OutputDirectory == null) options.OutputDirectory = DefaultReportDirectory();
                backend.Start(options, projectRoot, scratch);
            }
        }
        private string SelectRunDirectory()
        {
            List<string> candidates = new List<string>();
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!String.IsNullOrEmpty(local)) candidates.Add(Path.Combine(local, "OneShot", "receiver-runs"));
            string documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
            if (!String.IsNullOrEmpty(documents)) candidates.Add(Path.Combine(documents, "OneShot", "receiver-runs"));
            string profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            if (!String.IsNullOrEmpty(profile)) candidates.Add(Path.Combine(profile, "OneShot", "receiver-runs"));
            return SelectPersistentRunDirectory(candidates);
        }
        internal static string SelectPersistentRunDirectory(IEnumerable<string> candidates)
        {
            foreach (string candidate in candidates)
            {
                DirectoryInfo ancestor = new DirectoryInfo(candidate);
                bool blockedByFile = false;
                while (ancestor != null && !ancestor.Exists)
                {
                    if (File.Exists(ancestor.FullName)) { blockedByFile = true; break; }
                    ancestor = ancestor.Parent;
                }
                if (blockedByFile) continue;
                if (ancestor == null) continue;
                string probe = Path.Combine(ancestor.FullName, ".rx-probe-" + Guid.NewGuid().ToString("N"));
                try
                {
                    // Only probe a removable file. The persistent run directory
                    // itself is not created until the user authorizes start.
                    using (FileStream stream = new FileStream(probe, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
                    File.Delete(probe);
                    return Path.GetFullPath(candidate);
                }
                catch (UnauthorizedAccessException) { }
                catch (IOException) { }
                finally { try { if (File.Exists(probe)) File.Delete(probe); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
            }
            throw new IOException("No writable persistent session directory is available.");
        }
        private void OnUi(Action action)
        {
            if (IsDisposed || !IsHandleCreated) return;
            try { BeginInvoke(action); } catch (InvalidOperationException) { }
        }
        private void Post(object value)
        {
            if (IsDisposed || closing || webView.CoreWebView2 == null) return;
            webView.CoreWebView2.PostWebMessageAsJson(Json.Encode(value));
        }
        private void ReceiveBackendEvent(Dictionary<string, object> message)
        {
            OnUi(delegate
            {
                if (Json.Text(message, "event") == "complete")
                {
                    terminal = true;
                    Dictionary<string, object> data = Json.Object(message, "data");
                    reportPath = Json.Text(data, "reportPath");
                    Dictionary<string, object> error = Json.Object(data, "reportError");
                    reportDiagnostics = Json.Text(error, "diagnosticsPath");
                }
                Post(message);
            });
        }

        private async void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!IsTrusted(e.Source) || closing) return;
            string id = null;
            Dictionary<string, object> response;
            try
            {
                string raw = e.WebMessageAsJson;
                if (raw.Length > 1024 * 1024) throw new InvalidDataException("Request too large.");
                Dictionary<string, object> request = Json.Decode(raw);
                id = Json.Text(request, "id");
                string method = Json.Text(request, "method");
                if (String.IsNullOrEmpty(id) || id.Length > 128 || method == null) throw new InvalidDataException("Invalid request envelope.");
                Dictionary<string, object> parameters = Json.Object(request, "params") ?? new Dictionary<string, object>();
                if (method == "minimize") { WindowState = FormWindowState.Minimized; response = Json.Ok(new { }); }
                else if (method == "maximize")
                {
                    WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
                    response = Json.Ok(new { });
                }
                else if (method == "beginDrag")
                {
                    ReleaseCapture();
                    SendMessage(Handle, 0xA1, new IntPtr(2), IntPtr.Zero);
                    response = Json.Ok(new { });
                }
                else if (method == "close")
                {
                    string reason = Json.Text(parameters, "reason");
                    if (reason == "reject" && hasStarted) response = Json.Error("E_STATE", "任务已经开始，请先停止任务。");
                    else
                    {
                        response = Json.Ok(new { });
                        response["id"] = id;
                        Post(response);
                        closeAuthorized = true;
                        Close();
                        return;
                    }
                }
                else if (method == "openReport" || method == "revealReport")
                {
                    string available = File.Exists(reportPath) ? reportPath : (File.Exists(reportDiagnostics) ? reportDiagnostics : null);
                    if (!terminal || available == null) response = Json.Error("E_REPORT", "记录尚未保存。");
                    else
                    {
                        string arguments = method == "revealReport" ? "/select," + BackendBridge.Quote(available) : BackendBridge.Quote(available);
                        string explorer = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");
                        Process.Start(new ProcessStartInfo(explorer, arguments) { UseShellExecute = true });
                        response = Json.Ok(new { });
                    }
                }
                else if (method == "chooseReport")
                {
                    chosenReport = ChooseReport();
                    response = Json.Ok(new { cancelled = chosenReport == null, path = chosenReport });
                }
                else if (BackendMethods.Contains(method))
                {
                    EnsureBackend();
                    if (method == "start") response = await StartSession();
                    else
                    {
                        response = await backend.CallAsync(method, parameters);
                        if (method == "preview" && Json.Success(response)) taskId = Json.Text(Json.Object(response, "data"), "taskId");
                    }
                }
                else response = Json.Error("E_SCHEMA", "未知接口方法。");
            }
            catch (Exception exception)
            {
                response = Json.Error("E_IO", "本地调用未完成（" + exception.GetType().Name + " / 0x" + exception.HResult.ToString("X8") + "）。");
            }
            if (id == null) return;
            response["id"] = id;
            Post(response);
        }

        private string ChooseReport()
        {
            using (SaveFileDialog picker = new SaveFileDialog())
            {
                picker.Title = "保存本次记录";
                picker.Filter = "OneShot 记录 (*.zip)|*.zip";
                picker.FileName = "OneShot-report-" + (taskId ?? "task") + ".zip";
                picker.InitialDirectory = options.OutputDirectory ?? Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
                picker.AddExtension = true;
                picker.DefaultExt = "zip";
                picker.OverwritePrompt = true;
                picker.CheckPathExists = true;
                return picker.ShowDialog(this) == DialogResult.OK ? Path.GetFullPath(picker.FileName) : null;
            }
        }
        private static string DefaultReportDirectory()
        {
            string documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
            return String.IsNullOrEmpty(documents) ? null : Path.Combine(documents, "OneShot");
        }
        internal static string SelectAutomaticReport(string preferredDirectory, string taskIdentity)
        {
            List<string> candidates = new List<string>();
            if (!String.IsNullOrEmpty(preferredDirectory)) candidates.Add(preferredDirectory);
            string documents = DefaultReportDirectory();
            if (!String.IsNullOrEmpty(documents)) candidates.Add(documents);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!String.IsNullOrEmpty(local)) candidates.Add(Path.Combine(local, "OneShot", "reports"));
            return SelectAutomaticReport(candidates, taskIdentity);
        }
        internal static string SelectAutomaticReport(IEnumerable<string> candidates, string taskIdentity)
        {
            string safeIdentity = taskIdentity ?? "task";
            foreach (char invalid in Path.GetInvalidFileNameChars()) safeIdentity = safeIdentity.Replace(invalid, '_');
            if (safeIdentity.Length > 80) safeIdentity = safeIdentity.Substring(0, 80);
            foreach (string directory in candidates)
            {
                string probe = null;
                try
                {
                    string full = Path.GetFullPath(directory);
                    Directory.CreateDirectory(full);
                    probe = Path.Combine(full, ".oneshot-report-probe-" + Guid.NewGuid().ToString("N"));
                    using (FileStream stream = new FileStream(probe, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
                    File.Delete(probe);
                    return Path.Combine(full, "OneShot-report-" + safeIdentity + "-" +
                        DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-" + Guid.NewGuid().ToString("N") + ".zip");
                }
                catch (UnauthorizedAccessException) { }
                catch (IOException) { }
                catch (ArgumentException) { }
                catch (NotSupportedException) { }
                finally
                {
                    try { if (probe != null && File.Exists(probe)) File.Delete(probe); }
                    catch (IOException) { } catch (UnauthorizedAccessException) { }
                }
            }
            return null;
        }
        private async Task<Dictionary<string, object>> StartSession()
        {
            if (!hotkeyRegistered) return Json.Error("E_HOTKEY", "急停快捷键不可用，无法开始。");
            if (hasStarted || handlingStart) return Json.Error("E_STATE", "本次任务已开始。");
            handlingStart = true;
            try
            {
                if (chosenReport == null) chosenReport = SelectAutomaticReport(options.OutputDirectory, taskId);
                // Only an unwritable set of automatic locations requires a
                // recipient decision. The normal consent path has no picker.
                if (chosenReport == null) chosenReport = ChooseReport();
                if (chosenReport == null) return Json.Ok(new { cancelled = true });
                hasStarted = true;
                Dictionary<string, object> response = await backend.CallAsync("start", new { reportPath = chosenReport });
                if (!Json.Success(response)) hasStarted = false;
                return response;
            }
            catch { hasStarted = false; throw; }
            finally { handlingStart = false; }
        }

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x0312 && message.WParam.ToInt32() == HotKeyId)
            {
                Post(new { @event = "emergency", data = new { } });
                // The native handler cancels even if Chromium is unresponsive.
                if (hasStarted && !terminal && backend.Started) CancelEmergency();
            }
            base.WndProc(ref message);
        }
        private async void CancelEmergency()
        {
            try { await backend.CallAsync("cancel", new { }); } catch (Exception) { }
        }

        protected override void OnSizeChanged(EventArgs e)
        {
            base.OnSizeChanged(e);
            if (webView == null) return;
            UpdateRegion();
            UpdateZoom();
        }
        private void UpdateZoom()
        {
            if (webView.CoreWebView2 == null || WindowState == FormWindowState.Minimized) return;
            double dpi = Math.Max(1, DeviceDpi) / 96.0;
            webView.ZoomFactor = Math.Max(.25, Math.Min(1.0, Math.Min(ClientSize.Width / (856 * dpi), ClientSize.Height / (700 * dpi))));
        }
        private void UpdateRegion()
        {
            Region previous = Region;
            if (WindowState == FormWindowState.Maximized) Region = null;
            else
            {
                int radius = Math.Max(1, (int)Math.Round(28 * DeviceDpi / 96.0));
                IntPtr region = CreateRoundRectRgn(0, 0, Width + 1, Height + 1, radius, radius);
                try { Region = Region.FromHrgn(region); } finally { DeleteObject(region); }
            }
            if (previous != null) previous.Dispose();
        }

        protected override async void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (shutdownComplete) return;
            e.Cancel = true;
            if (closing) return;
            if (hasStarted && !terminal && !backendDisconnected && !closeAuthorized && e.CloseReason == CloseReason.UserClosing)
            {
                Post(new { @event = "closeRequested", data = new { } });
                return;
            }
            closing = true;
            Enabled = false;
            try
            {
                await Task.Yield();
                await backend.StopAsync();
            }
            catch (Exception exception)
            {
                Environment.ExitCode = 1;
                MessageBox.Show(this, Program.Failure("Wait for executor cleanup", exception), "OneShot", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally
            {
                if (hotkeyRegistered) { UnregisterHotKey(Handle, HotKeyId); hotkeyRegistered = false; }
                webView.Dispose();
                backend.Dispose();
                shutdownComplete = true;
                Close();
            }
        }

        internal void CleanupScratch()
        {
            if (scratch == null) return;
            if (browserProcessId != 0)
            {
                try { using (Process browser = Process.GetProcessById(browserProcessId)) browser.WaitForExit(7000); }
                catch (ArgumentException) { }
                catch (InvalidOperationException) { }
            }
            string full = Path.GetFullPath(scratch);
            if (!Path.GetFileName(full).StartsWith("os-rx-", StringComparison.Ordinal) || !File.Exists(Path.Combine(full, ".owned"))) return;
            // No recursive deletion through a link/reparse point, including a
            // replaced browser cache directory. Leave it for diagnosis instead.
            for (int attempt = 0; attempt < 12; attempt++)
            {
                try
                {
                    if (!Directory.Exists(full)) return;
                    CheckNoLinks(full);
                    Directory.Delete(full, true);
                    return;
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                Thread.Sleep(200);
            }
        }
        private static void CheckNoLinks(string directory)
        {
            if ((File.GetAttributes(directory) & FileAttributes.ReparsePoint) != 0) throw new IOException("Reparse point in private cache.");
            foreach (string child in Directory.EnumerateFileSystemEntries(directory))
            {
                FileAttributes attributes = File.GetAttributes(child);
                if ((attributes & FileAttributes.ReparsePoint) != 0) throw new IOException("Reparse point in private cache.");
                if ((attributes & FileAttributes.Directory) != 0) CheckNoLinks(child);
            }
        }
    }
}
