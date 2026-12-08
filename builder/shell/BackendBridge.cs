using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace OneShot
{
    internal static class WireJson
    {
        private static JavaScriptSerializer Serializer()
        {
            return new JavaScriptSerializer { MaxJsonLength = 1024 * 1024, RecursionLimit = 100 };
        }

        internal static string Encode(object value) { return Serializer().Serialize(value); }
        internal static Dictionary<string, object> Decode(string value)
        {
            Dictionary<string, object> result = Serializer().DeserializeObject(value) as Dictionary<string, object>;
            if (result == null) throw new InvalidDataException("Expected a JSON object.");
            return result;
        }

        internal static object Error(string code, string message)
        {
            return new { ok = false, error = new { code = code, message = message, detail = new { } } };
        }
    }

    internal sealed class BackendBridge : IDisposable
    {
        private readonly object gate = new object();
        private readonly SemaphoreSlim writer = new SemaphoreSlim(1, 1);
        private readonly Dictionary<long, TaskCompletionSource<object>> pending =
            new Dictionary<long, TaskCompletionSource<object>>();
        private Process process;
        private StreamWriter input;
        private long sequence;
        private bool stopping;
        private bool unavailable;
        private Task shutdown;
        internal event Action Disconnected;

        internal void Start(string projectRoot, string stateDirectory)
        {
            string packaged = Path.Combine(projectRoot, ".runtime", "OneShotBackend.exe");
            string python = Path.Combine(projectRoot, ".runtime", "py313", "python.exe");
            bool frozen = File.Exists(packaged);
            if (!frozen && !File.Exists(python))
                throw new FileNotFoundException("Packaged backend and development Python runtime are missing.", packaged);
            if (frozen)
                foreach (string name in new[] { "vcruntime140.dll", "vcruntime140_1.dll" })
                    if (!File.Exists(Path.Combine(projectRoot, ".runtime", name)))
                        throw new FileNotFoundException("Solstice 缺少随包 VC++ 运行库，请重新取得完整程序。无需安装系统 VC++ 运行时。",
                            Path.Combine(projectRoot, ".runtime", name));
            ProcessStartInfo info = new ProcessStartInfo(frozen ? packaged : python);
            info.Arguments = frozen ? "" : "-u -B -m builder.backend.bridge";
            if (stateDirectory != null) info.Arguments += " --state-dir " + QuoteArgument(stateDirectory);
            info.WorkingDirectory = projectRoot;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardInput = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.StandardOutputEncoding = new UTF8Encoding(false);
            info.StandardErrorEncoding = new UTF8Encoding(false);
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            // Keep the onefile extraction directory writable and portable;
            // some managed Windows profiles deny child access to system TEMP.
            string backendTemp = Path.Combine(projectRoot, ".runtime", "tmp");
            StartupDiagnostics.Write("Backend start: prepare temporary directory");
            Directory.CreateDirectory(backendTemp);
            info.EnvironmentVariables["TEMP"] = backendTemp;
            info.EnvironmentVariables["TMP"] = backendTemp;

            process = new Process { StartInfo = info, EnableRaisingEvents = true };
            process.OutputDataReceived += Receive;
            process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
            {
                if (e.Data != null) StartupDiagnostics.Write("Python stderr: " + e.Data);
            };
            process.Exited += delegate
            {
                bool unexpected;
                lock (gate) unexpected = !stopping;
                if (unexpected) Fault("Python backend exited.");
            };
            StartupDiagnostics.Write("Backend start: process.Start");
            process.Start();
            StartupDiagnostics.Write("Backend start: attach stdin");
            input = new StreamWriter(process.StandardInput.BaseStream, new UTF8Encoding(false));
            input.AutoFlush = true;
            StartupDiagnostics.Write("Backend start: begin stdout reader");
            process.BeginOutputReadLine();
            StartupDiagnostics.Write("Backend start: begin stderr reader");
            process.BeginErrorReadLine();
            StartupDiagnostics.Write((frozen ? "Packaged" : "Python") + " backend started: pid=" + process.Id + "; start completed");
        }

        // Windows argv quoting, including a directory ending in a backslash.
        private static string QuoteArgument(string value)
        {
            StringBuilder quoted = new StringBuilder("\"");
            int slashes = 0;
            foreach (char character in value)
            {
                if (character == '\\') { slashes++; continue; }
                if (character == '"') quoted.Append('\\', slashes * 2 + 1);
                else quoted.Append('\\', slashes);
                quoted.Append(character);
                slashes = 0;
            }
            return quoted.Append('\\', slashes * 2).Append('"').ToString();
        }

        internal async Task<object> CallAsync(string method, object[] args, int timeoutMilliseconds = 30000)
        {
            long id = Interlocked.Increment(ref sequence);
            TaskCompletionSource<object> completion =
                new TaskCompletionSource<object>(TaskCreationOptions.RunContinuationsAsynchronously);
            lock (gate)
            {
                if (stopping || unavailable || process == null)
                    return WireJson.Error("E_IO", "本地服务已断开，请重新启动程序");
                if (pending.Count >= 64) return WireJson.Error("E_BUSY", "本地服务请求过多，请稍后重试");
                pending.Add(id, completion);
            }
            StartupDiagnostics.Write("Backend call begin: method=" + method);
            Send(id, method, args);
            StartupDiagnostics.Write("Backend call sent: method=" + method);
            using (CancellationTokenSource timeout = new CancellationTokenSource())
            {
                Task winner = await Task.WhenAny(completion.Task, Task.Delay(timeoutMilliseconds, timeout.Token));
                if (winner != completion.Task)
                {
                    StartupDiagnostics.Write("Python call timed out: method=" + method);
                    Finish(id, WireJson.Error("E_IO", "本地服务响应超时，请检查构建状态后重试"));
                }
                timeout.Cancel();
                return await completion.Task;
            }
        }

        private async void Send(long id, string method, object[] args)
        {
            try
            {
                string line = WireJson.Encode(new { id = id, method = method, args = args });
                StartupDiagnostics.Write("Backend write waiting: method=" + method);
                await writer.WaitAsync().ConfigureAwait(false);
                StartupDiagnostics.Write("Backend write lock acquired: method=" + method);
                try
                {
                    lock (gate) { if (stopping || unavailable || !pending.ContainsKey(id)) return; }
                    StartupDiagnostics.Write("Backend write begin: method=" + method);
                    await input.WriteLineAsync(line).ConfigureAwait(false);
                    StartupDiagnostics.Write("Backend write completed: method=" + method);
                }
                finally { writer.Release(); }
            }
            catch (Exception exception)
            {
                // Never log line, args, or exception messages containing user data.
                StartupDiagnostics.Write("Python send failed: " + exception.GetType().Name);
                Finish(id, WireJson.Error("E_IO", "无法向本地服务发送请求"));
            }
        }

        private void Receive(object sender, DataReceivedEventArgs e)
        {
            if (e.Data == null) return;
            try
            {
                Dictionary<string, object> response = WireJson.Decode(e.Data);
                object idValue, resultValue;
                if (!response.TryGetValue("id", out idValue) || idValue == null
                    || !response.TryGetValue("result", out resultValue))
                    throw new InvalidDataException("Incomplete backend response.");
                long id = Convert.ToInt64(idValue);
                Dictionary<string, object> result = resultValue as Dictionary<string, object>;
                object ok;
                if (result == null || !result.TryGetValue("ok", out ok) || !(ok is bool))
                    throw new InvalidDataException("Invalid backend envelope.");
                Finish(id, result);
            }
            catch (Exception exception)
            {
                Fault("Python protocol error: " + exception.GetType().Name);
            }
        }

        private void Finish(long id, object result)
        {
            TaskCompletionSource<object> completion;
            lock (gate)
            {
                if (!pending.TryGetValue(id, out completion)) return;
                pending.Remove(id);
            }
            completion.TrySetResult(result);
        }

        private void CompletePending(object result)
        {
            TaskCompletionSource<object>[] completions;
            lock (gate)
            {
                completions = new List<TaskCompletionSource<object>>(pending.Values).ToArray();
                pending.Clear();
            }
            foreach (TaskCompletionSource<object> completion in completions) completion.TrySetResult(result);
        }

        private void Fault(string reason)
        {
            lock (gate)
            {
                if (stopping || unavailable) return;
                unavailable = true;
            }
            StartupDiagnostics.Write(reason);
            CompletePending(WireJson.Error("E_IO", "本地服务已断开，请重新启动程序"));
            Action handler = Disconnected;
            if (handler != null) handler();
        }

        internal Task StopAsync()
        {
            lock (gate)
            {
                if (shutdown == null) shutdown = StopCoreAsync();
                return shutdown;
            }
        }

        private async Task StopCoreAsync()
        {
            stopping = true;
            CompletePending(WireJson.Error("E_IO", "本地服务正在关闭"));
            if (process == null) return;
            try { if (input != null) input.BaseStream.Close(); }
            catch (Exception) { }
            await Task.Run(delegate
            {
                try
                {
                    if (!process.WaitForExit(3500))
                    {
                        StartupDiagnostics.Write("Python shutdown exceeded grace period; terminating backend.");
                        process.Kill();
                        process.WaitForExit(1000);
                    }
                    StartupDiagnostics.Write("Python backend stopped.");
                }
                catch (InvalidOperationException) { }
            });
        }

        public void Dispose()
        {
            if (process != null) process.Dispose();
        }
    }
}
