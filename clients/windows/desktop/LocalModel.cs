using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;

// The free AI on this PC: which local model suits it, whether Ollama has that
// model, and the download. Talks to Ollama on this PC and to nothing else.
static class LocalModel {
    public enum State { Unknown, NoOllama, Missing, Ready }
    public const string Best = "ollama:qwen3-vl:4b-instruct", Small = "ollama:qwen3-vl:2b-instruct", Large = "ollama:qwen3-vl:8b-instruct";
    public static readonly Dictionary<string,string> Sizes = new Dictionary<string,string> { { Best, "3.3 GB" }, { Small, "1.9 GB" }, { Large, "6.1 GB" } };
    const string Api = "http://127.0.0.1:11434/api/";
    // While it runs, the 4B takes 4.7 GB of memory beside Windows and the user's own programs.
    const ulong Roomy = 10UL << 30;

    [StructLayout(LayoutKind.Sequential)]
    struct Memory {
        public uint Length, Load;
        public ulong Total, Available, TotalPage, AvailablePage, TotalVirtual, AvailableVirtual, Extended;
    }
    [DllImport("kernel32.dll")] static extern bool GlobalMemoryStatusEx(ref Memory memory);

    public static string For(ulong memory) { return memory >= Roomy ? Best : Small; }
    public static string ForThisPc() {
        var memory = new Memory { Length = (uint)Marshal.SizeOf(typeof(Memory)) };
        return For(GlobalMemoryStatusEx(ref memory) ? memory.Total : 0);
    }

    static string Name(string spec) { return spec.Substring("ollama:".Length); }
    static HttpWebRequest Ask(string path) {
        var ask = (HttpWebRequest)WebRequest.Create(Api + path);
        ask.Proxy = null;
        return ask;
    }
    static Dictionary<string,object> Read(string json) { return new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(json); }

    public static Task<State> Find(string spec) {
        return Task.Run(() => {
            try {
                var ask = Ask("tags");
                ask.Timeout = 2000;
                using (var reply = ask.GetResponse())
                using (var text = new StreamReader(reply.GetResponseStream()))
                    return Has(text.ReadToEnd(), Name(spec)) ? State.Ready : State.Missing;
            }
            catch (WebException) { return State.NoOllama; }
            catch (IOException) { return State.NoOllama; }
            catch (ArgumentException) { return State.NoOllama; }  // something else answers there
        });
    }

    public static bool Has(string tags, string name) {
        object models;
        var list = Read(tags).TryGetValue("models", out models) ? models as ArrayList : null;
        return list != null && list.OfType<Dictionary<string,object>>().Any(m => m.ContainsKey("name") && (string)m["name"] == name);
    }

    // What one line of Ollama's answer says of how far the download is, or null.
    public static string Far(string line) {
        var said = Read(line);
        object value;
        if (said.TryGetValue("error", out value)) throw new InvalidOperationException(Convert.ToString(value));
        double total = said.TryGetValue("total", out value) ? Convert.ToDouble(value) : 0;
        if (total < 100e6 || !said.TryGetValue("completed", out value)) return null;  // the small parts take a moment
        return (int)(100 * Convert.ToDouble(value) / total) + "% of " + (total / 1e9).ToString("0.0") + " GB";
    }

    public static Task Fetch(string spec, Action<string> far) {
        return Task.Run(() => {
            var ask = Ask("pull");
            ask.Method = "POST";
            ask.ContentType = "application/json";
            ask.Timeout = ask.ReadWriteTimeout = 120000;  // without a word, not for all of it
            var body = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(new Dictionary<string,object> { { "model", Name(spec) } }));
            using (var stream = ask.GetRequestStream()) stream.Write(body, 0, body.Length);
            using (var reply = ask.GetResponse())
            using (var lines = new StreamReader(reply.GetResponseStream())) {
                string line, last = null;
                while ((line = lines.ReadLine()) != null) {
                    string now = line.Length == 0 ? null : Far(line);
                    if (now != null && now != last) far(last = now);
                }
            }
        });
    }
}

sealed partial class Desktop {
    LocalModel.State local;  // of the chosen model, when it is a local one
    bool fetching;

    bool OnOllama { get { return Settings.Vendor(Model) == "ollama"; } }

    async Task CheckLocal() {
        string spec = Model;
        if (!OnOllama || fetching) return;
        var found = await LocalModel.Find(spec);
        if (spec != Model || fetching || found == local) return;
        local = found;
        UpdateModel();
    }

    // The button under the modes: the next thing between this PC and its free AI.
    void UpdateLocal() {
        if (fetching) return;  // it says how far the download is
        var button = Get<Button>("UseLocal");
        string best = LocalModel.ForThisPc(), size, text = null;
        if (OnOllama && local == LocalModel.State.NoOllama) text = "Get Ollama (free)";
        else if (OnOllama && local == LocalModel.State.Missing)
            text = "Download this model" + (LocalModel.Sizes.TryGetValue(Model, out size) ? " (" + size + ")" : "");
        else if (Model == "fake:demo" || Model != best && (Model == LocalModel.Small || Model == LocalModel.Large))
            text = "Use " + FriendlyName(best).Replace("Local · ", "local ");
        button.Content = text;
        button.Visibility = text == null ? Visibility.Collapsed : Visibility.Visible;
    }

    async Task UseLocal() {
        if (fetching) return;
        if (OnOllama && local == LocalModel.State.NoOllama) { OpenKeyPage(); return; }
        if (OnOllama && local == LocalModel.State.Missing) { await FetchLocal(); return; }
        Provider.SelectedItem = Choices.First(c => c.Spec == LocalModel.ForThisPc());
        Get<Border>("Settings").Visibility = Visibility.Collapsed;
        Prompt.Focus();
        await CheckLocal();
    }

    async Task FetchLocal() {
        var button = Get<Button>("UseLocal");
        string wrong = null;
        fetching = true;
        button.Content = "Starting the download...";
        try {
            await LocalModel.Fetch(Model, far => panel.Dispatcher.BeginInvoke(new Action(() => button.Content = "Downloading: " + far)));
        }
        catch (WebException e) { wrong = e.Message; }
        catch (IOException e) { wrong = e.Message; }
        catch (InvalidOperationException e) { wrong = e.Message; }
        fetching = false;
        local = LocalModel.State.Unknown;
        await CheckLocal();
        UpdateModel();
        if (wrong != null && active == null) Log.Text = "The download stopped: " + wrong + " Press the button to go on from there.";
    }
}
