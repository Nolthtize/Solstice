using System;
using System.IO;
using System.Reflection;
using System.Text;

namespace OneShot
{
    // No arguments: suitable for a normal desktop launcher. Test paths only.
    internal static class ExplorerSkySmokeEntry
    {
        [STAThread]
        private static int Main()
        {
            string workspace = Path.Combine(AppDomain.CurrentDomain.BaseDirectory,
                "evidence-" + Guid.NewGuid().ToString("N").Substring(0, 12));
            Directory.CreateDirectory(workspace);
            File.WriteAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "last-workspace.txt"), workspace, new UTF8Encoding(false));
            try
            {
                MethodInfo main = typeof(ExplorerNavigationSmoke).GetMethod("Main", BindingFlags.Static | BindingFlags.NonPublic);
                return (int)main.Invoke(null, new object[] { new[] { workspace, "--diagnostics-open" } });
            }
            catch (Exception exception)
            {
                File.WriteAllText(Path.Combine(workspace, "entry-error.txt"), exception.GetType().Name + " " + exception.HResult.ToString("X8"), new UTF8Encoding(false));
                return 1;
            }
        }
    }
}
