using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace OneShot
{
    // Test-only context data: no account names, command lines or other app paths.
    internal static class ExplorerDiagnostics
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool IsProcessInJob(IntPtr process, IntPtr job, out bool result);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetDllDirectoryW(uint size, StringBuilder buffer);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool QueryInformationJobObject(IntPtr job, int infoClass, out uint info, uint length, IntPtr returned);
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool GetTokenInformation(IntPtr token, int infoClass, IntPtr data, uint length, out uint returned);
        [DllImport("advapi32.dll")]
        private static extern IntPtr GetSidSubAuthorityCount(IntPtr sid);
        [DllImport("advapi32.dll")]
        private static extern IntPtr GetSidSubAuthority(IntPtr sid, uint index);
        [DllImport("advapi32.dll")]
        private static extern bool IsTokenRestricted(IntPtr token);
        [DllImport("ole32.dll")]
        private static extern int CoGetApartmentType(out int type, out int qualifier);
        [DllImport("ntdll.dll")]
        private static extern int NtQueryInformationProcess(IntPtr process, int infoClass, IntPtr data, int length, out int returned);

        private static string Hr(int value) { return "0x" + value.ToString("X8"); }
        private static object TokenInt(IntPtr token, int infoClass)
        {
            IntPtr data = Marshal.AllocHGlobal(4);
            try
            {
                uint returned;
                if (!GetTokenInformation(token, infoClass, data, 4, out returned))
                    return new { error = Marshal.GetLastWin32Error() };
                return Marshal.ReadInt32(data);
            }
            finally { Marshal.FreeHGlobal(data); }
        }

        private static object ProcessContext(int pid, string kind)
        {
            Dictionary<string, object> value = new Dictionary<string, object>();
            value["pid"] = pid;
            value["kind"] = kind;
            using (Process process = Process.GetProcessById(pid)) value["sessionId"] = process.SessionId;
            IntPtr handle = OpenProcess(0x1000, false, pid), token = IntPtr.Zero;
            if (handle == IntPtr.Zero) { value["openProcessError"] = Marshal.GetLastWin32Error(); return value; }
            try
            {
                bool inJob;
                if (IsProcessInJob(handle, IntPtr.Zero, out inJob)) value["inJob"] = inJob;
                else value["jobQueryError"] = Marshal.GetLastWin32Error();
                if (!OpenProcessToken(handle, 8, out token))
                { value["tokenQueryError"] = Marshal.GetLastWin32Error(); return value; }
                value["elevationType"] = TokenInt(token, 18);
                value["elevated"] = TokenInt(token, 20);
                value["uiAccess"] = TokenInt(token, 26);
                value["appContainer"] = TokenInt(token, 29);
                value["restricted"] = IsTokenRestricted(token);
                uint length;
                GetTokenInformation(token, 25, IntPtr.Zero, 0, out length);
                IntPtr label = Marshal.AllocHGlobal((int)length);
                try
                {
                    if (GetTokenInformation(token, 25, label, length, out length))
                    {
                        IntPtr sid = Marshal.ReadIntPtr(label);
                        byte count = Marshal.ReadByte(GetSidSubAuthorityCount(sid));
                        uint rid = unchecked((uint)Marshal.ReadInt32(GetSidSubAuthority(sid, (uint)(count - 1))));
                        value["integrityRid"] = rid;
                        value["integrity"] = rid < 4096 ? "untrusted" : rid < 8192 ? "low" : rid < 12288 ? "medium" : rid < 16384 ? "high" : "system-or-higher";
                    }
                    else value["integrityQueryError"] = Marshal.GetLastWin32Error();
                }
                finally { Marshal.FreeHGlobal(label); }
            }
            finally { if (token != IntPtr.Zero) CloseHandle(token); CloseHandle(handle); }
            return value;
        }

        internal static object Capture(string folder, string file, bool open, string phase)
        {
            Dictionary<string, object> result = new Dictionary<string, object>();
            result["phase"] = phase;
            result["managedApartment"] = Thread.CurrentThread.GetApartmentState().ToString();
            int apartment, qualifier;
            int apartmentHr = CoGetApartmentType(out apartment, out qualifier);
            result["comApartment"] = new { hresult = Hr(apartmentHr), type = apartment, qualifier = qualifier };
            StringBuilder dll = new StringBuilder(32768);
            uint dllLength = GetDllDirectoryW((uint)dll.Capacity, dll);
            result["dllDirectory"] = new { length = dllLength, empty = dllLength == 0,
                ownWorkspace = dll.ToString().StartsWith(Path.GetDirectoryName(folder) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) };
            uint uiRestrictions;
            if (QueryInformationJobObject(IntPtr.Zero, 4, out uiRestrictions, 4, IntPtr.Zero)) result["jobUiRestrictions"] = uiRestrictions;
            else result["jobUiQueryError"] = Marshal.GetLastWin32Error();
            List<object> processes = new List<object>();
            using (Process own = Process.GetCurrentProcess())
            {
                processes.Add(ProcessContext(own.Id, "test"));
                IntPtr basic = Marshal.AllocHGlobal(IntPtr.Size * 6);
                try
                {
                    int returned;
                    int status = NtQueryInformationProcess(own.Handle, 0, basic, IntPtr.Size * 6, out returned);
                    if (status >= 0)
                    {
                        int parent = Marshal.ReadIntPtr(basic, IntPtr.Size * 5).ToInt32();
                        try { processes.Add(ProcessContext(parent, "parent")); }
                        catch (Exception exception) { processes.Add(new { kind = "parent", type = exception.GetType().Name }); }
                    }
                    else result["parentQueryStatus"] = Hr(status);
                }
                finally { Marshal.FreeHGlobal(basic); }
            }
            foreach (Process process in Process.GetProcessesByName("explorer"))
            {
                using (process)
                {
                    try { processes.Add(ProcessContext(process.Id, "explorer")); }
                    catch (Exception exception) { processes.Add(new { kind = "explorer", type = exception.GetType().Name }); }
                }
            }
            result["processes"] = processes;
            MethodInfo parse = typeof(WindowsExplorer).GetMethod("SHParseDisplayName", BindingFlags.Static | BindingFlags.NonPublic);
            MethodInfo last = typeof(WindowsExplorer).GetMethod("ILFindLastID", BindingFlags.Static | BindingFlags.NonPublic);
            MethodInfo show = typeof(WindowsExplorer).GetMethod("SHOpenFolderAndSelectItems", BindingFlags.Static | BindingFlags.NonPublic);
            IntPtr folderItem = IntPtr.Zero, selectedItem = IntPtr.Zero;
            try
            {
                object[] folderArgs = { folder, IntPtr.Zero, IntPtr.Zero, 0u, 0u };
                int folderHr = (int)parse.Invoke(null, folderArgs);
                folderItem = (IntPtr)folderArgs[2];
                result["parseFolder"] = new { hresult = Hr(folderHr), itemNonzero = folderItem != IntPtr.Zero };
                object[] fileArgs = { file, IntPtr.Zero, IntPtr.Zero, 0u, 0u };
                int fileHr = (int)parse.Invoke(null, fileArgs);
                selectedItem = (IntPtr)fileArgs[2];
                result["parseFile"] = new { hresult = Hr(fileHr), itemNonzero = selectedItem != IntPtr.Zero };
                if (open && folderHr >= 0 && folderItem != IntPtr.Zero)
                {
                    result["openFolder"] = Hr((int)show.Invoke(null, new object[] { folderItem, 0u, null, 0u }));
                    if (fileHr >= 0 && selectedItem != IntPtr.Zero)
                    {
                        IntPtr child = (IntPtr)last.Invoke(null, new object[] { selectedItem });
                        result["selectFile"] = Hr((int)show.Invoke(null, new object[] { folderItem, 1u, new[] { child }, 0u }));
                    }
                }
                result["shellOpenRequested"] = open;
                result["onlyOwnedDummyPaths"] = true;
            }
            catch (Exception exception)
            { result["diagnosticException"] = new { type = exception.GetType().Name, hresult = Hr(exception.HResult) }; }
            finally
            {
                if (selectedItem != IntPtr.Zero) Marshal.FreeCoTaskMem(selectedItem);
                if (folderItem != IntPtr.Zero) Marshal.FreeCoTaskMem(folderItem);
            }
            return result;
        }

        internal static object LaunchNative(string folder, string file)
        {
            // Known Windows application only, no PATH lookup, command shell,
            // credentials, privilege changes or user task files.
            string executable = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");
            List<object> attempts = new List<object>();
            foreach (bool select in new[] { false, true })
            {
                ProcessStartInfo info = new ProcessStartInfo(executable);
                info.Arguments = select ? "/select,\"" + file + "\"" : "\"" + folder + "\"";
                info.UseShellExecute = false;
                info.WorkingDirectory = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                try
                {
                    using (Process process = Process.Start(info))
                    {
                        bool exited = process.WaitForExit(1000);
                        attempts.Add(new { operation = select ? "selectFile" : "openFolder", started = true,
                            pid = process.Id, exitedWithinOneSecond = exited,
                            exitCode = exited ? (object)process.ExitCode : null,
                            visualResultVerified = false });
                    }
                }
                catch (Exception exception)
                { attempts.Add(new { operation = select ? "selectFile" : "openFolder", started = false,
                    type = exception.GetType().Name, hresult = Hr(exception.HResult) }); }
            }
            return new { phase = "native-system-explorer-launch", absoluteSystemPath = true,
                onlyOwnedDummyPaths = true, attempts = attempts, visualResultVerified = false };
        }
    }
}
