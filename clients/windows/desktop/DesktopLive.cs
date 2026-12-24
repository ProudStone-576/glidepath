using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;

// Hands-free voice with a realtime model, typing into the same conversation,
// and the look of what Glidepath puts on the screen.
sealed partial class Desktop {
    static readonly ModelChoice[] LiveChoices = {
        new ModelChoice { Name = "Phrase by phrase, with the AI above", Spec = "", About = "Each sentence you say becomes a request. Your speech is turned into text as chosen below." },
        new ModelChoice { Name = "Gemini Live", Spec = "gemini-live:gemini-4-live", About = "A real conversation: it hears you while you speak, watches the screen, starts before you finish and answers aloud. Needs a Google AI Studio key." },
        new ModelChoice { Name = "OpenAI Realtime", Spec = "openai-realtime:gpt-realtime-2.1", About = "A real conversation: it hears you while you speak, watches the screen, starts before you finish and answers aloud. Needs an OpenAI key." },
        new ModelChoice { Name = "OpenAI Realtime mini (cheaper)", Spec = "openai-realtime:gpt-realtime-2.1-mini", About = "The smaller OpenAI voice model. Needs an OpenAI key." },
    };
    // The realtime model of the session that is running; null: phrase by phrase.
    string realtime;
    string heard = "", handled = "";
    readonly DispatcherTimer pause = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(1200) };
    readonly List<UIElement> tucked = new List<UIElement>();

    ComboBox LiveVoice { get { return Get<ComboBox>("LiveVoice"); } }
    PasswordBox LiveKeyBox { get { return Get<PasswordBox>("LiveKey"); } }

    // Whose key a realtime model uses.
    internal static string LiveVendor(string spec) {
        string vendor = Settings.Vendor(spec);
        return vendor == "gemini-live" ? "gemini" : vendor == "openai-realtime" ? "openai" : vendor;
    }

    internal static string VoiceName(int index) { return LiveChoices[index].ToString(); }

    static string LiveName(string spec) {
        var choice = LiveChoices.FirstOrDefault(c => c.Spec == spec);
        return choice == null || spec.Length == 0 ? spec : choice.Name;
    }

    // The keys the planner needs, by vendor: the chosen AI's, the
    // transcriber's and the realtime model's.
    internal static Dictionary<string,string> KeysFor(string model, string key, string stt, string live, Func<string,string> saved) {
        var keys = new Dictionary<string,string>();
        if (model != "fake:demo" && !string.IsNullOrEmpty(key)) keys[Settings.Vendor(model)] = key;
        foreach (string spec in new[] { stt, live }) {
            string vendor = LiveVendor(spec ?? "");
            if (vendor != "gemini" && vendor != "openai" || keys.ContainsKey(vendor)) continue;
            string other = saved(vendor);
            if (other.Length > 0) keys[vendor] = other;
        }
        return keys;
    }

    Dictionary<string,string> KeysFor(string stt) {
        // The voice model's key goes along from the start, so that the first
        // conversation does not wait for a new planner.
        return KeysFor(Model, KeyBox.Password, stt, Model == "fake:demo" ? null : settings.LiveModel, settings.Key);
    }

    void ConfigureLive() {
        bool wasLoading = loading;
        loading = true;
        LiveVoice.ItemsSource = LiveChoices;
        LiveVoice.SelectedIndex = Math.Max(0, Array.FindIndex(LiveChoices, c => c.Spec == (settings.LiveModel ?? "")));
        LiveVoice.SelectionChanged += delegate {
            var choice = LiveVoice.SelectedItem as ModelChoice;
            if (loading || choice == null) return;
            settings.LiveModel = choice.Spec;
            Save();
            UpdateLive();
            warmup.Stop();
            warmup.Start();
        };
        LiveKeyBox.PasswordChanged += delegate {
            if (loading) return;
            settings.SetKey(LiveVendor(settings.LiveModel), LiveKeyBox.Password);
            Save();
            UpdateLive();
            warmup.Stop();
            warmup.Start();
        };
        Get<ComboBox>("TextColor").ItemsSource = Look.Colors.Select(c => c.Key).ToArray();
        Get<ComboBox>("BackColor").ItemsSource = Look.Colors.Select(c => c.Key).ToArray();
        Get<ComboBox>("TextSize").ItemsSource = Look.SizeNames;
        Get<ComboBox>("PointerSpeed").ItemsSource = Look.PointerNames;
        ShowLook();
        Get<ComboBox>("TextColor").SelectionChanged += (s,e) => Chosen(s, i => new LookChange { Text = Look.Colors[i].Value });
        Get<ComboBox>("BackColor").SelectionChanged += (s,e) => Chosen(s, i => new LookChange { Back = Look.Colors[i].Value });
        Get<ComboBox>("TextSize").SelectionChanged += (s,e) => Chosen(s, i => new LookChange { Size = Look.Sizes[i] });
        Get<ComboBox>("PointerSpeed").SelectionChanged += (s,e) => Chosen(s, i => new LookChange { Pointer = Look.Pointers[i] });
        Get<CheckBox>("DrawOnScreen").Click += delegate {
            Wear(new LookChange { Draw = Get<CheckBox>("DrawOnScreen").IsChecked == true });
        };
        pause.Tick += delegate { pause.Stop(); Understand(heard); };
        loading = wasLoading;
        UpdateLive();
    }

    void UpdateLive() {
        string spec = settings.LiveModel ?? "";
        var choice = LiveChoices.FirstOrDefault(c => c.Spec == spec) ?? LiveChoices[0];
        Label("LiveHint", choice.About);
        string vendor = LiveVendor(spec);
        // With the same vendor as the AI above, the key above is the key.
        bool own = spec.Length > 0 && vendor != Settings.Vendor(Model);
        Get<FrameworkElement>("LiveKeyRow").Visibility = own ? Visibility.Visible : Visibility.Collapsed;
        bool wasLoading = loading;
        loading = true;
        string key = own ? settings.Key(vendor) : "";
        if (LiveKeyBox.Password != key) LiveKeyBox.Password = key;
        loading = wasLoading;
        Label("LiveKeyHint", key.Length > 0 ? "Key saved and locked to your Windows account." :
            "Paste your " + (vendor == "openai" ? "OpenAI" : "Google AI Studio") + " key above. It is saved locked to your Windows account and only sent to " + (vendor == "openai" ? "OpenAI." : "Google."));
    }

    void ShowLook() {
        bool wasLoading = loading;
        loading = true;
        Get<ComboBox>("TextColor").SelectedIndex = Array.FindIndex(Look.Colors, c => c.Value.Equals(settings.TextColor, StringComparison.OrdinalIgnoreCase));
        Get<ComboBox>("BackColor").SelectedIndex = Array.FindIndex(Look.Colors, c => c.Value.Equals(settings.BackColor, StringComparison.OrdinalIgnoreCase));
        Get<ComboBox>("TextSize").SelectedIndex = Look.SizeIndex(settings.TextSize);
        Get<ComboBox>("PointerSpeed").SelectedIndex = Math.Max(0, Array.IndexOf(Look.Pointers, settings.Pointer));
        Get<CheckBox>("DrawOnScreen").IsChecked = settings.DrawOnScreen;
        loading = wasLoading;
    }

    void Chosen(object list, Func<int,LookChange> change) {
        int index = ((ComboBox)list).SelectedIndex;
        if (!loading && index >= 0) Wear(change(index));
    }

    // Applies a change to the look at once: saved, shown in Settings, on the
    // screen, and told to the host of a running request.
    string Wear(LookChange change) {
        string said = Look.Apply(settings, change);
        Save();
        ShowLook();
        Label("LookResult", said);
        if (buddy != null) buddy.Wear(settings);
        if (active != null) {
            var look = new { pointer = Look.PixelsPerSecond(settings.Pointer), text_size = settings.TextSize };
            var told = Forward(4, Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(look)));
        }
        return said;
    }

    // "Make your text yellow": done here, without the AI, in any mode.
    bool ChangeLook(string request) {
        var change = Look.Requested(request);
        if (change == null) return false;
        string said = Wear(change);
        if (active != null) {
            Append(said);
            buddy.Tell("Listening", said);
            return true;
        }
        Label("Status", "Finished");
        Label("TaskName", request);
        Label("Time", "");
        Log.Text = "⚡  " + said + Environment.NewLine + "    Changed here, without the AI. Also in Settings.";
        return true;
    }

    // A real conversation needs a key for a realtime model. With one saved
    // already, offer it once; phrase by phrase stays the default.
    void OfferRealtime() {
        if (settings.LiveModel != null || Model == "fake:demo") return;
        var choice = LiveChoices.FirstOrDefault(c => c.Spec.Length > 0 && settings.Key(LiveVendor(c.Spec)).Length > 0);
        if (choice == null) return;
        bool yes = MessageBox.Show(panel, "Talk with " + choice.Name + " from now on?\n\nIt hears you while you speak, sees your screen, starts on the first step before you finish, and answers aloud. " +
            "Your voice and pictures of the screen go to " + (LiveVendor(choice.Spec) == "openai" ? "OpenAI" : "Google") + ", with the key you saved, and are billed there.\n\n" +
            "No keeps the current way: each sentence becomes a request. You can change this in Settings.",
            "Glidepath · Voice", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) == MessageBoxResult.Yes;
        LiveVoice.SelectedItem = yes ? choice : LiveChoices[0];
        settings.LiveModel = yes ? choice.Spec : "";
        Save();
        UpdateLive();
    }

    // Null: ready. Otherwise what is missing, for the log.
    string RealtimeProblem() {
        if (realtime == null || settings.Key(LiveVendor(realtime)).Length > 0) return null;
        // The planner inherits this app's environment.
        if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable(Brain.KeyName(LiveVendor(realtime))))) return null;
        return LiveName(realtime) + " needs " + (LiveVendor(realtime) == "openai" ? "an OpenAI" : "a Google AI Studio") +
            " key. Add it in Settings (the gear), or choose Phrase by phrase there.";
    }

    // What the host reports while a realtime model listens and speaks.
    bool ReceiveLive(Dictionary<string,object> item) {
        if (item.ContainsKey("level")) {
            double level = Convert.ToDouble(item["level"]);
            buddy.Level = level / 100;
            ShowLevel("Level", level);
        } else if (item.ContainsKey("draw")) {
            var drawn = buddy.Draw((Dictionary<string,object>)item["draw"]);
            // A written answer can be longer than its card has room for.
            if (drawn != null && drawn.Shape == "answer") Append(Markdown.Read(drawn.Text, new List<Markdown.Span>()));
        } else if (item.ContainsKey("transcript")) {
            var t = (Dictionary<string,object>)item["transcript"];
            Hear((string)t["role"], ((string)t["text"]).Trim(), Equals(t["final"], true));
        } else if (item.ContainsKey("activity")) {
            var a = (Dictionary<string,object>)item["activity"];
            if ((string)a["who"] == "user" && Equals(a["active"], true)) heard = handled = "";
        } else if (item.ContainsKey("live")) {
            var state = (Dictionary<string,object>)item["live"];
            if (Equals(state["on"], true)) Append("●  Talking with " + LiveName(realtime) + ". Speak, or type below.");
        } else return false;
        return true;
    }

    void Hear(string role, string text, bool final) {
        if (text.Length == 0) return;
        if (role == "agent") {
            buddy.Tell("Speaking", text);
            // The planner sends the end of a long reply.
            if (final) { answer = text; Append((text.Length >= 398 ? "… " : "") + text); }
            return;
        }
        if (text == handled || text == heard && !final) return;
        if (!text.StartsWith(handled, StringComparison.Ordinal)) handled = "";
        heard = text;
        buddy.Tell("Listening", text);
        pause.Stop();
        // Not every model says when a sentence is over: a short silence does.
        if (final) Understand(text); else pause.Start();
    }

    // The realtime model hears and answers this too; what the app does itself
    // happens here.
    void Understand(string text) {
        if (active == null || realtime == null || text.Length == 0 || text != heard) return;
        // After a pause the same sentence can go on: only what is new counts,
        // so "bigger" is not done twice.
        string added = Rest(text, handled);
        handled = text;
        heard = "";
        Append("Heard “" + text + "”");
        if (SaysStop(added)) active.Cancel();
        else ChangeLook(added);
    }

    internal static string Rest(string text, string handled) {
        string rest = text.StartsWith(handled, StringComparison.Ordinal) ? text.Substring(handled.Length).Trim(' ', ',', '.', '!', '?') : text;
        return rest.StartsWith("and ", StringComparison.OrdinalIgnoreCase) ? rest.Substring(4) : rest;
    }

    static bool SaysStop(string text) {
        return text.TrimEnd('.', '!', '?').Equals("stop", StringComparison.OrdinalIgnoreCase);
    }

    // Typed while Glidepath listens: the same conversation, by keyboard.
    async Task SendTyped() {
        string text = Prompt.Text.Trim();
        if (text.Length == 0) return;
        if (realtime == null) {
            Prompt.Text = "";
            LeaveFront();
            await SubmitVoice(text, "You typed");
            return;
        }
        Prompt.Text = "";
        Append("You typed “" + text + "”");
        if (SaysStop(text)) { active.Cancel(); return; }
        if (ChangeLook(text)) return;
        LeaveFront();
        await Forward(1, Encoding.UTF8.GetBytes(text));
    }

    [DllImport("user32.dll")] static extern IntPtr GetTopWindow(IntPtr parent);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr window, uint relation);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr window);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);

    // In Drive, keys go to the window in front. After typing here that is this
    // panel, so the window the user worked in comes back to the front first.
    void LeaveFront() {
        if (mode != "drive" || !panel.IsActive) return;
        uint own = (uint)Process.GetCurrentProcess().Id, process;
        const int topmostOrTool = 0x8 | 0x80;
        for (var w = GetTopWindow(IntPtr.Zero); w != IntPtr.Zero; w = GetWindow(w, 2)) {
            GetWindowThreadProcessId(w, out process);
            if (process == own || !IsWindowVisible(w) || IsIconic(w) || GetWindowTextLength(w) == 0 ||
                (GetWindowLong(w, -20) & topmostOrTool) != 0) continue;
            SetForegroundWindow(w);
            return;
        }
    }

    // While a conversation runs the prompt stays: you can type instead of speak.
    void EnableControls(bool running) {
        foreach (FrameworkElement part in Get<StackPanel>("Controls").Children)
            part.IsEnabled = !running || live && part.Name == "PromptBar";
        Get<Button>("Mic").IsEnabled = !running;
        Get<Button>("Run").Content = running && live ? "Send ↵" : ModeNames[Array.IndexOf(Modes, mode)] + " ↵";
        Label("Hint", running && live ? "Speak, or type here…" : "Tell Glidepath what to do…");
        if (running && live) Prompt.Text = "";
    }

    void TuckControls(bool compact) {
        if (!compact) {
            foreach (var part in tucked) part.Visibility = Visibility.Visible;
            tucked.Clear();
            return;
        }
        foreach (FrameworkElement part in Get<StackPanel>("Controls").Children) {
            if (part.Visibility != Visibility.Visible || live && part.Name == "PromptBar") continue;
            part.Visibility = Visibility.Collapsed;
            tucked.Add(part);
        }
    }
}
