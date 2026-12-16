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

sealed class Desktop {
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr hwnd, int id, uint mods, uint key);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hwnd, int id);
    [DllImport("user32.dll")] static extern bool DestroyIcon(IntPtr icon);

    static readonly string[] Presets = {
        "fake:demo",
        "chatgpt:",
        "anthropic:claude-sonnet-5-5",
        "anthropic:claude-haiku-5-5",
        "openai:gpt-6-luna",
        "gemini:gemini-2.5-flash",
        "openrouter:anthropic/claude-haiku-5.5",
        "ollama:qwen3-vl:8b",
        "ollama:gemma3",
    };
    static readonly string[] Modes = { "dry-run", "background", "drive", "guide" };
    static readonly string[] ModeButtons = { "Dry", "BackgroundMode", "Drive", "Guide" };
    static readonly string[] ModeText = {
        "Shows planned steps without clicking or typing.",
        "Works inside the target app. Your pointer stays put.",
        "Controls your pointer and keyboard. Esc twice stops.",
        "Guides you through the task. You take each action.",
    };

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
    SpeechRecognitionEngine speech;
    bool live, stopped, loading;
    string mode, answer, releasesUrl;
    int steps;

    T Get<T>(string name) where T:class { return (T)panel.FindName(name); }
    TextBox Prompt { get { return Get<TextBox>("Prompt"); } }
    TextBox Log { get { return Get<TextBox>("Log"); } }
    ComboBox Provider { get { return Get<ComboBox>("Provider"); } }
    ComboBox Target { get { return Get<ComboBox>("Target"); } }
    ComboBox SpeechSource { get { return Get<ComboBox>("SpeechSource"); } }
    PasswordBox KeyBox { get { return Get<PasswordBox>("Key"); } }
    ListBox Recent { get { return Get<ListBox>("Recent"); } }
    string Model { get { return Provider.Text.Trim(); } }
    void Click(string name, Action action) { Get<Button>(name).Click += delegate { action(); }; }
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
        Click("Stop", StopActive);
        Click("Mic", Dictate);
        Click("Live", async () => await Run(true));
        Click("ForgetKey", ForgetKey);
        Click("Copy", () => { if (Log.Text.Length > 0) Clipboard.SetText(Log.Text); });
        for (int i = 0; i < Modes.Length; i++) {
            string next = Modes[i];
            Click(ModeButtons[i], () => SelectMode(next));
        }
        panel.PreviewKeyDown += async (s,e) => await Shortcut(e);
        Prompt.TextChanged += delegate { Get<TextBlock>("Hint").Visibility = Prompt.Text.Length == 0 ? Visibility.Visible : Visibility.Hidden; };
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
        SpeechSource.SelectedIndex = Math.Max(0, Math.Min(2, settings.SpeechSource));
        SpeechSource.SelectionChanged += delegate { settings.SpeechSource = SpeechSource.SelectedIndex; Save(); };
        ConfigureModels();
        SelectMode(Modes.Contains(settings.Mode) ? settings.Mode : "dry-run");
        ShowHistory();
        timer.Interval = TimeSpan.FromSeconds(1);
        timer.Tick += delegate { Label("Time", clock.Elapsed.ToString(@"m\:ss")); };
        warmup.Tick += delegate { warmup.Stop(); Prewarm(); };
        panel.Closed += delegate {
            SystemEvents.UserPreferenceChanged -= ThemeChanged;
            if (buddy != null && buddy.IsVisible) buddy.Close();
            if (mic != null) mic.Dispose();
            if (active != null) active.Cancel();
            if (speech != null) speech.Dispose();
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
        if (e.Key == Key.Escape && active == null) { e.Handled = true; panel.Hide(); }
        else if (e.Key == Key.Enter && Prompt.IsKeyboardFocused) { e.Handled = true; await Run(); }
        else if (e.Key == Key.Up && Prompt.IsKeyboardFocused && Prompt.Text.Length == 0 && settings.History.Count > 0) {
            e.Handled = true;
            Prompt.Text = settings.History[0].Text;
            Prompt.CaretIndex = Prompt.Text.Length;
        } else if (ctrl && active == null && e.Key >= Key.D1 && e.Key <= Key.D4) {
            e.Handled = true;
            SelectMode(Modes[e.Key - Key.D1]);
        } else if (ctrl && e.Key == Key.OemComma) { e.Handled = true; Toggle("Settings"); }
        else if (ctrl && e.Key == Key.L && active == null) { e.Handled = true; await Run(true); }
    }

    void ConfigureModels() {
        loading = true;
        Provider.ItemsSource = Presets;
        Provider.AddHandler(TextBox.TextChangedEvent, new TextChangedEventHandler(delegate {
            panel.Dispatcher.BeginInvoke(new Action(ModelChanged));
        }));
        Provider.Text = settings.Model;
        KeyBox.PasswordChanged += delegate {
            if (loading) return;
            settings.SetKey(Settings.Vendor(Model), KeyBox.Password);
            Save();
            UpdateKeyHint();
            warmup.Stop();
            warmup.Start();
        };
        Target.Items.Add("Primary screen");
        Target.SelectedIndex = 0;
        Target.DropDownOpened += delegate { RefreshApps(); };
        loading = false;
        ModelChanged();
    }

    void ModelChanged() {
        bool wasLoading = loading;
        loading = true;
        KeyBox.Password = settings.Key(Settings.Vendor(Model));
        loading = wasLoading;
        if (!loading && Model.Contains(":")) { settings.Model = Model; Save(); }
        UpdateModel();
        warmup.Stop();
        warmup.Start();
    }

    void UpdateKeyHint() {
        string vendor = Settings.Vendor(Model);
        string hint;
        if (Model == "fake:demo") hint = "Demo needs no key.";
        else if (vendor == "ollama" || vendor == "lmstudio" || vendor == "vllm") hint = "Runs on this PC. No key needed.";
        else if (vendor == "chatgpt" || vendor == "codex") hint = "Uses your ChatGPT plan through the Codex CLI you signed in with. No key needed.";
        else if (KeyBox.Password.Length > 0) hint = "Key saved for " + vendor + ", encrypted for your Windows account.";
        else hint = "Paste a key for " + (vendor.Length == 0 ? "this vendor" : vendor) + ", or set its environment variable.";
        Label("KeyHint", hint);
    }

    void UpdateModel() {
        bool demo = Model == "fake:demo";
        Target.Visibility = demo ? Visibility.Collapsed : Visibility.Visible;
        KeyBox.IsEnabled = !demo;
        Get<Button>("ForgetKey").IsEnabled = !demo && settings.Keys.ContainsKey(Settings.Vendor(Model));
        Label("Model", demo ? "Demo · offline" : Model);
        UpdateKeyHint();
        if (active == null) {
            Label("TaskName", demo ? "Try a demo" : "Ready for a request");
            Log.Text = demo ? "Enter any request to see a scripted plan. No screen capture, clicks or API key." :
                "Review the capture scope and provider before running.";
        }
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
        return continuous ? new[] { null, "whisper-local:whisper-1", "openai:gpt-4o-mini-transcribe" }[SpeechSource.SelectedIndex] : null;
    }

    // Start the planner for the chosen model in the background, so the next
    // request skips Python start-up. The brain sends nothing to any provider
    // until a request opens a session.
    void Prewarm() {
        if (active != null || !Model.Contains(":")) return;
        try { EnsureBrain(Model, KeyBox.Password, null); }
        // A key for a vendor without a known variable fails at Run with a clear message.
        catch (ArgumentException) { warm = null; }
    }

    Brain EnsureBrain(string model, string key, string stt) {
        if (warm != null && warm.Serves(model, key, stt)) return warm;
        if (warm != null) warm.Dispose();
        warm = null;
        warm = Brain.Start(model, key, stt);
        return warm;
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
        Target.Items.Add("Primary screen");
        foreach (string name in names) Target.Items.Add(name);
        Target.SelectedIndex = Math.Max(0, Target.Items.IndexOf(selected));
    }

    void SelectMode(string next) {
        mode = next;
        int index = Array.IndexOf(Modes, mode);
        for (int i = 0; i < ModeButtons.Length; i++) {
            Button button = Get<Button>(ModeButtons[i]);
            button.SetResourceReference(Control.BackgroundProperty, i == index ? "Selected" : "Card");
            button.FontWeight = i == index ? FontWeights.SemiBold : FontWeights.Normal;
        }
        Label("Description", ModeText[index]);
        if (settings.Mode != mode) { settings.Mode = mode; Save(); }
    }

    void ShowHistory() {
        Recent.ItemsSource = null;
        Recent.ItemsSource = settings.History;
        Get<Button>("History").IsEnabled = settings.History.Count > 0 && active == null;
    }

    void Dictate() {
        if (speech != null) { speech.RecognizeAsyncCancel(); return; }
        try {
            speech = new SpeechRecognitionEngine();
            speech.InitialSilenceTimeout = TimeSpan.FromSeconds(15);
            int peak = 0;
            speech.AudioLevelUpdated += (s,e) => peak = Math.Max(peak, e.AudioLevel);
            SpeechInput.Configure(speech);
            speech.SetInputToDefaultAudioDevice();
            speech.RecognizeCompleted += (sender,e) => panel.Dispatcher.BeginInvoke(new Action(() => {
                if (e.Error != null) Log.Text = e.Error.Message;
                else if (!e.Cancelled && e.Result != null) Prompt.Text = e.Result.Text;
                else Log.Text = peak == 0 ? "No microphone signal. Check the mute key and the Windows input device." :
                    "Sound detected, but Windows could not recognize a phrase. Check the speech language or try again.";
                EndSpeech();
            }));
            Label("Status", "Listening");
            Log.Text = "Speak a request. Tap the microphone again to cancel.";
            speech.RecognizeAsync(RecognizeMode.Single);
        } catch (Exception e) {
            EndSpeech();
            Log.Text = "Windows dictation unavailable. " + e.Message;
        }
    }

    void EndSpeech() {
        if (speech != null) speech.Dispose();
        speech = null;
        Label("Status", "Ready");
        Prompt.Focus();
    }

    void Receive(Dictionary<string,object> item) {
        if (item.ContainsKey("ready")) {
            answer = "";
            Append("✓  Connected in " + clock.Elapsed.TotalSeconds.ToString("0.0") + " s");
            buddy.Start();
            if (live) StartVoice();
        } else if (item.ContainsKey("step")) {
            var point = item["point"] as System.Collections.IList;
            if (point != null) buddy.Fly(Convert.ToDouble(point[0]), Convert.ToDouble(point[1]));
            string step = (string)item["step"];
            steps++;
            buddy.Tell("Working", step);
            Append("›  " + step);
        } else if (item.ContainsKey("say")) {
            answer = (string)item["say"];
            Append(answer);
            buddy.Tell("Working", answer);
        } else if (item.ContainsKey("state")) {
            string state = (string)item["state"];
            stopped = state == "Stopped";
            Label("Status", state);
            buddy.Tell(state, state == "Finished" ? answer : state);
        } else if (item.ContainsKey("warning")) Append((string)item["warning"]);
        else if (item.ContainsKey("ok") && !(bool)item["ok"]) Append("×  " + item["reason"]);
    }

    void VoiceFailure(Exception error) {
        if (active == null) return;
        Append(error.Message);
        active.Cancel();
    }

    async System.Threading.Tasks.Task Forward(byte kind, byte[] data) {
        var current = active;
        if (current == null) return;
        try { await current.Send(kind, data); }
        catch (OperationCanceledException) { return; }
        catch (Exception e) { if (active == current) VoiceFailure(e); }
    }

    void StartVoice() {
        Label("Status","Listening");
        buddy.Tell("Listening","Listening");
        if (SpeechSource.SelectedIndex != 0) {
            var gate = new SpeechGate(async frame => {
                if (frame == null) await Forward(3,new byte[0]);
                else await Forward(2,frame);
            });
            mic = new Microphone();
            mic.Start(frame => buddy.Level = gate.Feed(frame), VoiceFailure);
            return;
        }
        var engine = speech = new SpeechRecognitionEngine();
        SpeechInput.Configure(engine);
        engine.SetInputToDefaultAudioDevice();
        engine.AudioLevelUpdated += (s,e) => buddy.Level = e.AudioLevel / 100.0;
        engine.SpeechHypothesized += (s,e) => {
            string phrase = e.Result.Text;
            panel.Dispatcher.BeginInvoke(new Action(() => {
                if (speech == engine) { Prompt.Text = phrase; buddy.Tell("Listening",phrase); }
            }));
        };
        engine.SpeechRecognized += (s,e) => {
            string phrase = e.Result.Text.Trim();
            panel.Dispatcher.BeginInvoke(new Action(async () => {
                if (speech != engine || phrase.Length == 0) return;
                if (phrase.TrimEnd('.','!').Equals("stop", StringComparison.OrdinalIgnoreCase)) {
                    active.Cancel();
                    return;
                }
                Prompt.Text = phrase;
                Append("Heard “" + phrase + "”");
                await Forward(1,System.Text.Encoding.UTF8.GetBytes(phrase));
            }));
        };
        engine.RecognizeCompleted += (s,e) => panel.Dispatcher.BeginInvoke(new Action(() => {
            if (speech == engine) VoiceFailure(e.Error ?? new InvalidOperationException("Voice input ended."));
        }));
        engine.RecognizeAsync(RecognizeMode.Multiple);
    }

    void Append(string line) {
        if (Log.Text.Length > 16000) Log.Text = Log.Text.Substring(8000);
        string stamp = clock.IsRunning ? clock.Elapsed.TotalSeconds.ToString("0.0").PadLeft(5) + "  " : "";
        Log.AppendText((Log.Text.Length == 0 ? "" : Environment.NewLine) + stamp + line);
        Log.ScrollToEnd();
    }

    bool Confirm(string model, string target, string stt) {
        if (model == "fake:demo" && mode != "dry-run") { Log.Text = "Demo needs Dry-run. Choose a real model in Settings for this mode."; return false; }
        if (model == "fake:demo" && !live) return true;
        if (!model.Contains(":")) { Log.Text = "Enter a provider and model in Settings."; return false; }
        if (mode == "background" && target == null) { Log.Text = "Select an open app for Background."; return false; }
        string scope = target == null ? "your primary screen" : "the windows of " + target;
        if (mode == "drive" && !live) return true;
        string action = mode == "background" ? "Glidepath can click and type in that app." : mode == "drive" ? "Drive will ask for control next." : "Glidepath will not click or type.";
        string voice = live ? "The microphone stays on until Stop. Each phrase can start a new task. " +
            (stt == null ? "Windows converts speech to text locally." : "Audio goes to " + stt + ".") + "\n\n" : "";
        string sharing = model == "fake:demo" ? "Use simulated screen and input?" : "Share " + scope + " and your requests with " + model + "?";
        return MessageBox.Show(panel, voice + sharing + "\n\n" + action +
            " Press Esc twice to stop.", "Glidepath · " + mode, MessageBoxButton.OKCancel, MessageBoxImage.Information,
            MessageBoxResult.Cancel) == MessageBoxResult.OK;
    }

    void Busy(bool running) {
        Get<StackPanel>("Controls").IsEnabled = !running;
        Get<Button>("Stop").Visibility = running ? Visibility.Visible : Visibility.Collapsed;
        Get<Button>("History").IsEnabled = !running && settings.History.Count > 0;
        Get<Button>("Options").IsEnabled = !running;
        Get<System.Windows.Shapes.Ellipse>("Dot").SetResourceReference(System.Windows.Shapes.Shape.FillProperty, running ? "Accent" : "Success");
        if (running) {
            clock.Restart();
            timer.Start();
            Label("Time", "0:00");
            Label("Status", "Working");
            Recent.Visibility = Visibility.Collapsed;
            Get<Border>("Settings").Visibility = Visibility.Collapsed;
        } else { timer.Stop(); clock.Stop(); }
    }

    void StopActive() { if (active != null) active.Cancel(); }

    async System.Threading.Tasks.Task Run(bool continuous = false) {
        if (active != null || speech != null) return;
        live = continuous;
        stopped = false;
        steps = 0;
        string task = Prompt.Text.Trim();
        string model = Model;
        string target = model != "fake:demo" && Target.SelectedIndex > 0 ? Target.SelectedItem.ToString() : null;
        if (!live && task.Length == 0) { Prompt.Focus(); return; }
        string stt = Transcriber(live);
        if (model == "fake:demo" && stt != null) { Log.Text = "Use Windows Speech for the offline demo."; return; }
        if (!Confirm(model, target, stt)) return;
        if (buddy != null && buddy.IsVisible) buddy.Close();
        buddy = new Companion();
        Busy(true);
        Label("TaskName", live ? "Live voice · microphone on when ready" : task);
        Log.Text = "";
        bool reused = warm != null && warm.Serves(model, KeyBox.Password, stt);
        Brain brain;
        try { brain = EnsureBrain(model, KeyBox.Password, stt); }
        catch (ArgumentException e) { Busy(false); Log.Text = e.Message; return; }
        Append(reused ? "Planner warm, opening a session…" : "Starting planner…");
        tray.Text = "Glidepath · working";
        using (active = new Session(Receive, brain)) {
            try {
                if (mode == "drive") panel.Hide();
                await active.Run(new Request {
                    Model = model, Key = KeyBox.Password, Mode = mode, Target = target,
                    ProcessId = target == null ? 0 : instances[target], Text = live ? null : task, Transcriber = stt
                });
                Label("Status", stopped ? "Stopped" : "Finished");
            } catch (OperationCanceledException) { Label("Status", "Stopped"); }
            catch (Exception e) { Label("Status", "Failed"); Append(e.Message); }
            finally {
                if (mic != null) { mic.Dispose(); mic = null; }
                if (speech != null) { speech.Dispose(); speech = null; }
                string end = Get<TextBlock>("Status").Text;
                buddy.Tell(end, end == "Finished" ? answer : end, true);
                double seconds = clock.Elapsed.TotalSeconds;
                Busy(false);
                if (!live) {
                    settings.Remember(new HistoryEntry {
                        Text = task, Model = model, Mode = mode, Seconds = Math.Round(seconds, 1), At = DateTime.Now,
                        Outcome = end + " · " + seconds.ToString("0.0") + " s"
                    });
                    Save();
                    ShowHistory();
                }
                tray.Text = "Glidepath";
                if (!panel.IsVisible && end != "Stopped")
                    tray.ShowBalloonTip(4000, "Glidepath · " + end, string.IsNullOrEmpty(answer) ? (live ? "Live voice ended." : task) : answer,
                        end == "Failed" ? Forms.ToolTipIcon.Error : Forms.ToolTipIcon.Info);
                if (mode == "drive" && !panel.IsVisible) Show();
            }
        }
        active = null;
        if (warm != null && !warm.Alive) { warm.Dispose(); warm = null; }
    }

    void Show() { panel.Show(); panel.Activate(); Prompt.Focus(); }

    static System.Drawing.Icon TrayIcon() {
        using (var bitmap = new System.Drawing.Bitmap(32, 32))
        using (var g = System.Drawing.Graphics.FromImage(bitmap))
        using (var accent = new System.Drawing.SolidBrush(System.Drawing.Color.FromArgb(47, 107, 255))) {
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            g.FillEllipse(accent, 1, 1, 30, 30);
            g.FillPolygon(System.Drawing.Brushes.White, new[] {
                new System.Drawing.PointF(7, 15), new System.Drawing.PointF(25, 8),
                new System.Drawing.PointF(19, 25), new System.Drawing.PointF(15.5f, 17.5f)
            });
            IntPtr handle = bitmap.GetHicon();
            try { return (System.Drawing.Icon)System.Drawing.Icon.FromHandle(handle).Clone(); }
            finally { DestroyIcon(handle); }
        }
    }

    void AttachTray() {
        tray.Icon = TrayIcon();
        tray.Text = "Glidepath";
        tray.MouseClick += (s,e) => { if (e.Button == Forms.MouseButtons.Left) Show(); };
        tray.BalloonTipClicked += delegate {
            string url = releasesUrl;
            releasesUrl = null;
            if (url != null) Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
            else Show();
        };
        var menu = new Forms.ContextMenuStrip();
        menu.Items.Add("Show Glidepath", null, delegate { Show(); });
        var stop = (Forms.ToolStripMenuItem)menu.Items.Add("Stop current request", null, delegate { StopActive(); });
        menu.Items.Add("Check for updates", null, async delegate { await CheckForUpdates(); });
        menu.Items.Add(new Forms.ToolStripSeparator());
        menu.Items.Add("Exit", null, delegate { panel.Close(); });
        menu.Opening += delegate { stop.Enabled = active != null; };
        tray.ContextMenuStrip = menu;
        tray.Visible = true;
        panel.SourceInitialized += delegate {
            IntPtr handle = new WindowInteropHelper(panel).Handle;
            if (!RegisterHotKey(handle, 1, 0x4002, 32)) {
                Label("Shortcut", "Open from the system tray");
                return;
            }
            HwndSource.FromHwnd(handle).AddHook(Hotkey);
            panel.Closed += delegate { UnregisterHotKey(handle, 1); };
        };
    }

    // One GET to GitHub, only when asked. The planner's updater accepts a
    // release only if its manifest is signed with Glidepath's update key.
    static async System.Threading.Tasks.Task<Dictionary<string,object>> UpdateStatus() {
        var start = Brain.Command(@"brain\python\python.exe", "-I -B -m glidepath.cli update check --json");
        using (var process = Process.Start(start)) {
            var output = process.StandardOutput.ReadToEndAsync();
            bool exited = await System.Threading.Tasks.Task.Run(() => process.WaitForExit(30000));
            if (!exited) {
                process.Kill();
                throw new TimeoutException("GitHub did not answer within 30 seconds.");
            }
            return new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<Dictionary<string,object>>(await output);
        }
    }

    async System.Threading.Tasks.Task CheckForUpdates() {
        string title = "Glidepath", text;
        object url = null;
        try {
            var result = await UpdateStatus();
            result.TryGetValue("releases_url", out url);
            string status = result["status"] as string;
            if (status == "available") {
                title = "Glidepath " + result["version"] + " is available";
                text = "Verified with Glidepath's update key. Click to open the release.";
                result.TryGetValue("notes_url", out url);
            } else if (status == "up_to_date") {
                text = "You have the latest version.";
                url = null;
            } else {
                object message;
                text = result.TryGetValue("error", out message) || result.TryGetValue("message", out message)
                    ? message.ToString() : "No update information.";
            }
        } catch (System.ComponentModel.Win32Exception e) { text = "Cannot run the updater. " + e.Message; }
        catch (TimeoutException e) { text = e.Message; }
        catch (ArgumentException e) { text = "The updater gave no readable answer. " + e.Message; }
        catch (InvalidOperationException e) { text = "The updater gave no readable answer. " + e.Message; }
        releasesUrl = url as string;
        tray.ShowBalloonTip(6000, title, text, Forms.ToolTipIcon.Info);
    }

    IntPtr Hotkey(IntPtr h, int msg, IntPtr w, IntPtr l, ref bool handled) {
        if (msg == 0x312 && w.ToInt32() == 1) {
            if (panel.IsVisible && panel.IsActive && active == null) panel.Hide(); else Show();
            handled = true;
        }
        return IntPtr.Zero;
    }

    static string TestSettingsPath() {
        return Path.Combine(Path.GetTempPath(), "glidepath-test-" + Guid.NewGuid().ToString("N"), "settings.json");
    }

    void Preview() {
        var view = (FrameworkElement)panel.Content;
        view.Measure(new Size(440, 900));
        view.Arrange(new Rect(0, 0, 440, view.DesiredSize.Height));
        view.UpdateLayout();
        var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(440, (int)Math.Ceiling(view.ActualHeight), 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(view);
        var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
        encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
        using (var file = File.Create("preview.png")) encoder.Save(file);
    }

    // Two demo requests on one warm planner: the first pays for start-up, the
    // second shows what every later request costs.
    async System.Threading.Tasks.Task<int> Smoke() {
        var report = new List<string>();
        bool ok = true;
        for (int round = 1; round <= 2; round++) {
            Prompt.Text = "Test \"quotes\" & Unicode Ω";
            var timing = Stopwatch.StartNew();
            await Run();
            timing.Stop();
            await System.Threading.Tasks.Task.Delay(850);
            string status = Get<TextBlock>("Status").Text;
            int frames = buddy.AnimatedFrames, flights = buddy.Flights;
            report.Add("Round " + round + ": " + status + " in " + timing.ElapsedMilliseconds + " ms, targets " + flights + ", moving frames " + frames);
            report.Add(Log.Text);
            ok &= status == "Finished" && Log.Text.Contains("This is a dry run") && flights > 0 && frames > 1;
        }
        ok &= settings.History.Count == 1 && settings.History[0].Outcome.StartsWith("Finished");
        ok &= File.Exists(settingsPath) && Settings.Load(settingsPath).History.Count == 1;
        report.Add("History " + settings.History.Count + ", saved " + File.Exists(settingsPath));
        File.WriteAllText("smoke.txt", (ok ? "Passed" : "Failed") + Environment.NewLine + string.Join(Environment.NewLine, report));
        return ok ? 0 : 1;
    }

    static int SettingsTest() {
        string path = TestSettingsPath();
        try {
            var s = new Settings();
            s.SetKey("openai", "sk-test-secret-value");
            s.Model = "openai:gpt-6-luna";
            for (int i = 0; i < Settings.HistoryLimit + 5; i++) s.Remember(new HistoryEntry { Text = "task " + i, Outcome = "Finished" });
            s.Remember(new HistoryEntry { Text = "TASK 3", Outcome = "Stopped" });
            s.Save(path);
            string raw = File.ReadAllText(path);
            var back = Settings.Load(path);
            var checks = new Dictionary<string,bool> {
                { "key round-trips", back.Key("openai") == "sk-test-secret-value" },
                { "key not stored in plain text", !raw.Contains("sk-test-secret-value") },
                { "model kept", back.Model == "openai:gpt-6-luna" },
                { "history capped", back.History.Count == Settings.HistoryLimit },
                { "duplicate moved to top", back.History[0].Text == "TASK 3" && back.History.Count(h => h.Text.Equals("task 3", StringComparison.OrdinalIgnoreCase)) == 1 },
                { "unknown vendor has no key", back.Key("gemini") == "" },
                { "vendor parsing", Settings.Vendor("ollama:qwen3-vl:8b") == "ollama" && Settings.Vendor("nothing") == "" },
            };
            File.WriteAllText(path, "{ not json");
            checks.Add("damaged file falls back", Settings.Load(path).Model == "fake:demo");
            back.Keys["openai"] = "AAAA";
            checks.Add("foreign key is dropped", back.Key("openai") == "" && !back.Keys.ContainsKey("openai"));
            File.WriteAllText("settings-test.txt", string.Join(Environment.NewLine, checks.Select(c => (c.Value ? "ok    " : "FAIL  ") + c.Key)));
            return checks.Values.All(v => v) ? 0 : 1;
        } finally {
            Directory.Delete(Path.GetDirectoryName(path), true);
        }
    }

    [STAThread]
    static int Main(string[] args) {
        if (args.Contains("--recognition-test")) {
            try { File.WriteAllText("recognition.txt",VoiceTest.Recognize()); return 0; }
            catch (Exception e) { File.WriteAllText("recognition.txt",e.ToString()); return 1; }
        }
        if (args.Contains("--settings-test")) {
            try { return SettingsTest(); }
            catch (Exception e) { File.WriteAllText("settings-test.txt", e.ToString()); return 1; }
        }
        bool voiceTest = args.Contains("--voice-test");
        bool smoke = args.Contains("--smoke");
        bool test = smoke || voiceTest;
        bool created;
        using (var single = new Mutex(true, @"Local\Glidepath.Desktop", out created))
        using (var showRequest = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\Glidepath.Show")) {
            if (!created && !test) { showRequest.Set(); return 0; }
            var app = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
            string settingsPath = test ? TestSettingsPath() : Settings.DefaultPath;
            try {
                var desktop = new Desktop(settingsPath);
                if (voiceTest) {
                    app.Dispatcher.BeginInvoke(new Action(async () => {
                        try { await VoiceTest.Run(); app.Shutdown(0); }
                        catch (Exception e) { File.WriteAllText("voice-test.txt",e.ToString()); app.Shutdown(1); }
                    }));
                    return app.Run();
                }
                if (smoke) {
                    desktop.Preview();
                    desktop.Provider.ApplyTemplate();
                    desktop.UpdateModel();
                    app.Dispatcher.BeginInvoke(new Action(async () => {
                        int code = 1;
                        try { code = await desktop.Smoke(); }
                        catch (Exception e) { File.WriteAllText("smoke.txt", e.ToString()); }
                        finally {
                            if (desktop.warm != null) desktop.warm.Dispose();
                            try { Directory.Delete(Path.GetDirectoryName(settingsPath), true); } catch (IOException) { }
                        }
                        app.Shutdown(code);
                    }));
                    return app.Run();
                }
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
