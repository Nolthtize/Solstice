using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace Solstice.Builder
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string root = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
            string shell = Path.Combine(root, "builder", "shell", "bin", "OneShotShell.exe");
            if (!File.Exists(shell))
            {
                MessageBox.Show(
                    "Solstice 启动文件不完整。\r\n\r\n缺少：\r\n" + shell,
                    "Solstice",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }

            try
            {
                ProcessStartInfo start = new ProcessStartInfo(shell);
                start.WorkingDirectory = root;
                start.UseShellExecute = true;
                if (args.Length > 0)
                {
                    StringBuilder commandLine = new StringBuilder();
                    foreach (string argument in args)
                    {
                        if (commandLine.Length > 0) commandLine.Append(' ');
                        commandLine.Append(Quote(argument));
                    }
                    start.Arguments = commandLine.ToString();
                }
                Process.Start(start);
                return 0;
            }
            catch (Exception exception)
            {
                MessageBox.Show(
                    "Solstice 无法启动。\r\n\r\n" + exception.Message,
                    "Solstice",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }
        }

        private static string Quote(string value)
        {
            if (String.IsNullOrEmpty(value)) return "\"\"";
            if (value.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '"' }) < 0) return value;

            StringBuilder quoted = new StringBuilder("\"");
            int slashes = 0;
            foreach (char character in value)
            {
                if (character == '\\')
                {
                    slashes++;
                    continue;
                }
                if (character == '"')
                {
                    quoted.Append('\\', slashes * 2 + 1);
                    quoted.Append('"');
                }
                else
                {
                    quoted.Append('\\', slashes);
                    quoted.Append(character);
                }
                slashes = 0;
            }
            quoted.Append('\\', slashes * 2);
            quoted.Append('"');
            return quoted.ToString();
        }
    }
}
