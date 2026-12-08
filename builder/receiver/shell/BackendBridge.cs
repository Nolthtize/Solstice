using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace OneShot.Receiver
{
    internal static class Json
    {
        private static JavaScriptSerializer Serializer()
        {
            return new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024, RecursionLimit = 100 };
        }
        internal static string Encode(object value) { return Serializer().Serialize(value); }
        internal static Dictionary<string, object> Decode(string value)
        {
            Dictionary<string, object> result = Serializer().DeserializeObject(value) as Dictionary<string, object>;
            if (result == null) throw new InvalidDataException("Expected a JSON object.");
            return result;
        }
        internal static string Text(Dictionary<string, object> value, string key)
        {
            object item;
            return value != null && value.TryGetValue(key, out item) ? item as string : null;
        }
        internal static Dictionary<string, object> Object(Dictionary<string, object> value, string key)
        {
            object item;
            return value != null && value.TryGetValue(key, out item) ? item as Dictionary<string, object> : null;
        }
        internal static bool Success(Dictionary<string, object> value)
        {
            object ok;
            return value.TryGetValue("ok", out ok) && ok is bool && (bool)ok;
        }
        internal static Dictionary<string, object> Error(string code, string message)
        {
            return new Dictionary<string, object> { { "ok", false }, { "error", new { code = code, message = message } } };
        }
        internal static Dictionary<string, object> Ok(object data)
        {
            return new Dictionary<string, object> { { "ok", true }, { "data", data } };
        }
    }

    // This Job owns only the backend started by this window and its descendants.
    // Normal shutdown uses EOF and waits for reporting/worker cleanup first.
    internal sealed class OwnedJob : IDisposable
    {
        private IntPtr handle;
        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits
        {
            internal long PerProcessUserTimeLimit, PerJobUserTimeLimit;
            internal uint LimitFlags;
            internal UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
            internal uint ActiveProcessLimit;
            internal UIntPtr Affinity;
            internal uint PriorityClass, SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct IoCounters
        {
            internal ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
            internal ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            internal BasicLimits BasicLimitInformation;
            internal IoCounters IoInfo;
            internal UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
        }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(IntPtr job, int informationClass, IntPtr information, uint size);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr handle);

        internal OwnedJob(Process process)
        {
            handle = CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            ExtendedLimits limits = new ExtendedLimits();
            limits.BasicLimitInformation.LimitFlags = 0x2000; // KILL_ON_JOB_CLOSE
            int size = Marshal.SizeOf(typeof(ExtendedLimits));
            IntPtr pointer = Marshal.AllocHGlobal(size);
            try
            {
                Marshal.StructureToPtr(limits, pointer, false);
                if (!SetInformationJobObject(handle, 9, pointer, (uint)size) ||
                    !AssignProcessToJobObject(handle, process.Handle))
                    throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            }
            catch { Dispose(); throw; }
            finally { Marshal.FreeHGlobal(pointer); }
        }
        public void Dispose()
        {
            if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; }
        }
    }

    internal sealed class BackendBridge : IDisposable
    {
        private readonly object gate = new object();
        private readonly SemaphoreSlim writer = new SemaphoreSlim(1, 1);
        private readonly Dictionary<string, TaskCompletionSource<Dictionary<string, object>>> pending =
            new Dictionary<string, TaskCompletionSource<Dictionary<string, object>>>();
        private Process process;
        private StreamWriter input;
        private OwnedJob job;
        private bool stopping, unavailable;
        private long sequence;
        private Task shutdown;
        internal event Action<Dictionary<string, object>> EventReceived;
        internal event Action Disconnected;
        internal bool Started { get { return process != null; } }
        internal int ProcessId { get { return process == null ? 0 : process.Id; } }

        internal void Start(Options options, string projectRoot, string scratch)
        {
            string frozen = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtime", "OneShotReceiverBackend.exe");
            string python = projectRoot == null ? null : Path.Combine(projectRoot, "tests", ".venv", "Scripts", "python.exe");
            if (python != null && !File.Exists(python)) python = Path.Combine(projectRoot, ".runtime", "build-env", "Scripts", "python.exe");
            bool packaged = File.Exists(frozen);
            if (!packaged && (python == null || !File.Exists(python)))
                throw new FileNotFoundException("Missing runtime/OneShotReceiverBackend.exe and development Python runtime.");
            if (packaged)
                foreach (string name in new[] { "vcruntime140.dll", "vcruntime140_1.dll" })
                    if (!File.Exists(Path.Combine(Path.GetDirectoryName(frozen), name)))
                        throw new FileNotFoundException("接收端缺少随包 VC++ 运行库，请重新取得完整程序。无需安装系统 VC++ 运行时。",
                            Path.Combine(Path.GetDirectoryName(frozen), name));
            ProcessStartInfo info = new ProcessStartInfo(packaged ? frozen : python);
            info.Arguments = packaged ? "" : "-u -B -m builder.executor.receiver";
            info.Arguments += " --package " + Quote(options.Package) + " --engine " + Quote(options.Engine);
            info.Arguments += " --temporary-dir " + Quote(scratch);
            if (options.RunDirectory != null) info.Arguments += " --run-dir " + Quote(options.RunDirectory);
            if (options.OutputDirectory != null) info.Arguments += " --output-dir " + Quote(options.OutputDirectory);
            info.WorkingDirectory = packaged ? AppDomain.CurrentDomain.BaseDirectory : projectRoot;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardInput = info.RedirectStandardOutput = info.RedirectStandardError = true;
            info.StandardOutputEncoding = new UTF8Encoding(false, true);
            info.StandardErrorEncoding = new UTF8Encoding(false, true);
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            info.EnvironmentVariables["PYTHON_DOTENV_DISABLED"] = "1";
            info.EnvironmentVariables["ANONYMIZED_TELEMETRY"] = "False";
            // The only extraction/cache directory belongs to this invocation.
            info.EnvironmentVariables["TEMP"] = scratch;
            info.EnvironmentVariables["TMP"] = scratch;
            process = new Process { StartInfo = info, EnableRaisingEvents = true };
            process.OutputDataReceived += Receive;
            // Drain diagnostics without persisting or reflecting third-party text.
            process.ErrorDataReceived += delegate { };
            process.Exited += delegate { lock (gate) { if (stopping) return; } Fault(); };
            process.Start();
            try { job = new OwnedJob(process); }
            catch
            {
                try { process.Kill(); process.WaitForExit(3000); } catch (Exception) { }
                throw;
            }
            input = new StreamWriter(process.StandardInput.BaseStream, new UTF8Encoding(false, true)) { AutoFlush = true };
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();
        }

        internal static string Quote(string value)
        {
            StringBuilder quoted = new StringBuilder("\"");
            int slashes = 0;
            foreach (char character in value)
            {
                if (character == '\\') { slashes++; continue; }
                quoted.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
                quoted.Append(character);
                slashes = 0;
            }
            return quoted.Append('\\', slashes * 2).Append('"').ToString();
        }

        internal async Task<Dictionary<string, object>> CallAsync(string method, object parameters, int timeoutMilliseconds = 0)
        {
            // A standard task contains thousands of signed runtime files.
            // Preview verifies them; start also creates a verified snapshot.
            // Keep ordinary control calls short while allowing bounded local
            // preparation on slower disks or a temporarily busy desktop.
            if (timeoutMilliseconds <= 0)
                timeoutMilliseconds = method == "preview" || method == "start" ? 180000 : 45000;
            string id = "native-" + Interlocked.Increment(ref sequence);
            TaskCompletionSource<Dictionary<string, object>> completion =
                new TaskCompletionSource<Dictionary<string, object>>(TaskCreationOptions.RunContinuationsAsynchronously);
            lock (gate)
            {
                if (stopping || unavailable || process == null) return Json.Error("E_IO", "执行服务已断开，请重新打开任务包。");
                if (pending.Count >= 32) return Json.Error("E_BUSY", "请求过多，请稍后重试。");
                pending.Add(id, completion);
            }
            try
            {
                await writer.WaitAsync().ConfigureAwait(false);
                try { await input.WriteLineAsync(Json.Encode(new { id = id, method = method, @params = parameters })).ConfigureAwait(false); }
                finally { writer.Release(); }
                Task winner = await Task.WhenAny(completion.Task, Task.Delay(timeoutMilliseconds)).ConfigureAwait(false);
                if (winner != completion.Task) Finish(id, Json.Error("E_IO", "执行服务响应超时，请等待收尾或停止任务。"));
            }
            catch (Exception) { Finish(id, Json.Error("E_IO", "无法连接执行服务。")); }
            return await completion.Task.ConfigureAwait(false);
        }

        private void Receive(object sender, DataReceivedEventArgs e)
        {
            if (e.Data == null) return;
            try
            {
                Dictionary<string, object> value = Json.Decode(e.Data);
                string id = Json.Text(value, "id");
                if (id != null) Finish(id, value);
                else if (Json.Text(value, "event") != null)
                {
                    Action<Dictionary<string, object>> handler = EventReceived;
                    if (handler != null) handler(value);
                }
                else Fault();
            }
            catch (Exception) { Fault(); }
        }
        private void Finish(string id, Dictionary<string, object> response)
        {
            TaskCompletionSource<Dictionary<string, object>> completion;
            lock (gate)
            {
                if (!pending.TryGetValue(id, out completion)) return;
                pending.Remove(id);
            }
            completion.TrySetResult(response);
        }
        private void Fault()
        {
            TaskCompletionSource<Dictionary<string, object>>[] calls;
            lock (gate)
            {
                if (unavailable || stopping) return;
                unavailable = true;
                calls = new List<TaskCompletionSource<Dictionary<string, object>>>(pending.Values).ToArray();
                pending.Clear();
            }
            foreach (TaskCompletionSource<Dictionary<string, object>> call in calls)
                call.TrySetResult(Json.Error("E_IO", "执行服务已断开，请保留现场。"));
            Action handler = Disconnected;
            if (handler != null) handler();
        }
        internal Task StopAsync()
        {
            lock (gate) { if (shutdown == null) shutdown = StopCoreAsync(); return shutdown; }
        }
        private async Task StopCoreAsync()
        {
            stopping = true;
            if (process == null) return;
            try { if (input != null) input.BaseStream.Close(); } catch (Exception) { }
            await Task.Run(delegate
            {
                try
                {
                    if (!process.WaitForExit(30000))
                    {
                        // Last-resort crash containment; never kill unrelated processes.
                        if (job != null) job.Dispose();
                        if (!process.WaitForExit(5000))
                        {
                            process.Kill();
                            if (!process.WaitForExit(3000)) throw new TimeoutException("Owned backend did not exit after cancellation and Job shutdown.");
                        }
                    }
                    // Do not use unbounded WaitForExit(): an inherited pipe can
                    // otherwise hold desktop shutdown even after this PID exits.
                }
                catch (InvalidOperationException) { }
            }).ConfigureAwait(false);
            TaskCompletionSource<Dictionary<string, object>>[] calls;
            lock (gate)
            {
                calls = new List<TaskCompletionSource<Dictionary<string, object>>>(pending.Values).ToArray();
                pending.Clear();
            }
            foreach (TaskCompletionSource<Dictionary<string, object>> call in calls)
                call.TrySetResult(Json.Error("E_IO", "执行服务已关闭。"));
        }
        public void Dispose()
        {
            if (job != null) job.Dispose();
            if (process != null) process.Dispose();
        }
    }
}
