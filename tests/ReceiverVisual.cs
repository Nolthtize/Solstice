using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Chromium rendering test, with a fixed design viewport and a 2x capture.
internal static class ReceiverVisual
{
    private static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
    [STAThread]
    private static int Main(string[] args)
    {
        string project = Path.GetFullPath(args[0]), output = Path.GetFullPath(args[1]);
        Directory.CreateDirectory(output);
        int exit = 1;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (Form window = new Form { Width = 1200, Height = 900, ShowInTaskbar = false, Opacity = 0 })
        using (WebView2 browser = new WebView2 { Dock = DockStyle.Fill })
        {
            window.Controls.Add(browser);
            window.Shown += async delegate
            {
                try
                {
                    CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(output, "profile"), null);
                    await browser.EnsureCoreWebView2Async(environment);
                    CoreWebView2 core = browser.CoreWebView2;
                    await core.CallDevToolsProtocolMethodAsync("Emulation.setDeviceMetricsOverride", "{\"width\":1600,\"height\":1000,\"deviceScaleFactor\":2,\"mobile\":false}");
                    foreach (string page in new[] { "main", "consent" })
                    {
                        foreach (bool implementation in new[] { false, true })
                        {
                            string file = implementation ? Path.Combine(project, "builder", "receiver", "ui", "index.html")
                                : Path.Combine(project, "docs", "mockups", "29号-文案修订", page + ".html");
                            string url = new Uri(file).AbsoluteUri + (implementation ? "?preview=" + (page == "main" ? "question" : "consent") : "");
                            TaskCompletionSource<bool> loaded = new TaskCompletionSource<bool>();
                            EventHandler<CoreWebView2NavigationCompletedEventArgs> handler = delegate(object sender, CoreWebView2NavigationCompletedEventArgs e)
                            { if (e.IsSuccess) loaded.TrySetResult(true); else loaded.TrySetException(new IOException(e.WebErrorStatus.ToString())); };
                            core.NavigationCompleted += handler;
                            core.Navigate(url);
                            await loaded.Task;
                            core.NavigationCompleted -= handler;
                            if (implementation)
                            {
                                await core.ExecuteScriptAsync("(()=>{for(const e of [document.documentElement,document.body])Object.assign(e.style,{width:'1600px',height:'1000px',background:'#e9edf3'});Object.assign(document.querySelector('.win').style,{position:'absolute',left:'372px',top:'130px',width:'856px',height:'700px',boxShadow:'0 18px 40px rgba(15,23,42,.12),0 2px 6px rgba(15,23,42,.06)'});document.activeElement.blur()})()");
                            }
                            await Task.Delay(300);
                            string name = page + (implementation ? "-implemented" : "-reference");
                            string selectors = implementation ? "{window:'.win',sidebar:'.side',main:'.mx',question:'.q',card:'.consent-card',warning:'.warn',accept:'#accept',answer:'#answer',submit:'#submit-answer'}"
                                : "{window:'.win',sidebar:'.side',main:'.mx',question:'.q',card:'.card',warning:'.warn',accept:'.primary',answer:'.inp',submit:'.submit'}";
                            string geometry = await core.ExecuteScriptAsync("JSON.stringify((()=>{const out={};for(const [k,v] of Object.entries(" + selectors + ")){const e=document.querySelector(v);if(e){const r=e.getBoundingClientRect();out[k]={x:r.x,y:r.y,width:r.width,height:r.height}}}return out})())");
                            File.WriteAllText(Path.Combine(output, name + ".json"), (string)json.DeserializeObject(geometry), new UTF8Encoding(false));
                            Dictionary<string, object> capture = (Dictionary<string, object>)json.DeserializeObject(
                                await core.CallDevToolsProtocolMethodAsync("Page.captureScreenshot", "{\"format\":\"png\",\"captureBeyondViewport\":false}"));
                            File.WriteAllBytes(Path.Combine(output, name + ".png"), Convert.FromBase64String((string)capture["data"]));
                        }
                    }
                    exit = 0;
                }
                catch (Exception exception) { Console.Error.WriteLine(exception); }
                window.Close();
            };
            Application.Run(window);
        }
        return exit;
    }
}
