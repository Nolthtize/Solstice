using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: TargetFramework(".NETFramework,Version=v4.8")]

namespace OneShot
{
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            StartupDiagnostics.Write("=== Solstice startup ===");

            try
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                bool mockMode = false;
                string stateDirectory = null;
                for (int i = 0; i < args.Length; i++)
                {
                    if (args[i] == "--mock") mockMode = true;
                    else if (args[i] == "--state-dir" && i + 1 < args.Length)
                        stateDirectory = Path.GetFullPath(args[++i]);
                    else throw new ArgumentException("Unknown or incomplete argument: " + args[i]);
                }
                using (ShellForm window = new ShellForm(stateDirectory, mockMode))
                {
                    Application.Run(window);
                }
            }
            catch (Exception exception)
            {
                MessageBox.Show(StartupDiagnostics.Failure("Application startup", exception),
                    "Solstice", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Environment.ExitCode = 1;
            }

            // The form and browser controller are disposed before terminating the host.
            Environment.Exit(Environment.ExitCode);
        }
    }

    internal static class StartupDiagnostics
    {
        private static readonly StringBuilder trace = new StringBuilder();
        private static readonly object gate = new object();
        private static readonly string logPath = Path.Combine(
            AppDomain.CurrentDomain.BaseDirectory, "OneShotShell.log");

        internal static void Write(string message)
        {
            string line = DateTimeOffset.Now.ToString("o") + " " + message;
            lock (gate)
            {
                trace.AppendLine(line);
                Debug.WriteLine(line);
                try
                {
                    File.AppendAllText(logPath, line + Environment.NewLine, Encoding.UTF8);
                }
                catch (Exception exception)
                {
                    // A read-only install folder must not prevent startup or hide the error.
                    trace.AppendLine("Log write failed: " + exception.Message);
                }
            }
        }

        internal static string Failure(string step, Exception exception)
        {
            string details = "Step: " + step
                + "\nException: " + exception.GetType().FullName
                + "\nHRESULT: 0x" + exception.HResult.ToString("X8")
                + "\nMessage: " + exception.Message;
            for (Exception inner = exception.InnerException; inner != null; inner = inner.InnerException)
            {
                details += "\nInner exception: " + inner.GetType().FullName
                    + "\nInner HRESULT: 0x" + inner.HResult.ToString("X8")
                    + "\nInner message: " + inner.Message;
            }
            if (exception is WebView2RuntimeNotFoundException)
            {
                details += "\nPublished Solstice builds must contain runtime/webview2. "
                    + "The installed system runtime is used only by the development shell.";
            }
            Write("FAILED\n" + details + "\n" + exception);
            lock (gate) return details + "\n\nLog: " + logPath + "\n\n" + trace;
        }
    }

    internal static class StartupWindowLayout
    {
        // Matches the user's reference window at 175% DPI, including its frame.
        internal static readonly Size DefaultLogicalSize = new Size(1050, 680);
        private static readonly Size MinimumLogicalSize = new Size(960, 680);

        internal static Rectangle CalculateBounds(int dpi, Rectangle workingArea)
        {
            double dpiScale = dpi / 96.0;
            int limitWidth = Math.Max(1, (int)Math.Floor(workingArea.Width * 0.9));
            int limitHeight = Math.Max(1, (int)Math.Floor(workingArea.Height * 0.9));
            double width = DefaultLogicalSize.Width * dpiScale;
            double height = DefaultLogicalSize.Height * dpiScale;
            double fit = Math.Min(1.0, Math.Min(limitWidth / width, limitHeight / height));
            int fittedWidth = Math.Max(1, (int)Math.Floor(width * fit));
            int fittedHeight = Math.Max(1, (int)Math.Floor(height * fit));
            return new Rectangle(
                workingArea.Left + (workingArea.Width - fittedWidth) / 2,
                workingArea.Top + (workingArea.Height - fittedHeight) / 2,
                fittedWidth, fittedHeight);
        }

        internal static Size CalculateMinimumSize(int dpi, Size startupSize)
        {
            double dpiScale = dpi / 96.0;
            // A small work area can make the requested minimum and 90% cap
            // mutually exclusive. In that case keep the window on screen.
            return new Size(
                Math.Min((int)Math.Ceiling(MinimumLogicalSize.Width * dpiScale), startupSize.Width),
                Math.Min((int)Math.Ceiling(MinimumLogicalSize.Height * dpiScale), startupSize.Height));
        }
    }

    internal sealed class ShellForm : Form
    {
        private readonly WebView2 webView;
        private readonly string stateDirectory;
        private readonly bool mockMode;
        private ShellApi api;
        private bool closing;
        private bool shutdownComplete;
        private string browserExecutableFolder, browserProcessExecutablePath;
        internal string BrowserExecutableFolder { get { return browserExecutableFolder; } }
        internal string BrowserProcessExecutablePath { get { return browserProcessExecutablePath; } }

        internal ShellForm(string stateDirectory = null, bool mockMode = false)
        {
            this.stateDirectory = stateDirectory;
            this.mockMode = mockMode;
            Text = "Solstice";
            AutoScaleDimensions = new SizeF(96F, 96F);
            AutoScaleMode = AutoScaleMode.Dpi;
            Size = StartupWindowLayout.DefaultLogicalSize;
            StartPosition = FormStartPosition.CenterScreen;

            webView = new WebView2();
            webView.Dock = DockStyle.Fill;
            Controls.Add(webView);
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            // The handle now belongs to its startup monitor and WinForms has
            // completed initial DPI autoscaling. Assign physical bounds once.
            Rectangle workArea = Screen.FromHandle(Handle).WorkingArea;
            int dpi = DeviceDpi;
            Rectangle startupBounds = StartupWindowLayout.CalculateBounds(dpi, workArea);
            Size minimum = StartupWindowLayout.CalculateMinimumSize(dpi, startupBounds.Size);
            SuspendLayout();
            try
            {
                StartPosition = FormStartPosition.Manual;
                MinimumSize = Size.Empty;
                Bounds = startupBounds;
                MinimumSize = minimum;
            }
            finally
            {
                ResumeLayout(true);
            }
            StartupDiagnostics.Write("Startup layout: DeviceDpi=" + dpi
                + ", WorkingArea=" + workArea + ", Bounds=" + Bounds
                + ", MinimumSize=" + MinimumSize);
        }

        protected override async void OnShown(EventArgs e)
        {
            base.OnShown(e);

            string uiFolder = null;
            CoreWebView2Environment environment = null;
            if (!RunStep("Locate builder/ui/index.html", delegate
            {
                // bin -> shell -> builder: independent of the launch working directory.
                uiFolder = Path.GetFullPath(Path.Combine(
                    AppDomain.CurrentDomain.BaseDirectory, "..", "..", "ui"));
                if (!File.Exists(Path.Combine(uiFolder, "index.html")))
                {
                    throw new FileNotFoundException("Cannot find builder/ui/index.html.",
                        Path.Combine(uiFolder, "index.html"));
                }

                StartupDiagnostics.Write("UI folder: " + uiFolder);
            })) return;

            if (!RunStep("Locate bundled Chromium runtime", delegate
            {
                string applicationRoot = Path.GetFullPath(Path.Combine(uiFolder, "..", ".."));
                browserExecutableFolder = SelectBrowserExecutableFolder(applicationRoot);
                if (browserExecutableFolder != null) PrepareBundledBrowserAccess(browserExecutableFolder);
                StartupDiagnostics.Write(browserExecutableFolder == null
                    ? "WebView2 development fallback: installed system runtime."
                    : "WebView2 bundled runtime: " + browserExecutableFolder);
                StartupDiagnostics.Write("Available BrowserVersion: "
                    + CoreWebView2Environment.GetAvailableBrowserVersionString(browserExecutableFolder));
            })) return;

            if (!await RunStepAsync("CoreWebView2Environment.CreateAsync(selectedBrowser, null, null)", async delegate
            {
                environment = await CoreWebView2Environment.CreateAsync(browserExecutableFolder, null, null);
            })) return;

            if (!await RunStepAsync("WebView2.EnsureCoreWebView2Async(environment)", delegate
            {
                return webView.EnsureCoreWebView2Async(environment);
            })) return;

            if (!RunStep("Check CoreWebView2 after EnsureCoreWebView2Async", delegate
            {
                bool coreIsNull = webView.CoreWebView2 == null;
                StartupDiagnostics.Write("CoreWebView2 is null: " + coreIsNull);
                StartupDiagnostics.Write("BrowserVersion: " + environment.BrowserVersionString);
                if (coreIsNull)
                {
                    throw new InvalidOperationException("CoreWebView2 is null after initialization completed.");
                }
                using (Process browserProcess = Process.GetProcessById((int)webView.CoreWebView2.BrowserProcessId))
                    browserProcessExecutablePath = browserProcess.MainModule.FileName;
                if (browserExecutableFolder != null && !String.Equals(Path.GetFullPath(browserProcessExecutablePath),
                    Path.Combine(browserExecutableFolder, "msedgewebview2.exe"), StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("The browser did not start from this application's bundled runtime.");
                StartupDiagnostics.Write("Browser process executable: " + browserProcessExecutablePath);
            })) return;

            webView.CoreWebView2.ProcessFailed += delegate(object sender, CoreWebView2ProcessFailedEventArgs failure)
            {
                StartupDiagnostics.Write("WebView2 process failed: kind=" + failure.ProcessFailedKind
                    + ", reason=" + failure.Reason + ", exitCode=" + failure.ExitCode
                    + ", description=" + failure.ProcessDescription);
            };

            if (!RunStep("Settings.AreDevToolsEnabled = true", delegate
            {
                webView.CoreWebView2.Settings.AreDevToolsEnabled = true;
            })) return;

            if (!RunStep("Settings.AreBrowserAcceleratorKeysEnabled = true", delegate
            {
                webView.CoreWebView2.Settings.AreBrowserAcceleratorKeysEnabled = true;
            })) return;

            if (!RunStep("CoreWebView2.SetVirtualHostNameToFolderMapping(app.local)", delegate
            {
                webView.CoreWebView2.SetVirtualHostNameToFolderMapping(
                    "app.local", uiFolder, CoreWebView2HostResourceAccessKind.DenyCors);
            })) return;

            if (!RunStep("Attach NavigationCompleted diagnostics", delegate
            {
                webView.CoreWebView2.NavigationCompleted += OnNavigationCompleted;
            })) return;

            if (!mockMode)
            {
                if (!await RunStepAsync("Start Python backend and inject native API", async delegate
                {
                    api = new ShellApi(this, webView);
                    await api.StartAsync(Path.GetFullPath(Path.Combine(uiFolder, "..", "..")), stateDirectory);
                })) return;
            }

            string startUrl = "https://app.local/index.html" + (mockMode ? "?mock=1" : "");
            RunStep("CoreWebView2.Navigate(" + startUrl + ")", delegate
            {
                webView.CoreWebView2.Navigate(startUrl);
            });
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
            if (File.Exists(Path.Combine(root, ".runtime", "OneShotBackend.exe")) ||
                File.Exists(Path.Combine(root, "READY")))
                throw new FileNotFoundException("Solstice 随包浏览器文件不完整，请重新取得完整程序。无需安装系统 WebView2。",
                    Path.Combine(bundled, "msedgewebview2.exe"));
            return null;
        }

        private static void PrepareBundledBrowserAccess(string directory)
        {
            // Windows 10 fixed WebView2 requires both AppContainer package
            // identities to read/execute the local runtime. The maker has no
            // self-extracting launcher, so grant only this application's own
            // browser folder inheritable RX; never alter any system ACL.
            Version windows = Environment.OSVersion.Version;
            if (windows.Major != 10 || windows.Build >= 22000) return;
            if ((File.GetAttributes(directory) & FileAttributes.ReparsePoint) != 0 ||
                (File.GetAttributes(Path.Combine(directory, "msedgewebview2.exe")) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("The bundled browser must not be a reparse point.");
            DirectorySecurity security = Directory.GetAccessControl(directory);
            bool changed = false;
            foreach (string identity in new[] { "S-1-15-2-1", "S-1-15-2-2" })
            {
                SecurityIdentifier sid = new SecurityIdentifier(identity);
                bool exists = false;
                foreach (FileSystemAccessRule rule in security.GetAccessRules(true, true, typeof(SecurityIdentifier)))
                    if (rule.IdentityReference.Equals(sid) && rule.AccessControlType == AccessControlType.Allow &&
                        (rule.FileSystemRights & FileSystemRights.ReadAndExecute) == FileSystemRights.ReadAndExecute &&
                        (rule.InheritanceFlags & (InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit)) ==
                            (InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit)) exists = true;
                if (exists) continue;
                security.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.ReadAndExecute,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
                changed = true;
            }
            if (changed) Directory.SetAccessControl(directory, security);
        }

        // Each call has its own exception boundary, so one failure cannot be
        // mislabeled as a later initialization step.
        private bool RunStep(string step, Action action)
        {
            if (closing || IsDisposed) return false;
            try
            {
                StartupDiagnostics.Write("BEGIN: " + step);
                action();
                StartupDiagnostics.Write("OK: " + step);
                return true;
            }
            catch (Exception exception)
            {
                FailStep(step, exception);
                return false;
            }
        }

        private async Task<bool> RunStepAsync(string step, Func<Task> action)
        {
            if (closing || IsDisposed) return false;
            try
            {
                StartupDiagnostics.Write("BEGIN: " + step);
                await action();
                if (closing || IsDisposed) return false;
                StartupDiagnostics.Write("OK: " + step);
                return true;
            }
            catch (Exception exception)
            {
                FailStep(step, exception);
                return false;
            }
        }

        private void FailStep(string step, Exception exception)
        {
            if (closing || IsDisposed) return;
            string message = StartupDiagnostics.Failure(step, exception);
            MessageBox.Show(this, message, "Solstice - " + step,
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.ExitCode = 1;
            Close();
        }

        private async void OnNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            StartupDiagnostics.Write("NavigationCompleted: IsSuccess=" + e.IsSuccess
                + ", WebErrorStatus=" + e.WebErrorStatus + ", HttpStatusCode=" + e.HttpStatusCode);
            if (!e.IsSuccess)
            {
                FailStep("NavigationCompleted", new InvalidOperationException(
                    "Navigation failed: " + e.WebErrorStatus + "; HTTP status: " + e.HttpStatusCode));
                return;
            }

            if (api == null)
            {
                StartupDiagnostics.Write("Native API shim skipped in mock mode.");
            }
            else if (!await RunStepAsync("Inject native API shim after navigation", delegate
            {
                return api.InjectDocumentScriptAsync();
            })) return;

            await RunStepAsync("Check rendered viewport", async delegate
            {
                StartupDiagnostics.Write("Rendered layout: DeviceDpi=" + DeviceDpi
                    + ", Bounds=" + Bounds + ", ClientSize=" + ClientSize
                    + ", WebViewSize=" + webView.Size + ", ZoomFactor=" + webView.ZoomFactor);
                string viewport = await webView.CoreWebView2.ExecuteScriptAsync(
                    "JSON.stringify({width:innerWidth,height:innerHeight,devicePixelRatio:devicePixelRatio})");
                StartupDiagnostics.Write("Chromium viewport: " + viewport);
            });
        }

        protected override async void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (e.Cancel) return;
            if (shutdownComplete) { closing = true; return; }
            e.Cancel = true;
            if (closing) return;
            closing = true;
            Enabled = false;
            try
            {
                // Let this cancelled closing event return before Close() is retried,
                // including mock mode and failures before a backend was started.
                await Task.Yield();
                if (api != null) await api.StopAsync();
            }
            catch (Exception exception)
            {
                StartupDiagnostics.Write("Backend shutdown failed: " + exception.GetType().Name);
            }
            finally
            {
                shutdownComplete = true;
                Close();
            }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            webView.Dispose();
            if (api != null) api.Dispose();
            StartupDiagnostics.Write("Window closed; WebView2 disposed.");
            base.OnFormClosed(e);
        }
    }
}
