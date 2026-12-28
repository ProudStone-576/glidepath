using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Speech.Recognition;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;
using Forms = System.Windows.Forms;

sealed partial class Desktop {
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr hwnd, int id, uint mods, uint key);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hwnd, int id);
    [DllImport("user32.dll")] static extern bool DestroyIcon(IntPtr icon);

    sealed class ModelChoice {
        public string Name { get; set; }
        public string Spec { get; set; }
        public string About { get; set; }
        public override string ToString() { return Name; }  // for screen readers too
    }

    const string Custom = "custom";
    static readonly ModelChoice[] Choices = {
        new ModelChoice { Name = "Demo (free, no account)", Spec = "fake:demo", About = "A practice run with a pretend AI. Nothing leaves your PC and nothing is clicked." },
        new ModelChoice { Name = "ChatGPT (your ChatGPT plan)", Spec = "chatgpt:", About = "Uses the ChatGPT plan you already pay for, through the free Codex app. No key needed once Codex is signed in." },
        new ModelChoice { Name = "Claude by Anthropic", Spec = "anthropic:claude-sonnet-5-5", About = "Very good at using apps. Needs an Anthropic key." },
        new ModelChoice { Name = "Claude, fast and cheap (Haiku)", Spec = "anthropic:claude-haiku-5-5", About = "Quicker and cheaper Claude. Needs an Anthropic key." },
        new ModelChoice { Name = "OpenAI", Spec = "openai:gpt-6-luna", About = "Needs an OpenAI key." },
        new ModelChoice { Name = "Google Gemini", Spec = "gemini:gemini-3.5-flash-lite", About = "Needs a Google AI Studio key (it has a free tier)." },
        new ModelChoice { Name = "OpenRouter (many AIs, one key)", Spec = "openrouter:anthropic/claude-haiku-5.5", About = "One key for models from many companies." },
        new ModelChoice { Name = "Local · Qwen3 VL 4B", Spec = LocalModel.Best, About = "Free, and runs on this PC through Ollama. The most reliable of the small ones. Best with 12 GB of memory or more." },
        new ModelChoice { Name = "Local · Qwen3 VL 2B", Spec = LocalModel.Small, About = "Free, for a PC with little memory. Often fails at tasks of several steps." },
        new ModelChoice { Name = "Local · Qwen3 VL 8B", Spec = LocalModel.Large, About = "Free, through Ollama. Slow without a good graphics card." },
        new ModelChoice { Name = "Other model (advanced)", Spec = Custom, About = "Type any vendor:model, for example anthropic:claude-opus-5-5." },
    };
    static readonly Dictionary<string,string> KeyPages = new Dictionary<string,string> {
        { "anthropic", "https://console.anthropic.com/settings/keys" },
        { "openai", "https://platform.openai.com/api-keys" },
        { "gemini", "https://aistudio.google.com/apikey" },
        { "openrouter", "https://openrouter.ai/keys" },
        { "ollama", "https://ollama.com/download" },
        { "chatgpt", "https://github.com/openai/codex" },
        { "codex", "https://github.com/openai/codex" },
    };
    static readonly string[] Modes = { "dry-run", "background", "drive", "guide" };
    static readonly string[] ModeButtons = { "Dry", "BackgroundMode", "Drive", "Guide" };
    static readonly string[] ModeText = {
        "Shows what it would do. Nothing is clicked. The best place to start.",
        "Works inside one app you pick. Your mouse stays yours.",
        "Moves your mouse and types for you. Press Esc twice to stop it.",
        "Points at each step and explains it. You do the clicking.",
    };
    static readonly string[] ModeNames = { "Preview", "One app", "Take over", "Teach me" };

    readonly Window panel;
    readonly DispatcherTimer timer = new DispatcherTimer();
    readonly DispatcherTimer warmup = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(700) };
    readonly Stopwatch clock = new Stopwatch();
    readonly Forms.NotifyIcon tray = new Forms.NotifyIcon();
    readonly Dictionary<string,int> instances = new Dictionary<string,int>();
    readonly Settings settings;
    readonly string settingsPath;
    Session active;
    Brain warm;
    Companion buddy;
    Microphone mic;
    LocalVoice localVoice;
    SpeechRecognitionEngine speech, micTest;
    bool live, stopped, loading, unconfirmed, answered;
    string mode, answer, releasesUrl;
    int steps;
    Point savedPosition;

    T Get<T>(string name) where T:class { return (T)panel.FindName(name); }
    TextBox Prompt { get { return Get<TextBox>("Prompt"); } }
    TextBox Log { get { return Get<TextBox>("Log"); } }
    ComboBox Provider { get { return Get<ComboBox>("Provider"); } }
    ComboBox Target { get { return Get<ComboBox>("Target"); } }
    ComboBox SpeechSource { get { return Get<ComboBox>("SpeechSource"); } }
    PasswordBox KeyBox { get { return Get<PasswordBox>("Key"); } }
    ListBox Recent { get { return Get<ListBox>("Recent"); } }
    ModelChoice Choice { get { return Provider.SelectedItem as ModelChoice; } }
    string Model {
        get {
            var choice = Choice;
            if (choice == null) return "";
            return choice.Spec == Custom ? Get<TextBox>("CustomModel").Text.Trim() : choice.Spec;
        }
    }
    static string FriendlyName(string spec) {
        foreach (var c in Choices) if (c.Spec == spec) return c.Name;
        return spec;
    }
    void Click(string name, Action action) { Get<Button>(name).Click += delegate { action(); }; }
    void SaveRoutine() {
        string name = routineName ?? Settings.RoutineName(routineRequest);
        if (!settings.SaveRoutine(name, routineOffer)) return;
        Save();
        ShowPart("SaveRoutine", false);
        object app;
        string where = routineOffer.TryGetValue("target", out app) ? "with One app: " + app : "the same app";
        routineOffer = null;
        ShowRoutines();
        var saved = settings.Find(name);
        Append((saved.Previous == null ? "Saved." : "Saved as version " + saved.Version + "; version " + saved.PreviousVersion + " is kept under Routines.") +
            " Pick " + where + " and type \"run " + name + "\" to replay it without the AI. Confirmations still apply.");
    }

    void Label(string name, string text) { Get<TextBlock>(name).Text = text; }
    void Toggle(string name) {
        var item = Get<FrameworkElement>(name);
        item.Visibility = item.IsVisible ? Visibility.Collapsed : Visibility.Visible;
    }

    Desktop(string settingsPath) {
        this.settingsPath = settingsPath;
        settings = Settings.Load(settingsPath);
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Panel.xaml"))
            panel = (Window)XamlReader.Load(stream);
        Theme.Apply(panel.Resources, Theme.SystemDark());
        SystemEvents.UserPreferenceChanged += ThemeChanged;
        panel.MaxHeight = SystemParameters.WorkArea.Height;
        Get<DockPanel>("Header").MouseLeftButtonDown += delegate { panel.DragMove(); };
        Click("Close", panel.Close);
        Click("Hide", panel.Hide);
        Click("Options", () => Toggle("Settings"));
        Click("History", () => Toggle("Recent"));
        Click("Run", async () => await Run());
        Click("UseLocal", async () => await UseLocal());
        panel.Activated += async delegate { if (local != LocalModel.State.Ready) await CheckLocal(); };
        Click("Stop", StopActive);
        Click("Mic", Dictate);
        Click("Live", async () => await Run(true));
        Click("ForgetKey", ForgetKey);
        Click("KeyHelp", OpenKeyPage);
        Click("WelcomeDone", FinishWelcome);
        Click("WelcomeDemo", async () => {
            FinishWelcome();
            Provider.SelectedIndex = 0;
            SelectMode("dry-run");
            Prompt.Text = "Open Notepad and write a shopping list";
            await Run();
        });
        foreach (string name in new[] { "Example1", "Example2", "Example3" }) {
            var example = Get<Button>(name);
            example.Click += delegate { Prompt.Text = (string)example.Content; Prompt.CaretIndex = Prompt.Text.Length; Prompt.Focus(); };
        }
        if (!settings.Welcomed) Get<Border>("Welcome").Visibility = Visibility.Visible;
        Click("MicTest", TestMicrophone);
        Click("SoundSettings", () => Process.Start(new ProcessStartInfo("ms-settings:sound") { UseShellExecute = true }));
        Click("Copy", () => { if (Log.Text.Length > 0) Clipboard.SetText(Log.Text); });
        Click("SaveRoutine", SaveRoutine);
        ConfigureRoutines();
        foreach (string next in Modes) {
            Click(ModeButtons[Array.IndexOf(Modes,next)], () => SelectMode(next));
        }
        panel.PreviewKeyDown += async (s,e) => await Shortcut(e);
        Prompt.TextChanged += delegate {
            Get<TextBlock>("Hint").Visibility = Prompt.Text.Length == 0 ? Visibility.Visible : Visibility.Hidden;
            Get<WrapPanel>("Examples").Visibility = Prompt.Text.Length == 0 && active == null ? Visibility.Visible : Visibility.Collapsed;
        };
        Recent.SelectionChanged += delegate {
            var entry = Recent.SelectedItem as HistoryEntry;
            if (entry == null) return;
            Prompt.Text = entry.Text;
            Prompt.CaretIndex = Prompt.Text.Length;
            Recent.SelectedIndex = -1;
            Recent.Visibility = Visibility.Collapsed;
            Prompt.Focus();
        };
        var keep = Get<CheckBox>("KeepHistory");
        keep.IsChecked = settings.KeepHistory;
        keep.Click += delegate {
            settings.KeepHistory = keep.IsChecked == true;
            if (!settings.KeepHistory) settings.History.Clear();
            ShowHistory();
            Save();
        };
        SpeechSource.SelectedIndex = Math.Max(0, Math.Min(3, settings.SpeechSource));
        var early = Get<CheckBox>("SpeechEarly");
        early.IsChecked = settings.SpeechEarly;
        early.Click += delegate { settings.SpeechEarly = early.IsChecked == true; Save(); };
        // Only a cloud service bills by the phrase; on this PC it is always on.
        Action ask = () => early.Visibility = SpeechSource.SelectedIndex == 2 ? Visibility.Visible : Visibility.Collapsed;
        ask();
        SpeechSource.SelectionChanged += delegate { settings.SpeechSource = SpeechSource.SelectedIndex; ask(); Save(); };
        ConfigureModels();
        ConfigureLive();
        ConfigureTeach();
        SelectMode(Modes.Contains(settings.Mode) ? settings.Mode : "dry-run");
        ShowHistory();
        timer.Interval = TimeSpan.FromSeconds(1);
        timer.Tick += delegate {
            Label("Time", clock.Elapsed.ToString(@"m\:ss"));
            if (!live && steps == 0 && clock.Elapsed.TotalSeconds >= 12 && !reportedWait) {
                reportedWait = true;
                Append("Still waiting for the first action. Stop cancels this request.");
            }
        };
        warmup.Tick += async delegate { warmup.Stop(); Prewarm(); await CheckLocal(); };
        panel.Closed += delegate {
            EndLocalVoice();
            pause.Stop();
            SystemEvents.UserPreferenceChanged -= ThemeChanged;
            if (buddy != null && buddy.IsVisible) buddy.Close();
            if (mic != null) mic.Dispose();
            if (active != null) active.Cancel();
            if (speech != null) speech.Dispose();
            if (micTest != null) micTest.Dispose();
            if (warm != null) warm.Dispose();
            tray.Dispose();
        };
    }

    void ThemeChanged(object sender, UserPreferenceChangedEventArgs e) {
        if (e.Category == UserPreferenceCategory.General)
            panel.Dispatcher.BeginInvoke(new Action(() => Theme.Apply(panel.Resources, Theme.SystemDark())));
    }

    void Save() {
        if (loading) return;
        try { settings.Save(settingsPath); }
        catch (IOException e) { Append("Settings not saved: " + e.Message); }
        catch (UnauthorizedAccessException e) { Append("Settings not saved: " + e.Message); }
    }

    async System.Threading.Tasks.Task Shortcut(KeyEventArgs e) {
        bool ctrl = (Keyboard.Modifiers & ModifierKeys.Control) != 0;
        if (e.Key == Key.Escape && active == null) { e.Handled = true; if (teachRequest != null) CloseTeach(); else panel.Hide(); }
        else if (e.Key == Key.Enter && Prompt.IsKeyboardFocused) { e.Handled = true; await Run(); }
        else if (e.Key == Key.Up && Prompt.IsKeyboardFocused && Prompt.Text.Length == 0 && settings.History.Count > 0) {
            e.Handled = true;
            Prompt.Text = settings.History[0].Text;
            Prompt.CaretIndex = Prompt.Text.Length;
        } else if (ctrl && active == null && e.Key >= Key.D1 && e.Key <= Key.D4) {
            e.Handled = true;
            SelectMode(Modes[e.Key - Key.D1]);
        } else if (ctrl && active == null && e.Key == Key.OemComma) { e.Handled = true; Toggle("Settings"); }
        else if (ctrl && e.Key == Key.L && active == null) { e.Handled = true; await Run(true); }
    }

    void ConfigureModels() {
        loading = true;
        Provider.ItemsSource = Choices;
        var custom = Get<TextBox>("CustomModel");
        int known = Array.FindIndex(Choices, c => c.Spec == settings.Model);
        if (known >= 0) Provider.SelectedIndex = known;
        else { Provider.SelectedIndex = Choices.Length - 1; custom.Text = settings.Model; }
        Provider.SelectionChanged += delegate { ModelChanged(); };
        custom.TextChanged += delegate { ModelChanged(); };
        KeyBox.PasswordChanged += delegate {
            if (loading) return;
            settings.SetKey(Settings.Vendor(Model), KeyBox.Password);
            Save();
            UpdateKeyHint();
            warmup.Stop();
            warmup.Start();
        };
        Target.Items.Add("Whole screen");
        Target.SelectedIndex = 0;
        Target.DropDownOpened += delegate { RefreshApps(); };
        loading = false;
        ModelChanged();
    }

    void ModelChanged() {
        var choice = Choice;
        Get<TextBox>("CustomModel").Visibility = choice != null && choice.Spec == Custom ? Visibility.Visible : Visibility.Collapsed;
        Label("ModelHint", choice == null ? "" : choice.About);
        bool wasLoading = loading;
        loading = true;
        KeyBox.Password = settings.Key(Settings.Vendor(Model));
        loading = wasLoading;
        if (!loading && Model.Contains(":")) { settings.Model = Model; Save(); }
        local = LocalModel.State.Unknown;
        UpdateModel();
        warmup.Stop();
        warmup.Start();
    }

    void UpdateKeyHint() {
        string vendor = Settings.Vendor(Model);
        string hint;
        bool needsKey = true;
        if (Model == "fake:demo") { hint = "The demo needs no key."; needsKey = false; }
        else if (vendor == "ollama" || vendor == "lmstudio" || vendor == "vllm") { hint = "Runs on this PC, so no key is needed."; needsKey = false; }
        else if (vendor == "chatgpt" || vendor == "codex") { hint = "No key needed: install Codex and sign in with your ChatGPT account once."; needsKey = false; }
        else if (KeyBox.Password.Length > 0) hint = "Key saved and locked to your Windows account.";
        else hint = "Paste your key above. It is saved locked to your Windows account and only sent to " + FriendlyName(Model) + ".";
        Label("KeyHint", hint);
        KeyBox.Visibility = needsKey ? Visibility.Visible : Visibility.Collapsed;
        Get<Button>("ForgetKey").Visibility = needsKey ? Visibility.Visible : Visibility.Collapsed;
        var help = Get<Button>("KeyHelp");
        help.Visibility = KeyPages.ContainsKey(vendor) ? Visibility.Visible : Visibility.Collapsed;
        ((TextBlock)help.Content).Text = vendor == "ollama" ? "Get Ollama" : vendor == "chatgpt" || vendor == "codex" ? "Get Codex" : "Where do I get a key?";
    }

    void UpdateModel() {
        bool demo = Model == "fake:demo";
        Target.Visibility = demo ? Visibility.Collapsed : Visibility.Visible;
        UpdateLocal();
        KeyBox.IsEnabled = !demo;
        Get<Button>("ForgetKey").IsEnabled = !demo && settings.Keys.ContainsKey(Settings.Vendor(Model));
        Label("Model", FriendlyName(Model));
        UpdateKeyHint();
        UpdateLive();
        UpdateTeach();
        if (active == null) {
            Label("TaskName", demo ? "Try the demo" : OnOllama && local == LocalModel.State.NoOllama ? "Ollama is not running" :
                OnOllama && local == LocalModel.State.Missing ? "One download to go" : "Ready");
            Log.Text = demo ? "Type anything, or pick an example above, and press Run. The demo shows a practice plan; nothing is clicked or sent." :
                OnOllama && local == LocalModel.State.NoOllama ? "The local AI runs in Ollama, a free program. Install it or start it, then come back to this window." :
                OnOllama && local == LocalModel.State.Missing ? "Ollama does not have this model yet. Download it once with the button above; then it runs on this PC, without an account." :
                "Type what you want and press Run. Glidepath asks before it looks at your screen.";
        }
    }

    void FinishWelcome() {
        Get<Border>("Welcome").Visibility = Visibility.Collapsed;
        settings.Welcomed = true;
        Save();
    }

    void OpenKeyPage() {
        string url;
        if (KeyPages.TryGetValue(Settings.Vendor(Model), out url))
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
    }

    void ForgetKey() {
        settings.SetKey(Settings.Vendor(Model), null);
        loading = true;
        KeyBox.Clear();
        loading = false;
        Save();
        UpdateModel();
        Prewarm();
    }

    string Transcriber(bool continuous) {
        return continuous ? new[] { null, "whisper-local:whisper-1", "openai:gpt-4o-mini-transcribe", null }[SpeechSource.SelectedIndex] : null;
    }

    // Start the planner for the chosen model in the background, so the next
    // request skips Python start-up. The brain sends nothing to any provider
    // until a request opens a session.
    void Prewarm() {
        if (active != null || !Model.Contains(":")) return;
        try { EnsureBrain(Model, KeysFor(null), null); }
        // A key for a vendor without a known variable fails at Run with a clear message.
        catch (ArgumentException) { warm = null; }
    }

    Brain EnsureBrain(string model, Dictionary<string,string> keys, string stt) {
        if (Warm(model, keys, stt)) return warm;
        if (warm != null) warm.Dispose();
        warm = null;
        warm = Brain.Start(model, keys, stt, Early(stt));
        return warm;
    }

    bool Early(string stt) { return stt != null && settings.SpeechEarly; }

    bool Warm(string model, Dictionary<string,string> keys, string stt) {
        return warm != null && warm.Serves(model, keys, stt, Early(stt));
    }

    void RefreshApps() {
        string selected = Target.SelectedItem as string;
        var names = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
        instances.Clear();
        IntPtr own = new WindowInteropHelper(panel).Handle;
        foreach (var p in Process.GetProcesses()) using (p) {
            try {
                if (p.MainWindowHandle != IntPtr.Zero && p.MainWindowHandle != own && names.Add(p.ProcessName))
                    instances[p.ProcessName] = p.Id;
            } catch (InvalidOperationException) { continue; }
        }
        Target.Items.Clear();
        Target.Items.Add("Whole screen");
        foreach (string name in names) Target.Items.Add(name);
        Target.SelectedIndex = Math.Max(0, Target.Items.IndexOf(selected));
    }

    void SelectMode(string next) {
        mode = next;
        int index = Array.IndexOf(Modes, mode);
        for (int i = 0; i < ModeButtons.Length; i++) {
            Button button = Get<Button>(ModeButtons[i]);
            button.SetResourceReference(Control.BackgroundProperty, i == index ? "Accent" : "Card");
            button.SetResourceReference(Control.ForegroundProperty, i == index ? "OnAccent" : "Ink");
            button.FontWeight = i == index ? FontWeights.SemiBold : FontWeights.Normal;
        }
        Label("Description", ModeText[index]);
        Get<Button>("Run").Content = ModeNames[index] + " ↵";
        if (settings.Mode != mode) { settings.Mode = mode; Save(); }
    }

    void ShowHistory() {
        Recent.ItemsSource = null;
        Recent.ItemsSource = settings.History;
        Get<Button>("History").IsEnabled = settings.History.Count > 0 && active == null;
    }

    [STAThread]
    static int Main(string[] args) {
        bool recognition = args.Contains("--recognition-test");
        if (args.Contains("--mic-check")) return MicCheck();
        if (args.Contains("--settings-test")) {
            try { return SettingsTest(); }
            catch (Exception e) { File.WriteAllText("settings-test.txt", e.ToString()); return 1; }
        }
        bool voiceTest = args.Contains("--voice-test");
        bool smoke = args.Contains("--smoke");
        bool chromeTest = args.Contains("--chrome-test");
        bool test = smoke || voiceTest || chromeTest || recognition;
        bool created;
        using (var single = new Mutex(true, @"Local\Glidepath.Desktop", out created))
        using (var showRequest = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\Glidepath.Show")) {
            if (!created && !test) { showRequest.Set(); return 0; }
            var app = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
            string settingsPath = test ? TestSettingsPath() : Settings.DefaultPath;
            try {
                var desktop = new Desktop(settingsPath);
                if (test) return desktop.RunTest(app, recognition, chromeTest, voiceTest);
                if (args.Contains("--local") && desktop.Model == LocalModel.Large)
                    desktop.Provider.SelectedItem = Choices.First(c => c.Spec == LocalModel.ForThisPc());
                desktop.AttachTray();
                ThreadPool.RegisterWaitForSingleObject(showRequest, delegate {
                    app.Dispatcher.BeginInvoke(new Action(desktop.Show));
                }, null, Timeout.Infinite, false);
                desktop.panel.Loaded += delegate { desktop.Prompt.Focus(); desktop.Prewarm(); };
                return app.Run(desktop.panel);
            } catch (Exception e) {
                if (test) File.WriteAllText("smoke.txt", e.ToString());
                else MessageBox.Show(e.Message, "Glidepath");
                return 1;
            }
        }
    }
}
