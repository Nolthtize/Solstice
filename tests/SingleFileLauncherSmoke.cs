using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace OneShot.SingleFile
{
    // Compiled separately as a harmless payload process, or with Launcher.cs as
    // a same-assembly safety harness. No model/desktop execution is involved.
    internal static class SingleFileFixture
    {
        private static int Main(string[] args)
        {
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            string capture = Environment.GetEnvironmentVariable("ONESHOT_SINGLEFILE_CAPTURE");
            if (String.IsNullOrEmpty(capture)) return 99;
            using (StreamWriter output = new StreamWriter(capture, false, new UTF8Encoding(false)))
            {
                output.WriteLine(Encode(AppDomain.CurrentDomain.BaseDirectory));
                output.WriteLine(Encode(Directory.GetCurrentDirectory()));
                output.WriteLine(Encode(Environment.GetEnvironmentVariable("ONESHOT_ORIGINAL_EXE") ?? ""));
                output.WriteLine(Encode(Environment.GetEnvironmentVariable("TEMP") ?? ""));
                foreach (string argument in args) output.WriteLine(Encode(argument));
            }
            for (int i = 0; i + 1 < args.Length; i++)
            {
                if (args[i] == "--check-relative")
                {
                    string relative = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, args[i + 1]);
                    try { using (Native.ReadFile(relative)) { } }
                    catch (IOException) { return 98; }
                }
                if (args[i] == "--fixture-code") return Int32.Parse(args[i + 1]);
            }
            return 0;
        }
        private static string Encode(string value) { return Convert.ToBase64String(Encoding.UTF8.GetBytes(value)); }
    }

    internal static class SingleFileLauncherSmoke
    {
        private static object Invoke(string name, params object[] args)
        {
            try { return typeof(Launcher).GetMethod(name, BindingFlags.Static | BindingFlags.NonPublic).Invoke(null, args); }
            catch (TargetInvocationException exception) { throw exception.InnerException; }
        }
        private static MemoryStream Archive(string name, bool link = false, bool duplicate = false)
        {
            MemoryStream buffer = new MemoryStream();
            using (ZipArchive output = new ZipArchive(buffer, ZipArchiveMode.Create, true))
            {
                using (Stream entry = output.CreateEntry("OneShot/OneShot.exe").Open()) entry.WriteByte(1);
                foreach (string runtimeFile in new[] { "runtime/vcruntime140.dll", "runtime/vcruntime140_1.dll", "runtime/vc-runtime.json" })
                    using (Stream entry = output.CreateEntry("OneShot/" + runtimeFile).Open()) entry.WriteByte(1);
                ZipArchiveEntry item = output.CreateEntry(name);
                if (link) item.ExternalAttributes = unchecked((int)0xA1FF0000);
                using (Stream entry = item.Open()) entry.WriteByte(2);
                if (duplicate) using (Stream entry = output.CreateEntry(name.ToUpperInvariant()).Open()) entry.WriteByte(3);
            }
            buffer.Position = 0; return buffer;
        }
        private static int Main(string[] args)
        {
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            string[] unsafeNames = { "OneShot/../../escape", "OneShot/a:ads", "OneShot/CON.txt", "OneShot/trailing. ", "Other/file", "OneShot/a\\b" };
            int checks = 0;
            foreach (string name in unsafeNames)
            using (MemoryStream bytes = Archive(name))
            using (ZipArchive archive = new ZipArchive(bytes, ZipArchiveMode.Read))
            {
                try { Invoke("Validate", archive); return 1; }
                catch (InvalidDataException) { checks++; }
            }
            foreach (bool link in new[] { false, true })
            using (MemoryStream bytes = Archive("OneShot/data", link, !link))
            using (ZipArchive archive = new ZipArchive(bytes, ZipArchiveMode.Read))
            {
                try { Invoke("Validate", archive); return 2; }
                catch (InvalidDataException) { checks++; }
            }
            using (MemoryStream bytes = Archive("OneShot/data"))
            using (ZipArchive archive = new ZipArchive(bytes, ZipArchiveMode.Read))
            {
                Invoke("Validate", archive); checks++;
                CancellationTokenSource cancel = new CancellationTokenSource(); cancel.Cancel();
                string destination = Path.Combine(args[0], "cancelled-extract");
                try { Invoke("Extract", archive, destination, cancel.Token); return 3; }
                catch (OperationCanceledException) { if (Directory.Exists(destination)) return 4; checks++; }
            }
            using (MemoryStream bytes = new MemoryStream(new byte[] { 1, 2, 3, 4, 5 }))
            using (SliceStream payload = new SliceStream(bytes, 1, 3))
            {
                if (payload.ReadByte() != 2 || payload.Seek(-1, SeekOrigin.End) != 2 || payload.ReadByte() != 4 || payload.ReadByte() != -1) return 5;
                try { payload.Position = 4; return 6; } catch (IOException) { checks++; }
            }
            File.WriteAllText(Path.Combine(args[0], "launcher-safety.txt"), "checks=" + checks, new UTF8Encoding(false));
            return 0;
        }
    }

    internal static class SingleFileLauncherRunSmoke
    {
        [STAThread]
        private static int Main(string[] args)
        {
            AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
            AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            using (Preparation preparation = new Preparation())
            {
                preparation.Shown += async delegate
                {
                    try
                    {
                        Environment.ExitCode = await Task.Run(delegate
                        {
                            return (int)typeof(Launcher).GetMethod("Run", BindingFlags.Static | BindingFlags.NonPublic).Invoke(null, new object[] { args, preparation });
                        });
                    }
                    catch (Exception exception)
                    {
                        Exception detail = exception is TargetInvocationException ? exception.InnerException : exception;
                        string path = Environment.GetEnvironmentVariable("ONESHOT_SINGLEFILE_CAPTURE") + ".error";
                        File.WriteAllText(path, detail.ToString(), new UTF8Encoding(false));
                        Environment.ExitCode = 97;
                    }
                    finally { preparation.Finished = true; preparation.Close(); }
                };
                Application.Run(preparation);
            }
            return Environment.ExitCode;
        }
    }
}
