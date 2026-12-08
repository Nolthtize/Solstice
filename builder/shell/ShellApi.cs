using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace OneShot
{
    internal sealed class ShellApi : IDisposable
    {
        private static readonly HashSet<string> methods = new HashSet<string>(new[] {
            "bootstrap", "validate", "build", "status", "cancel", "orders", "reveal",
            "openFolder", "pickFile", "pickFolder", "bases", "refreshBases", "getSettings", "saveSettings", "listModels"
        });
        private readonly Form owner;
        private readonly WebView2 webView;
        private readonly BackendBridge backend = new BackendBridge();
        private readonly ExplorerNavigation explorer = new ExplorerNavigation(WindowsExplorer.Open);
        private readonly HashSet<string> active = new HashSet<string>();
        private int documentVersion;
        private bool stopping;
        private bool pickerOpen;
        private string bridgeShim;

        internal ShellApi(Form owner, WebView2 webView)
        {
            this.owner = owner;
            this.webView = webView;
        }

        internal async Task StartAsync(string projectRoot, string stateDirectory)
        {
            backend.Disconnected += OnDisconnected;
            backend.Start(projectRoot, stateDirectory);
            StartupDiagnostics.Write("Backend readiness check: begin getSettings");
            Dictionary<string, object> ready = await backend.CallAsync("getSettings", new object[0])
                as Dictionary<string, object>;
            StartupDiagnostics.Write("Backend readiness check: getSettings returned");
            if (ready == null || !Equals(ready["ok"], true))
                throw new InvalidOperationException("Python backend did not become ready. See OneShotShell.log.");
            if (stopping) return;

            StartupDiagnostics.Write("Native API setup: enable web messages");
            webView.CoreWebView2.Settings.IsWebMessageEnabled = true;
            StartupDiagnostics.Write("Native API setup: attach web message handler");
            webView.CoreWebView2.WebMessageReceived += OnMessage;
            StartupDiagnostics.Write("Native API setup: attach navigation handler");
            webView.CoreWebView2.NavigationStarting += OnNavigationStarting;
            StartupDiagnostics.Write("Native API setup: attach new-window handler");
            webView.CoreWebView2.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
            };
            StartupDiagnostics.Write("Native API setup: read embedded shim");
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("OneShot.BridgeShim.js"))
            {
                if (stream == null) throw new FileNotFoundException("Embedded API shim is missing.");
                using (StreamReader reader = new StreamReader(stream))
                {
                    bridgeShim = reader.ReadToEnd();
                    // Some fixed WebView2 runtimes do not complete
                    // AddScriptToExecuteOnDocumentCreatedAsync before the first
                    // navigation. Install on NavigationCompleted instead; the
                    // frontend listens for pywebviewready when its API is absent.
                    StartupDiagnostics.Write("Native API setup: document shim deferred until navigation");
                }
            }
            StartupDiagnostics.Write("Native API bridge ready (15 methods).");
        }

        internal async Task InjectDocumentScriptAsync()
        {
            if (string.IsNullOrEmpty(bridgeShim)) throw new InvalidOperationException("Embedded API shim was not loaded.");
            await webView.CoreWebView2.ExecuteScriptAsync(bridgeShim);
        }

        private static bool Trusted(string source)
        {
            Uri uri;
            return Uri.TryCreate(source, UriKind.Absolute, out uri)
                && uri.Scheme == "https" && uri.Host == "app.local" && uri.Port == 443;
        }

        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            if (!Trusted(e.Uri)) { e.Cancel = true; return; }
            documentVersion++;
            active.Clear();
        }

        private async void OnMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (stopping || !Trusted(e.Source)) return;
            string id = null;
            int version = documentVersion;
            bool registered = false;
            object result;
            try
            {
                Dictionary<string, object> request = WireJson.Decode(e.TryGetWebMessageAsString());
                object type, idValue, methodValue, argsValue;
                if (!request.TryGetValue("type", out type) || !Equals(type, "oneshot:request")) return;
                if (!request.TryGetValue("id", out idValue) || !(idValue is string)) return;
                id = (string)idValue;
                if (id.Length == 0 || id.Length > 128) return;
                if (!request.TryGetValue("method", out methodValue) || !(methodValue is string)
                    || !methods.Contains((string)methodValue)
                    || !request.TryGetValue("args", out argsValue) || !(argsValue is object[]))
                {
                    result = WireJson.Error("E_SCHEMA", "接口方法或参数无效");
                }
                else if (active.Count >= 64)
                {
                    result = WireJson.Error("E_BUSY", "请求过多，请稍后重试");
                }
                else
                {
                    if (!active.Add(id)) return;
                    registered = true;
                    string method = (string)methodValue;
                    object[] args = (object[])argsValue;
                    if (method == "pickFile" || method == "pickFolder") result = Pick(method, args);
                    else if (method == "openFolder" || method == "reveal") result = explorer.Open(args, method == "reveal");
                    else result = await backend.CallAsync(method, args);
                }
            }
            catch (Exception exception)
            {
                StartupDiagnostics.Write("Shell API request failed: " + exception.GetType().Name);
                result = WireJson.Error("E_INTERNAL", "本地服务调用失败，请查看壳日志");
            }
            finally
            {
                if (registered) active.Remove(id);
            }
            if (id != null && !stopping && version == documentVersion)
            {
                try
                {
                    webView.CoreWebView2.PostWebMessageAsJson(WireJson.Encode(
                        new { type = "oneshot:response", id = id, result = result }));
                }
                catch (Exception exception)
                {
                    StartupDiagnostics.Write("Shell API response failed: " + exception.GetType().Name);
                }
            }
        }

        private object Pick(string method, object[] args)
        {
            if (pickerOpen) return WireJson.Error("E_BUSY", "请先关闭当前文件选择窗口");
            if ((method == "pickFolder" && args.Length != 0)
                || (method == "pickFile" && (args.Length != 1 || !(args[0] is string)
                    || (string)args[0] != "any" && (string)args[0] != "text" && (string)args[0] != "image")))
                return WireJson.Error("E_SCHEMA", "文件选择参数无效");
            pickerOpen = true;
            string path = null;
            try
            {
                if (method == "pickFolder")
                {
                    using (FolderBrowserDialog dialog = new FolderBrowserDialog())
                    {
                        dialog.Description = "选择输出文件夹";
                        dialog.ShowNewFolderButton = true;
                        if (dialog.ShowDialog(owner) == DialogResult.OK) path = dialog.SelectedPath;
                    }
                }
                else
                {
                    using (OpenFileDialog dialog = new OpenFileDialog())
                    {
                        dialog.Title = "选择附件";
                        dialog.CheckFileExists = true;
                        dialog.Multiselect = false;
                        string kind = (string)args[0];
                        dialog.Filter = kind == "image"
                            ? "图片|*.png;*.jpg;*.jpeg;*.gif;*.webp;*.bmp"
                            : kind == "text" ? "文本|*.txt;*.md;*.log;*.json;*.csv" : "所有文件|*.*";
                        if (dialog.ShowDialog(owner) == DialogResult.OK) path = dialog.FileName;
                    }
                }
                return new { ok = true, data = new { path = path } };
            }
            finally { pickerOpen = false; }
        }

        private void OnDisconnected()
        {
            if (stopping || owner.IsDisposed || !owner.IsHandleCreated) return;
            try
            {
                owner.BeginInvoke((Action)delegate
                {
                    if (stopping || webView.IsDisposed || webView.CoreWebView2 == null) return;
                    try { webView.CoreWebView2.PostWebMessageAsJson("{\"type\":\"oneshot:disconnected\"}"); }
                    catch (Exception exception)
                    {
                        StartupDiagnostics.Write("Backend disconnect notification failed: " + exception.GetType().Name);
                    }
                });
            }
            catch (InvalidOperationException) { }
        }

        internal Task StopAsync()
        {
            stopping = true;
            return backend.StopAsync();
        }

        public void Dispose() { backend.Dispose(); }
    }

    // System applications must run from the native shell. A frozen Python
    // process has a private DLL search directory which external apps can inherit.
    internal sealed class ExplorerNavigation
    {
        private readonly Action<string, string> navigate;

        internal ExplorerNavigation(Action<string, string> navigate) { this.navigate = navigate; }

        internal object Open(object[] args, bool select)
        {
            if (args == null || args.Length != 1 || !(args[0] is string) || String.IsNullOrWhiteSpace((string)args[0]))
                return WireJson.Error("E_SCHEMA", "目录参数无效");
            try
            {
                string target = Path.GetFullPath((string)args[0]);
                bool directory = Directory.Exists(target);
                if (!directory && !File.Exists(target)) return WireJson.Error("E_IO", "路径不存在");
                string folder, selection = null;
                if (select)
                {
                    // A drive root has no parent to select it in.
                    string trimmed = target.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                    string root = Path.GetPathRoot(target).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                    if (String.Equals(trimmed, root, StringComparison.OrdinalIgnoreCase)) folder = target;
                    else
                    {
                        folder = Path.GetDirectoryName(trimmed);
                        selection = target;
                    }
                }
                else folder = directory ? target : Path.GetDirectoryName(target);
                navigate(folder, selection);
                return new { ok = true, data = new { ok = true } };
            }
            catch (Exception exception)
            {
                string hresult = "0x" + exception.HResult.ToString("X8");
                string operation = select ? "reveal" : "openFolder";
                StartupDiagnostics.Write("Explorer " + operation + " failed: " + exception.GetType().Name + " " + hresult);
                return new { ok = false, error = new { code = "E_IO", message = "无法打开资源管理器，请稍后重试",
                    detail = new { operation = operation, type = exception.GetType().Name, hresult = hresult } } };
            }
        }
    }

    internal static class WindowsExplorer
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
        private static extern int SHParseDisplayName(string name, IntPtr bindContext,
            out IntPtr item, uint requestedAttributes, out uint attributes);

        [DllImport("shell32.dll", ExactSpelling = true)]
        private static extern IntPtr ILFindLastID(IntPtr item);

        [DllImport("shell32.dll", ExactSpelling = true)]
        private static extern int SHOpenFolderAndSelectItems(IntPtr folder, uint count,
            [In, MarshalAs(UnmanagedType.LPArray, SizeParamIndex = 1)] IntPtr[] items, uint flags);

        internal static void Open(string folder, string selection)
        {
            if (selection == null)
            {
                // SHOpenFolderAndSelectItems with count=0 selects folder in its
                // parent. ShellExecute opens the directory itself instead.
                // This runs in the native shell, never in frozen Python.
                using (Process opened = Process.Start(new ProcessStartInfo(folder) { UseShellExecute = true, Verb = "open" })) { }
                return;
            }
            IntPtr folderItem = IntPtr.Zero, selectedItem = IntPtr.Zero;
            try
            {
                uint attributes;
                Marshal.ThrowExceptionForHR(SHParseDisplayName(folder, IntPtr.Zero, out folderItem, 0, out attributes));
                Marshal.ThrowExceptionForHR(SHParseDisplayName(selection, IntPtr.Zero, out selectedItem, 0, out attributes));
                // This is a borrowed pointer within selectedItem, not a new allocation.
                IntPtr[] children = new[] { ILFindLastID(selectedItem) };
                Marshal.ThrowExceptionForHR(SHOpenFolderAndSelectItems(folderItem, 1, children, 0));
            }
            finally
            {
                if (selectedItem != IntPtr.Zero) Marshal.FreeCoTaskMem(selectedItem);
                if (folderItem != IntPtr.Zero) Marshal.FreeCoTaskMem(folderItem);
            }
        }
    }
}
