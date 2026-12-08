using System;
using System.IO;

// Compile separately with the production maker or receiver sources. These
// checks exercise path policy and real file probes without starting Chromium,
// a model, a worker, or writing to the current user's Documents directory.
internal static class NativeDeploymentChecks
{
    private static void Require(bool condition, string message)
    { if (!condition) throw new InvalidOperationException(message); }

    private static string BrowserFolder(string root)
    {
#if RECEIVER
        return OneShot.Receiver.ReceiverForm.SelectBrowserExecutableFolder(root);
#else
        return OneShot.ShellForm.SelectBrowserExecutableFolder(root);
#endif
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = Path.GetFullPath(args[0]);
        Directory.CreateDirectory(root);
        string developer = Path.Combine(root, "developer");
        Directory.CreateDirectory(developer);
        Require(BrowserFolder(developer) == null, "Only development may use the installed system runtime.");
        string formal = Path.Combine(root, "formal");
#if RECEIVER
        string runtime = Path.Combine(formal, "runtime");
        Directory.CreateDirectory(runtime);
        File.WriteAllText(Path.Combine(runtime, "OneShotReceiverBackend.exe"), "fixture");
#else
        string runtime = Path.Combine(formal, ".runtime");
        Directory.CreateDirectory(runtime);
        File.WriteAllText(Path.Combine(runtime, "OneShotBackend.exe"), "fixture");
#endif
        bool missingRejected = false;
        try { BrowserFolder(formal); } catch (FileNotFoundException) { missingRejected = true; }
        Require(missingRejected, "A released program silently fell back to the system browser.");
        string bundled = Path.Combine(formal, "runtime", "webview2");
        Directory.CreateDirectory(bundled);
        File.WriteAllText(Path.Combine(bundled, "msedgewebview2.exe"), "fixture");
        string oldOverride = Environment.GetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER");
        try
        {
            Environment.SetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER", Path.Combine(root, "external-browser"));
            Require(BrowserFolder(formal) == bundled, "Bundled selection used an external environment path.");
        }
        finally { Environment.SetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER", oldOverride); }
#if RECEIVER
        string blocked = Path.Combine(root, "blocked");
        File.WriteAllText(blocked, "unchanged");
        string reportDirectory = Path.Combine(root, "reports");
        string first = OneShot.Receiver.ReceiverForm.SelectAutomaticReport(new[] { blocked, reportDirectory }, "T-中文:001");
        string second = OneShot.Receiver.ReceiverForm.SelectAutomaticReport(new[] { reportDirectory }, "T-中文:001");
        Require(first != null && second != null && first != second, "Automatic reports would collide.");
        Require(Path.GetDirectoryName(first) == reportDirectory && first.EndsWith(".zip"), "Writable fallback was not used.");
        Require(!File.Exists(first) && !File.Exists(second), "Report selection created a premature report.");
        Require(Directory.GetFiles(reportDirectory).Length == 0, "Report probe was left behind.");
        Require(File.ReadAllText(blocked) == "unchanged", "An existing file was overwritten.");
        Require(OneShot.Receiver.ReceiverForm.SelectAutomaticReport(new[] { blocked }, "T-001") == null,
            "Unwritable automatic candidates must allow the final picker fallback.");
        string pendingRun = Path.Combine(root, "persistent", "runs");
        string selectedRun = OneShot.Receiver.ReceiverForm.SelectPersistentRunDirectory(new[] { Path.Combine(blocked, "runs"), pendingRun });
        Require(selectedRun == pendingRun, "Persistent run fallback accepted an invalid ancestor.");
        Require(!Directory.Exists(Path.Combine(root, "persistent")), "Preview created persistent session directories.");
        Require(Directory.GetFiles(root, ".rx-probe-*").Length == 0, "Persistent-directory probe was left behind.");
        Console.WriteLine("PASS receiver: strict bundled browser, automatic unique reports, writable fallback, stable deferred runs.");
#else
        Console.WriteLine("PASS maker: strict bundled browser and development-only system fallback.");
#endif
        return 0;
    }
}
