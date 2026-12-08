using System;
using System.IO;
using System.Reflection;
using System.Text;

// Run outside the signed package. The child AppDomain uses the real package
// as ApplicationBase, then invokes only its existing no-argument parser.
public sealed class ReceiverOptionsProbe : MarshalByRefObject
{
    public string[] Check(string root)
    {
        Assembly shell = Assembly.LoadFrom(Path.Combine(root, "OneShot.exe"));
        Type options = shell.GetType("OneShot.Receiver.Options", true);
        MethodInfo parse = options.GetMethod("Parse", BindingFlags.Static | BindingFlags.NonPublic);
        object value = parse.Invoke(null, new object[] { new string[0] });
        string package = (string)options.GetField("Package", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(value);
        string engine = (string)options.GetField("Engine", BindingFlags.Instance | BindingFlags.NonPublic).GetValue(value);
        return new string[] { package == null ? null : Path.GetFullPath(package).TrimEnd(Path.DirectorySeparatorChar), engine };
    }
}

internal static class ReceiverAutoOptions
{
    private static string Json(string value)
    {
        if (value == null) return "null";
        return "\"" + value.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"";
    }

    private static int Main(string[] args)
    {
        AppDomain domain = null;
        string step = "arguments";
        try
        {
            string root = Path.GetFullPath(args[0]).TrimEnd(Path.DirectorySeparatorChar);
            AppDomainSetup setup = new AppDomainSetup { ApplicationBase = root,
                // The external test configuration permits loading this helper
                // from outside ApplicationBase. The product config is intact.
                ConfigurationFile = AppDomain.CurrentDomain.SetupInformation.ConfigurationFile };
            step = "CreateDomain";
            domain = AppDomain.CreateDomain("ReceiverOptionsOnly", null, setup);
            step = "CreateProbe";
            ReceiverOptionsProbe probe = (ReceiverOptionsProbe)domain.CreateInstanceFromAndUnwrap(
                Assembly.GetExecutingAssembly().Location, typeof(ReceiverOptionsProbe).FullName);
            step = "CheckOptions";
            string[] result = probe.Check(root);
            if (!String.Equals(root, result[0], StringComparison.OrdinalIgnoreCase) || result[1] != "auto") return 2;
            Console.OutputEncoding = new UTF8Encoding(false);
            Console.WriteLine("{\"package\":" + Json(result[0]) + ",\"engine\":" + Json(result[1]) + "}");
            return 0;
        }
        catch (Exception exception)
        {
            // Safe diagnostics only; no exception message, path or task data.
            StringBuilder chain = new StringBuilder();
            for (Exception item = exception; item != null; item = item.InnerException)
            {
                if (chain.Length != 0) chain.Append(",");
                chain.Append("{\"type\":" + Json(item.GetType().FullName) +
                    ",\"hresult\":" + Json("0x" + item.HResult.ToString("X8")) + "}");
            }
            Console.Error.WriteLine("{\"step\":" + Json(step) + ",\"exceptions\":[" + chain + "]}");
            return 1;
        }
        finally { if (domain != null) AppDomain.Unload(domain); }
    }
}
