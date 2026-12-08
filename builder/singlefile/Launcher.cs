using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32.SafeHandles;

[assembly: TargetFramework(".NETFramework,Version=v4.8")]

namespace OneShot.SingleFile
{
    internal static class Launcher
    {
        private static readonly byte[] Magic = Encoding.ASCII.GetBytes("ONESHOT-SFX-V1\0\0");
        private const long MaximumExpanded = 2L * 1024 * 1024 * 1024;
        private const int MaximumOwnedRootLength = 180;
        private static string owned, ownerToken;
        private static string stage = "startup";

        [STAThread]
        private static int Main(string[] args)
        {
            // Single-file distribution has no adjacent .exe.config. Set these
            // before any managed path I/O; native file handles cover self-read.
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (Preparation preparation = new Preparation())
            {
                preparation.Shown += async delegate
                {
                    try
                    {
                        Environment.ExitCode = await Task.Run(delegate { return Run(args, preparation); });
                    }
                    catch (OperationCanceledException) { Environment.ExitCode = 2; }
                    catch (Exception exception)
                    {
                        Environment.ExitCode = 1;
                        WriteLaunchFailure(exception);
                        MessageBox.Show(preparation, "任务程序未能启动。\n\n" + exception.Message +
                            "\n\n步骤：" + stage + "\n" + exception.GetType().Name + " / 0x" + exception.HResult.ToString("X8") +
                            (exception is Win32Exception ? " / Win32=" + ((Win32Exception)exception).NativeErrorCode : ""),
                            "OneShot", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    finally { preparation.Finished = true; preparation.Close(); }
                };
                Application.Run(preparation);
            }
            return Environment.ExitCode;
        }

        private static int Run(string[] args, Preparation preparation)
        {
            CancellationToken cancel = preparation.Cancellation.Token;
            string original = Native.ExecutablePath();
            try
            {
                stage = "read embedded task";
                using (FileStream source = Native.ReadFile(original))
                {
                    if (source.Length < 67) throw new InvalidDataException("单文件任务不完整，请重新获取。");
                    byte[] footer = new byte[64];
                    source.Position = source.Length - footer.Length;
                    ReadExactly(source, footer);
                    for (int i = 0; i < Magic.Length; i++)
                        if (footer[i] != Magic[i]) throw new InvalidDataException("单文件任务格式无效。");
                    ulong start = BitConverter.ToUInt64(footer, 16), length = BitConverter.ToUInt64(footer, 24);
                    if (start < 2 || length < 1 || start > (ulong)source.Length ||
                        length > (ulong)source.Length || start + length != (ulong)source.Length - 64)
                        throw new InvalidDataException("单文件任务数据边界无效。");
                    using (SliceStream payload = new SliceStream(source, (long)start, (long)length))
                    {
                        stage = "verify embedded digest";
                        preparation.Status("正在检查任务文件…");
                        using (SHA256 hash = SHA256.Create())
                        {
                            byte[] buffer = new byte[1024 * 1024];
                            int read;
                            while ((read = payload.Read(buffer, 0, buffer.Length)) != 0)
                            {
                                cancel.ThrowIfCancellationRequested();
                                hash.TransformBlock(buffer, 0, read, null, 0);
                            }
                            hash.TransformFinalBlock(new byte[0], 0, 0);
                            int mismatch = 0;
                            for (int i = 0; i < 32; i++) mismatch |= hash.Hash[i] ^ footer[32 + i];
                            if (mismatch != 0) throw new InvalidDataException("任务文件校验失败，请重新获取。");
                        }
                        payload.Position = 0;
                        using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read, true))
                        {
                            stage = "validate embedded package";
                            Validate(archive);
                            cancel.ThrowIfCancellationRequested();
                            stage = "create private task directory";
                            owned = CreateOwned(original);
                            preparation.Status("正在准备任务…");
                            stage = "extract embedded package";
                            Extract(archive, owned, cancel);
                        }
                    }
                }
                cancel.ThrowIfCancellationRequested();
                string root = Path.Combine(owned, "OneShot");
                string runtime = Path.Combine(root, "runtime", "webview2");
                stage = "prepare bundled browser";
                if (Directory.Exists(Native.PathName(runtime))) AllowBrowserContainer(runtime);
                stage = "locate receiver executable";
                string executable = Path.Combine(root, "OneShot.exe");
                if (!File.Exists(Native.PathName(executable))) throw new InvalidDataException("任务缺少启动程序。");
                List<string> forwarded = new List<string>(args);
                stage = "choose automatic directories";
                if (!HasOption(args, "--run-dir"))
                {
                    forwarded.Add("--run-dir");
                    forwarded.Add(ChooseWritable(original, "receiver-runs", false));
                }
                if (!HasOption(args, "--output-dir"))
                {
                    forwarded.Add("--output-dir");
                    forwarded.Add(ChooseWritable(original, null, true));
                }
                cancel.ThrowIfCancellationRequested();
                preparation.BeginInvoke(new Action(preparation.Hide));
                stage = "start receiver";
                string runDirectory = OptionValue(forwarded, "--run-dir");
                HashSet<string> existingSessions = SessionDirectories(runDirectory);
                int exitCode = Native.RunOwned(executable, owned, forwarded.ToArray(), original);
                if (exitCode == 0) CleanupCompletedSession(runDirectory, existingSessions);
                return exitCode;
            }
            finally { CleanupOwned(); }
        }

        private static void WriteLaunchFailure(Exception exception)
        {
            string body = "Step: " + stage + "\r\nType: " + exception.GetType().Name +
                "\r\nHRESULT: 0x" + exception.HResult.ToString("X8") +
                "\r\nMessage: " + exception.Message + "\r\n\r\n" + exception;
            List<string> paths = new List<string>();
            try { paths.Add(Path.Combine(Path.GetDirectoryName(Native.ExecutablePath()), "OneShot-launch-error.txt")); }
            catch (Exception) { }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!String.IsNullOrEmpty(local))
                paths.Add(Path.Combine(local, "OneShot", "logs", "launcher-error.txt"));
            foreach (string path in paths)
            {
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    File.WriteAllText(path, body, new UTF8Encoding(false));
                }
                catch (Exception) { }
            }
        }

        private static bool HasOption(string[] args, string option)
        {
            foreach (string value in args) if (value == option) return true;
            return false;
        }

        private static string OptionValue(IEnumerable<string> args, string option)
        {
            bool found = false;
            foreach (string value in args)
            {
                if (found) return value;
                if (value == option) found = true;
            }
            return null;
        }

        private static HashSet<string> SessionDirectories(string runDirectory)
        {
            HashSet<string> names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (String.IsNullOrEmpty(runDirectory) || !Directory.Exists(Native.PathName(runDirectory))) return names;
            foreach (string path in Directory.EnumerateDirectories(Native.PathName(runDirectory)))
                names.Add(Path.GetFileName(path));
            return names;
        }

        private static void CleanupCompletedSession(string runDirectory, HashSet<string> existing)
        {
            if (String.IsNullOrEmpty(runDirectory) || !Directory.Exists(Native.PathName(runDirectory))) return;
            List<string> created = new List<string>();
            foreach (string path in Directory.EnumerateDirectories(Native.PathName(runDirectory)))
                if (!existing.Contains(Path.GetFileName(path))) created.Add(path);
            if (created.Count != 1) return;
            string install = Path.Combine(created[0], "install");
            string marker = Path.Combine(install, ".oneshot-executor-owner.json");
            if (!Directory.Exists(Native.PathName(install)) || !File.Exists(Native.PathName(marker))) return;
            try
            {
                // The receiver process has exited, so its files are no longer
                // held open. A link or replaced identity is left for diagnosis.
                CheckTree(install);
                Directory.Delete(Native.PathName(install), true);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private static void ReadExactly(Stream stream, byte[] data)
        {
            int offset = 0;
            while (offset < data.Length)
            {
                int read = stream.Read(data, offset, data.Length - offset);
                if (read == 0) throw new EndOfStreamException("任务文件被截断。");
                offset += read;
            }
        }

        private static void Validate(ZipArchive archive)
        {
            if (archive.Entries.Count == 0 || archive.Entries.Count > 10000)
                throw new InvalidDataException("任务文件数量无效。");
            HashSet<string> names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            HashSet<string> files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            long total = 0;
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                string name = entry.FullName.TrimEnd('/');
                string[] parts = name.Split('/');
                if (parts.Length < 1 || parts[0] != "OneShot" ||
                    (parts.Length == 1 && !entry.FullName.EndsWith("/", StringComparison.Ordinal)))
                    throw new InvalidDataException("任务必须只包含 OneShot 根目录。");
                foreach (string part in parts)
                {
                    string device = part.Split('.')[0].ToUpperInvariant();
                    if (part.Length == 0 || part == "." || part == ".." || part.EndsWith(".", StringComparison.Ordinal) ||
                        part.EndsWith(" ", StringComparison.Ordinal) || part.IndexOfAny("<>:\"\\|?*".ToCharArray()) >= 0 ||
                        device == "CON" || device == "PRN" || device == "AUX" || device == "NUL" ||
                        device == "CONIN$" || device == "CONOUT$" ||
                        ((device.StartsWith("COM", StringComparison.Ordinal) || device.StartsWith("LPT", StringComparison.Ordinal)) &&
                         device.Length == 4 && "123456789¹²³".IndexOf(device[3]) >= 0))
                        throw new InvalidDataException("任务包含不安全的路径。");
                    foreach (char character in part) if (character < 32) throw new InvalidDataException("任务路径包含控制字符。");
                }
                int mode = (entry.ExternalAttributes >> 16) & 0xF000;
                if (!names.Add(name) || (entry.ExternalAttributes & 0x400) != 0 ||
                    (mode != 0 && mode != 0x8000 && mode != 0x4000))
                    throw new InvalidDataException("任务包含重复路径或链接。");
                if (!entry.FullName.EndsWith("/", StringComparison.Ordinal)) files.Add(name);
                if (entry.Length < 0 || entry.Length > 512L * 1024 * 1024 ||
                    total > MaximumExpanded - entry.Length)
                    throw new InvalidDataException("任务解压大小超过限制。");
                total += entry.Length;
            }
            foreach (string name in names)
            {
                int slash = name.IndexOf('/');
                while (slash >= 0)
                {
                    if (files.Contains(name.Substring(0, slash))) throw new InvalidDataException("任务文件与目录冲突。");
                    slash = name.IndexOf('/', slash + 1);
                }
            }
            if (!files.Contains("OneShot/OneShot.exe")) throw new InvalidDataException("任务缺少启动程序。");
            foreach (string name in new[] { "runtime/vcruntime140.dll", "runtime/vcruntime140_1.dll", "runtime/vc-runtime.json" })
                if (!files.Contains("OneShot/" + name))
                    throw new InvalidDataException("任务缺少随包 VC++ 运行库，请重新取得完整程序。无需安装系统 VC++ 运行时。");
            if (files.Contains("OneShot/runtime/worker/OneShotWindowsUseWorker.exe"))
                foreach (string name in new[] { "vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json" })
                    if (!files.Contains("OneShot/runtime/worker/" + name))
                        throw new InvalidDataException("任务缺少随包 VC++ 运行库，请重新取得完整程序。无需安装系统 VC++ 运行时。");
        }

        private static void Extract(ZipArchive archive, string destination, CancellationToken cancel)
        {
            byte[] buffer = new byte[1024 * 1024];
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                cancel.ThrowIfCancellationRequested();
                string target = Path.Combine(destination, entry.FullName.Replace('/', Path.DirectorySeparatorChar));
                if (entry.FullName.EndsWith("/", StringComparison.Ordinal)) Directory.CreateDirectory(Native.PathName(target));
                else
                {
                    Directory.CreateDirectory(Native.PathName(Path.GetDirectoryName(target)));
                    using (Stream input = entry.Open())
                    using (FileStream output = Native.NewFile(target))
                    {
                        long size = 0;
                        int count;
                        while ((count = input.Read(buffer, 0, buffer.Length)) != 0)
                        {
                            cancel.ThrowIfCancellationRequested();
                            size += count;
                            if (size > entry.Length) throw new InvalidDataException("任务文件实际大小不符。");
                            output.Write(buffer, 0, count);
                        }
                        if (size != entry.Length) throw new InvalidDataException("任务文件被截断。");
                    }
                }
            }
        }

        private static IEnumerable<string> TemporaryCandidates(string original)
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!String.IsNullOrEmpty(local)) yield return Path.Combine(local, "OneShot", "tmp");
            string low = Native.LocalLowDirectory();
            if (!String.IsNullOrEmpty(low)) yield return low;
            yield return Path.GetTempPath();
            yield return Path.Combine(Path.GetDirectoryName(original), ".oneshot-tmp");
        }

        private static string CreateOwned(string original)
        {
            List<string> failures = new List<string>();
            foreach (string candidate in TemporaryCandidates(original))
            {
                string token = Guid.NewGuid().ToString("N");
                string directory = Path.GetFullPath(Path.Combine(candidate, "os-sfx-" + token));
                // Receiver creates os-rx-<12hex> below child TEMP, then Python
                // expands below it. Do not let a deep inherited TEMP/source
                // folder recreate the startup MAX_PATH failure.
                failures.Add("尝试 " + directory + "（长度 " + directory.Length + "）");
                if (directory.Length > MaximumOwnedRootLength || directory.StartsWith("\\\\?\\", StringComparison.Ordinal))
                {
                    failures.Add("跳过 " + directory + "：路径超过临时目录预算");
                    continue;
                }
                try
                {
                    CheckAncestors(candidate);
                    Directory.CreateDirectory(Native.PathName(candidate));
                    Native.CreateFreshDirectory(directory);
                    using (FileStream marker = Native.NewFile(Path.Combine(directory, ".owned")))
                    {
                        byte[] value = Encoding.ASCII.GetBytes(token);
                        marker.Write(value, 0, value.Length);
                    }
                    ownerToken = token;
                    return directory;
                }
                catch (IOException exception)
                {
                    Win32Exception native = exception.InnerException as Win32Exception;
                    failures.Add(candidate + ": " + exception.GetType().Name +
                        (native == null ? "" : " / Win32=" + native.NativeErrorCode) + " / " + exception.Message);
                }
                catch (UnauthorizedAccessException exception)
                {
                    failures.Add(candidate + ": " + exception.GetType().Name + " / " + exception.Message);
                }
                catch (Exception exception)
                {
                    failures.Add(candidate + ": " + exception.GetType().Name + " / 0x" +
                        exception.HResult.ToString("X8") + " / " + exception.Message);
                }
            }
            throw new IOException("没有可写的任务临时目录。尝试结果：" + String.Join("；", failures));
        }

        private static bool Writable(string directory)
        {
            if (String.IsNullOrEmpty(directory)) return false;
            string probe = Path.Combine(directory, ".oneshot-probe-" + Guid.NewGuid().ToString("N"));
            try
            {
                CheckAncestors(directory);
                if (!Directory.Exists(Native.PathName(directory))) return false;
                using (FileStream stream = Native.NewFile(probe)) { }
                File.Delete(Native.PathName(probe));
                return true;
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            finally { try { File.Delete(Native.PathName(probe)); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
        }

        private static string ChooseWritable(string original, string suffix, bool report)
        {
            List<string> candidates = new List<string>();
            if (report) candidates.Add(Path.GetDirectoryName(original));
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!report && !String.IsNullOrEmpty(local)) candidates.Add(local);
            candidates.Add(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments));
            candidates.Add(Path.GetDirectoryName(original));
            foreach (string candidate in candidates)
                if (Writable(candidate)) return suffix == null ? candidate : Path.Combine(candidate, "OneShot", suffix);
            throw new IOException("没有可写的任务或记录保存目录。");
        }

        private static void CheckAncestors(string directory)
        {
            for (DirectoryInfo parent = new DirectoryInfo(Native.PathName(Path.GetFullPath(directory))); parent != null; parent = parent.Parent)
                if (parent.Exists && (parent.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("任务目录不能包含链接或目录联接。");
        }

        private static void CheckTree(string directory)
        {
            if ((File.GetAttributes(Native.PathName(directory)) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("任务目录被替换为链接，已保留。");
            foreach (string child in Directory.EnumerateFileSystemEntries(Native.PathName(directory)))
            {
                FileAttributes attributes = File.GetAttributes(child);
                if ((attributes & FileAttributes.ReparsePoint) != 0) throw new IOException("任务目录包含链接，已保留。");
                if ((attributes & FileAttributes.Directory) != 0) CheckTree(child);
            }
        }

        private static void AllowBrowserContainer(string runtime)
        {
            // Only this invocation's fresh runtime subtree is touched. Fixed
            // WebView2 on Windows 10 requires these two AppContainer identities.
            CheckTree(runtime);
            DirectorySecurity access = Directory.GetAccessControl(Native.PathName(runtime));
            foreach (string identity in new[] { "S-1-15-2-1", "S-1-15-2-2" })
                access.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(identity),
                    FileSystemRights.ReadAndExecute | FileSystemRights.Synchronize,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
                    PropagationFlags.None, AccessControlType.Allow));
            Directory.SetAccessControl(Native.PathName(runtime), access);
        }

        private static void CleanupOwned()
        {
            if (owned == null || ownerToken == null || Path.GetFileName(owned) != "os-sfx-" + ownerToken) return;
            for (int attempt = 0; attempt < 20; attempt++)
            {
                try
                {
                    if (!Directory.Exists(Native.PathName(owned))) return;
                    CheckAncestors(owned);
                    if (File.ReadAllText(Native.PathName(Path.Combine(owned, ".owned"))) != ownerToken) return;
                    CheckTree(owned);
                    Directory.Delete(Native.PathName(owned), true);
                    return;
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                Thread.Sleep(200);
            }
        }
    }

    internal sealed class Preparation : Form
    {
        internal readonly CancellationTokenSource Cancellation = new CancellationTokenSource();
        internal bool Finished;
        private readonly Label label = new Label();
        internal Preparation()
        {
            Text = "OneShot";
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = MinimizeBox = false;
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(360, 112);
            label.Text = "正在准备任务…"; label.SetBounds(20, 20, 320, 30);
            Button cancel = new Button { Text = "取消" };
            cancel.SetBounds(260, 66, 80, 28);
            cancel.Click += delegate { Cancellation.Cancel(); cancel.Enabled = false; };
            Controls.Add(label); Controls.Add(cancel);
            FormClosing += delegate(object sender, FormClosingEventArgs e)
            { if (!Finished) { e.Cancel = true; Cancellation.Cancel(); } };
        }
        internal void Status(string text)
        { if (IsHandleCreated) BeginInvoke(new Action(delegate { label.Text = text; })); }
    }

    internal sealed class SliceStream : Stream
    {
        private readonly Stream source;
        private readonly long offset, length;
        private long position;
        internal SliceStream(Stream source, long offset, long length) { this.source = source; this.offset = offset; this.length = length; }
        public override bool CanRead { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override bool CanSeek { get { return true; } }
        public override long Length { get { return length; } }
        public override long Position { get { return position; } set { Seek(value, SeekOrigin.Begin); } }
        public override int Read(byte[] buffer, int start, int count)
        {
            source.Position = offset + position;
            int read = source.Read(buffer, start, (int)Math.Min(count, length - position));
            position += read; return read;
        }
        public override long Seek(long value, SeekOrigin origin)
        {
            long target = origin == SeekOrigin.Begin ? value : origin == SeekOrigin.Current ? position + value : origin == SeekOrigin.End ? length + value : -1;
            if (target < 0 || target > length) throw new IOException("Payload seek outside bounds.");
            return position = target;
        }
        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int start, int count) { throw new NotSupportedException(); }
    }

    internal static class Native
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetModuleFileName(IntPtr module, StringBuilder path, int size);
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHGetKnownFolderPath(ref Guid folder, uint flags, IntPtr token, out IntPtr path);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool CreateDirectory(string path, IntPtr security);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool CreateProcess(string application, StringBuilder command, IntPtr processSecurity, IntPtr threadSecurity,
            bool inherit, uint flags, string environment, string currentDirectory, ref StartupInfo startup, out ProcessInfo process);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr CreateJobObject(IntPtr security, string name);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr job, int kind, IntPtr info, uint length);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern uint WaitForSingleObject(IntPtr value, uint milliseconds);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool GetExitCodeProcess(IntPtr process, out uint exitCode);
        [DllImport("kernel32.dll")] private static extern bool TerminateProcess(IntPtr process, uint exitCode);
        [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] private struct StartupInfo
        { internal uint cb; internal string reserved, desktop, title; internal uint x, y, xSize, ySize, xCount, yCount, fill, flags; internal ushort show, reservedSize; internal IntPtr reservedData, input, output, error; }
        [StructLayout(LayoutKind.Sequential)] private struct ProcessInfo { internal IntPtr process, thread; internal uint pid, tid; }
        [StructLayout(LayoutKind.Sequential)] private struct BasicLimits
        { internal long processTime, jobTime; internal uint flags; internal UIntPtr minimum, maximum; internal uint active; internal UIntPtr affinity; internal uint priority, scheduling; }
        [StructLayout(LayoutKind.Sequential)] private struct IoCounters { internal ulong readCount, writeCount, otherCount, readBytes, writeBytes, otherBytes; }
        [StructLayout(LayoutKind.Sequential)] private struct ExtendedLimits
        { internal BasicLimits basic; internal IoCounters io; internal UIntPtr processMemory, jobMemory, peakProcess, peakJob; }

        internal static string ExecutablePath()
        {
            StringBuilder path = new StringBuilder(32768);
            uint result = GetModuleFileName(IntPtr.Zero, path, path.Capacity);
            if (result == 0 || result >= path.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error());
            return path.ToString();
        }
        internal static string LocalLowDirectory()
        {
            Guid folder = new Guid("A520A1A4-1780-4FF6-BD18-167343C5AF16");
            IntPtr path;
            if (SHGetKnownFolderPath(ref folder, 0, IntPtr.Zero, out path) != 0) return null;
            try { return Marshal.PtrToStringUni(path); }
            finally { Marshal.FreeCoTaskMem(path); }
        }
        internal static string PathName(string value)
        {
            if (value.StartsWith("\\\\?\\", StringComparison.Ordinal)) return value;
            string full = Path.GetFullPath(value);
            return full.StartsWith("\\\\", StringComparison.Ordinal) ? "\\\\?\\UNC\\" + full.Substring(2) : "\\\\?\\" + full;
        }
        private static FileStream Open(string path, bool create)
        {
            SafeFileHandle handle = CreateFile(PathName(path), create ? 0x40000000u : 0x80000000u,
                create ? 0u : 1u, IntPtr.Zero, create ? 1u : 3u, 0x80, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastWin32Error(); handle.Dispose();
                if (error == 5) throw new UnauthorizedAccessException("The task directory is not writable.");
                throw new IOException("Cannot open task file.", new Win32Exception(error));
            }
            try { return new FileStream(handle, create ? FileAccess.Write : FileAccess.Read, 1024 * 1024); }
            catch { handle.Dispose(); throw; }
        }
        internal static FileStream ReadFile(string path) { return Open(path, false); }
        internal static FileStream NewFile(string path) { return Open(path, true); }
        internal static void CreateFreshDirectory(string path)
        { if (!CreateDirectory(PathName(path), IntPtr.Zero)) throw new IOException("Cannot create private task directory.", new Win32Exception(Marshal.GetLastWin32Error())); }
        internal static string Quote(string value)
        {
            StringBuilder result = new StringBuilder("\""); int slashes = 0;
            foreach (char character in value)
            {
                if (character == '\\') { slashes++; continue; }
                result.Append('\\', character == '"' ? slashes * 2 + 1 : slashes); result.Append(character); slashes = 0;
            }
            return result.Append('\\', slashes * 2).Append('"').ToString();
        }
        internal static int RunOwned(string executable, string directory, string[] args, string original)
        {
            if (directory.StartsWith("\\\\?\\", StringComparison.Ordinal) || directory.Length >= 248 ||
                !Directory.Exists(PathName(directory))) throw new IOException("Task startup directory is invalid.");
            SortedDictionary<string, string> environment = new SortedDictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (DictionaryEntry entry in Environment.GetEnvironmentVariables()) environment[(string)entry.Key] = (string)entry.Value;
            environment["ONESHOT_ORIGINAL_EXE"] = original;
            string temporary = Path.Combine(Path.GetDirectoryName(directory),
                "t-" + Guid.NewGuid().ToString("N").Substring(0, 12));
            Directory.CreateDirectory(PathName(temporary));
            environment["TEMP"] = temporary;
            environment["TMP"] = temporary;
            StringBuilder block = new StringBuilder();
            foreach (KeyValuePair<string, string> entry in environment) block.Append(entry.Key).Append('=').Append(entry.Value).Append('\0');
            block.Append('\0');
            StringBuilder command = new StringBuilder(Quote(executable));
            foreach (string argument in args) command.Append(' ').Append(Quote(argument));
            StartupInfo startup = new StartupInfo { cb = (uint)Marshal.SizeOf(typeof(StartupInfo)) };
            ProcessInfo process = new ProcessInfo(); IntPtr job = IntPtr.Zero;
            bool resumed = false;
            try
            {
                // A stale or extended-length lpCurrentDirectory can produce
                // ERROR_DIRECTORY in Windows Sandbox even when every product
                // path is absolute. Inheriting the preparation process's valid
                // current directory avoids that host-specific failure.
                if (!CreateProcess(executable, command, IntPtr.Zero, IntPtr.Zero, false, 4 | 0x400,
                    block.ToString(), null, ref startup, out process))
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateProcessW: unable to start the task window.");
                job = CreateJobObject(IntPtr.Zero, null);
                if (job == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
                // Keep the receiver owned by the launcher while allowing
                // Chromium's renderer subprocesses to leave this Job. A
                // kill-on-close-only Job can produce RenderProcessExited /
                // LaunchFailed before the WebView has rendered.
                ExtendedLimits limits = new ExtendedLimits();
                limits.basic.flags = 0x3000; // KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK
                int size = Marshal.SizeOf(typeof(ExtendedLimits)); IntPtr pointer = Marshal.AllocHGlobal(size);
                try
                {
                    Marshal.StructureToPtr(limits, pointer, false);
                    if (!SetInformationJobObject(job, 9, pointer, (uint)size) || !AssignProcessToJobObject(job, process.process))
                        throw new Win32Exception(Marshal.GetLastWin32Error());
                }
                finally { Marshal.FreeHGlobal(pointer); }
                if (ResumeThread(process.thread) == UInt32.MaxValue) throw new Win32Exception(Marshal.GetLastWin32Error());
                resumed = true;
                if (WaitForSingleObject(process.process, UInt32.MaxValue) != 0) throw new Win32Exception(Marshal.GetLastWin32Error());
                uint code; if (!GetExitCodeProcess(process.process, out code)) throw new Win32Exception(Marshal.GetLastWin32Error());
                return unchecked((int)code);
            }
            finally
            {
                if (!resumed && process.process != IntPtr.Zero) TerminateProcess(process.process, 1);
                if (job != IntPtr.Zero) CloseHandle(job);
                if (process.thread != IntPtr.Zero) CloseHandle(process.thread);
                if (process.process != IntPtr.Zero) CloseHandle(process.process);
                for (int attempt = 0; attempt < 20 && Directory.Exists(temporary); attempt++)
                {
                    try { Directory.Delete(Native.PathName(temporary), true); }
                    catch (IOException) { Thread.Sleep(100); }
                    catch (UnauthorizedAccessException) { Thread.Sleep(100); }
                }
            }
        }
    }
}
