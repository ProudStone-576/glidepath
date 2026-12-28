using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Speech.Recognition;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

sealed partial class Desktop {
    static string TestSettingsPath() {
        return Path.Combine(Path.GetTempPath(), "glidepath-test-" + Guid.NewGuid().ToString("N"), "settings.json");
    }

    async System.Threading.Tasks.Task<int> ChromeTest() {
        foreach (var invalid in new[] { "open chrome and buy something", "open chrome.exe", "open chrome --help", "start cmd" })
            if (AppLaunch.Resolve(invalid) != null) throw new InvalidDataException("Unsafe launch match");
        SelectMode("drive");
        Prompt.Text = "open chrome";
        await Run();
        if (!Log.Text.Contains("demo only works in Preview")) throw new InvalidOperationException("Demo acted");
        Provider.SelectedItem = Choices.First(c => c.Spec == "ollama:qwen3-vl:2b-instruct");
        warmup.Stop();
        var watch = Stopwatch.StartNew();
        await Run();
        long dispatch = watch.ElapsedMilliseconds;
        if (Get<TextBlock>("Status").Text != "Launched") throw new InvalidOperationException(Log.Text);
        while (watch.ElapsedMilliseconds < 12000) {
            bool visible = false;
            foreach (var chrome in Process.GetProcessesByName("chrome")) using (chrome) {
                if (chrome.MainWindowHandle != IntPtr.Zero) visible = true;
            }
            if (visible) {
                File.WriteAllText("launch-test.txt", "Chrome dispatch " + dispatch + " ms. Chrome window present at " +
                    watch.ElapsedMilliseconds + " ms. Rejected all four non-launch inputs.");
                return 0;
            }
            await System.Threading.Tasks.Task.Delay(100);
        }
        throw new TimeoutException("No Chrome window detected.");
    }

    void Preview() {
        Snapshot("preview.png", 900);
        Get<Border>("Settings").Visibility = Visibility.Visible;
        Snapshot("preview-settings.png", 2000, true);
        Get<Border>("Settings").Visibility = Visibility.Collapsed;
        AskToShow("play tame impala", "Player");
        Snapshot("preview-teach.png", 900);
        CloseTeach();
    }

    // scrolled: the whole content, also what a screen this low has to scroll to.
    void Snapshot(string name, double height, bool scrolled = false) {
        var view = (FrameworkElement)panel.Content;
        view.InvalidateMeasure();
        view.Measure(new Size(440, height));
        view.Arrange(new Rect(0, 0, 440, view.DesiredSize.Height));
        view.UpdateLayout();
        var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(440, (int)Math.Ceiling(view.ActualHeight), 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(scrolled ? (Visual)((ScrollViewer)((Border)view).Child).Content : view);
        var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
        encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
        using (var file = File.Create(name)) encoder.Save(file);
    }

    // Two demo requests on one warm planner: the first pays for start-up, the
    // second shows what every later request costs.
    async System.Threading.Tasks.Task<int> Smoke() {
        if (Theme.RequestedDark("Turn on dark mode in Windows") != true ||
            Theme.RequestedDark("Switch Windows to light mode.") != false ||
            Theme.RequestedDark("Don't turn on dark mode") != null ||
            Theme.RequestedDark("Turn on dark mode in Chrome") != null ||
            Theme.RequestedDark("Turn on dark mode and type a message") != null)
            throw new InvalidDataException("Windows theme request mismatch");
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
        var more = await ConversationCheck();
        foreach (var check in ShowingCheck()) more.Add(check.Key, check.Value);
        more.Add("drawings from the planner reach the screen", await GuideDraws(report));
        foreach (var check in more) report.Add((check.Value ? "ok    " : "FAIL  ") + check.Key);
        ok &= more.Values.All(v => v);
        ok &= File.Exists(settingsPath) && Settings.Load(settingsPath).History.Count == 1;
        report.Add("History " + settings.History.Count + ", saved " + File.Exists(settingsPath));
        File.WriteAllText("smoke.txt", (ok ? "Passed" : "Failed") + Environment.NewLine + string.Join(Environment.NewLine, report));
        return ok ? 0 : 1;
    }

    void Hears(string json) {
        Receive(new System.Web.Script.Serialization.JavaScriptSerializer().Deserialize<Dictionary<string,object>>(json));
    }

    void Says(string role, string text, bool final) {
        Hears("{\"transcript\":{\"role\":\"" + role + "\",\"text\":\"" + text + "\",\"final\":" + (final ? "true" : "false") + "}}");
    }

    // The panel's side of a realtime conversation, with the lines the host
    // would send: no microphone, no AI.
    async System.Threading.Tasks.Task<Dictionary<string,bool>> ConversationCheck() {
        var checks = new Dictionary<string,bool>();
        if (buddy.IsVisible) buddy.Close();
        buddy = new Companion();
        buddy.Wear(settings);
        live = true;
        realtime = "gemini-live:gemini-4-live";
        heard = handled = "";
        Log.Text = "";
        using (active = new Session(delegate { })) {
            var parts = Get<StackPanel>("Controls").Children.Cast<FrameworkElement>().ToList();
            var seen = parts.Where(p => p.Visibility == Visibility.Visible).ToList();
            EnableControls(true);
            checks.Add("only the prompt can be used while talking", parts.All(p => p.IsEnabled == (p.Name == "PromptBar")));
            TuckControls(true);
            checks.Add("the prompt stays in the small panel", parts.Where(p => p.Visibility == Visibility.Visible).Select(p => p.Name).SequenceEqual(new[] { "PromptBar" }));
            TuckControls(false);
            checks.Add("the panel comes back as it was", parts.Where(p => p.Visibility == Visibility.Visible).SequenceEqual(seen));

            Hears("{\"live\":{\"on\":true,\"provider\":\"gemini-live\",\"error\":null}}");
            Hears("{\"level\":50}");
            checks.Add("the level moves the cursor", buddy.Level == 0.5);
            Hears("{\"activity\":{\"who\":\"user\",\"active\":true}}");
            Says("user", "make your text", false);
            Says("user", "make your text bigger", true);
            Says("user", "make your text bigger", true);
            checks.Add("a request about the look is done once", settings.TextSize == Look.Sizes[2] && Log.Text.Contains("Text size: large"));
            Says("user", "use yellow for your text", false);
            await System.Threading.Tasks.Task.Delay(1700);
            checks.Add("a pause ends the sentence", settings.TextColor == "#FFE14D");
            Says("agent", "Your text is", false);
            Says("agent", "Your text is yellow now.", true);
            checks.Add("the answer is in the log", answer == "Your text is yellow now." && Log.Text.Contains(answer));
            Hears("{\"draw\":{\"add\":{\"key\":7,\"shape\":\"answer\",\"points\":[[40,40]],\"text\":\"## Title\\nAll of it\",\"text_area\":[40,40,300,200]}}}");
            checks.Add("a written answer is also in the log", buddy.Board.Count == 1 && Log.Text.Contains("All of it") && !Log.Text.Contains("##"));
            Prompt.Text = "slow down your cursor";
            await SendTyped();
            checks.Add("typing works in the same conversation", settings.Pointer == "fast" && Prompt.Text.Length == 0 && Log.Text.Contains("You typed"));
            checks.Add("nothing ended it", !active.Stopped);
            Says("user", "Stop.", true);
            checks.Add("saying stop stops", active.Stopped);
        }
        using (active = new Session(delegate { })) {
            ToggleOrStop();
            checks.Add("the shortcut stops and shows the panel", active.Stopped && panel.IsVisible);
            panel.Hide();
        }
        active = null;
        realtime = null;
        live = false;
        EnableControls(false);
        Prompt.Text = "Make your text normal";
        await Run();
        checks.Add("a look request needs no AI", settings.TextSize == 1 && active == null && Log.Text.Contains("without the AI"));
        return checks;
    }

    // The planner, the host and the overlay of this package, with a script
    // instead of an AI: it draws, writes an answer and clicks nothing.
    async System.Threading.Tasks.Task<bool> GuideDraws(List<string> report) {
        string script = Path.Combine(Path.GetDirectoryName(settingsPath), "guide.txt");
        File.WriteAllText(script, "step 1 120 140 \"Start here\"\narrow 420 330 180 180 \"Then this one\"\n" +
            "answer \"## Saving\\nPress **Save** to keep it.\"\nsay \"Press Save.\"\ndone\n");
        Environment.SetEnvironmentVariable("GLIDEPATH_FAKE_SCRIPT_FILE", script);
        SelectMode("guide");
        buddy = new Companion();
        buddy.Wear(settings);
        Log.Text = "";
        using (var brain = Brain.Start("fake:script", new Dictionary<string,string>(), null))
        using (active = new Session(Receive, brain)) {
            var host = active.Run(new Request { Model = "fake:script", Mode = "guide", Text = "Where do I save this?", Draw = true, TextSize = settings.TextSize });
            if (await System.Threading.Tasks.Task.WhenAny(host, System.Threading.Tasks.Task.Delay(60000)) != host) throw new TimeoutException("Guide did not end. " + Log.Text);
            await host;
        }
        active = null;
        SelectMode("dry-run");
        await System.Threading.Tasks.Task.Delay(600);
        report.Add(Log.Text);
        var picture = new System.Windows.Media.Imaging.RenderTargetBitmap((int)buddy.ActualWidth, (int)buddy.ActualHeight, 96, 96, PixelFormats.Pbgra32);
        picture.Render(buddy);
        DrawingTest.Save(picture, "overlay.png");
        report.Add("Drawings shown: " + buddy.Board.Shown + ", still up: " + buddy.Board.Count);
        bool drawn = buddy.Board.Shown == 3 && buddy.Board.Count > 0 && Log.Text.Contains("Press Save to keep it.");
        buddy.Wipe();
        buddy.Close();
        return drawn && buddy.Board.Count == 0;
    }

    static int MicCheck() {
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        int recorded = 0, speechPeak = 0, frames = 0;
        string heard = "";
        app.Dispatcher.BeginInvoke(new Action(async () => {
            string report;
            var recorder = new Microphone();
            var engine = new SpeechRecognitionEngine();
            try {
                recorder.Start(frame => { frames++; recorded = Math.Max(recorded, RecorderLevel(frame)); }, delegate { });
                SpeechInput.Configure(engine);
                engine.SetInputToDefaultAudioDevice();
                engine.AudioLevelUpdated += (s,e) => speechPeak = Math.Max(speechPeak, e.AudioLevel);
                engine.SpeechRecognized += (s,e) => heard += e.Result.Text + " ";
                engine.RecognizeAsync(RecognizeMode.Multiple);
                await System.Threading.Tasks.Task.Delay(6000);
                engine.RecognizeAsyncCancel();
                report = "device: " + (MicState.Problem() ?? "ok") + Environment.NewLine +
                    "recorder frames " + frames + ", recorder level " + recorded + Environment.NewLine +
                    "windows speech level " + speechPeak + ", heard: " + heard.Trim() + Environment.NewLine +
                    "diagnosis: " + (heard.Length > 0 ? "working" : Diagnose(recorded, speechPeak));
            } catch (InvalidOperationException e) { report = "error: " + e.Message; }
            recorder.Dispose();
            engine.Dispose();
            File.WriteAllText("mic-check.txt", report);
            app.Shutdown(0);
        }));
        return app.Run();
    }

    // Proof of done as the brain sends it, deserialized like the host's lines.
    static bool ReceiptCheck() {
        var json = new System.Web.Script.Serialization.JavaScriptSerializer();
        var verified = ReceiptText.Lines(json.Deserialize<Dictionary<string,object>>(
            "{\"verdict\":\"verified\",\"checks\":[{\"goal\":\"play the first video\",\"shows\":[\"youtube.com/watch\"],\"seen\":true}],\"evidence\":\"all checks hold\",\"turns\":2,\"steps\":3}"));
        var missing = ReceiptText.Lines(json.Deserialize<Dictionary<string,object>>(
            "{\"verdict\":\"unconfirmed\",\"checks\":[{\"goal\":\"start it at 3:15\",\"shows\":[\"3:15\"],\"seen\":false}],\"after\":[\"Filed 7968\"],\"turns\":3,\"steps\":4}"));
        return verified[0].StartsWith("✓  Confirmed") && verified[1].Contains("✓ play the first video") &&
            verified[1].Contains("seen)") && verified[2].Contains("all checks hold") && verified[3].Contains("3 steps, 2 model turns") &&
            missing[0].StartsWith("?  Not confirmed") && missing[1].Contains("· start it at 3:15") && missing[1].Contains("not seen)") &&
            missing[2].Contains("The screen then said: “Filed 7968”") &&
            ReceiptText.Header("answered").Contains("nothing on the screen was changed");
    }

    static void LookCheck(Dictionary<string,bool> checks, string path) {
        var s = new Settings { LiveModel = "gemini-live:gemini-4-live", TextColor = "#FFE14D", BackColor = "#000000", TextSize = 1.7, Pointer = "slow", DrawOnScreen = false, SpeechEarly = true };
        s.Save(path);
        var back = Settings.Load(path);
        checks.Add("voice and look kept", back.LiveModel == s.LiveModel && back.TextColor == s.TextColor && back.BackColor == s.BackColor &&
            back.TextSize == 1.7 && back.Pointer == "slow" && !back.DrawOnScreen && back.SpeechEarly);
        File.WriteAllText(path, "{\"Model\":\"openai:gpt-6-luna\"}");
        back = Settings.Load(path);
        checks.Add("older settings get the usual look", back.LiveModel == null && back.TextColor == Look.DefaultText && back.BackColor == Look.DefaultBack &&
            back.TextSize == 1 && back.Pointer == "instant" && back.DrawOnScreen && !back.SpeechEarly);
        File.WriteAllText(path, "{\"TextColor\":\"red\",\"BackColor\":\"#12\",\"TextSize\":90,\"Pointer\":\"warp\"}");
        back = Settings.Load(path);
        checks.Add("a bad look falls back", back.TextColor == Look.DefaultText && back.BackColor == Look.DefaultBack && back.TextSize == Look.Sizes.Last() && back.Pointer == "instant");

        Func<string,string> saved = vendor => vendor == "openai" ? "sk-o" : vendor == "gemini" ? "g-key" : "";
        Func<string,string,string,string,string> keys = (model, key, stt, live) =>
            string.Join(" ", KeysFor(model, key, stt, live, saved).OrderBy(k => k.Key).Select(k => k.Key + "=" + k.Value));
        checks.Add("only the keys that are needed", keys("anthropic:claude", "a-key", null, "") == "anthropic=a-key" && keys("ollama:qwen", "", null, null) == "" &&
            keys("fake:demo", "typed", null, null) == "");
        checks.Add("the voice model's key goes along", keys("anthropic:claude", "a-key", null, "gemini-live:gemini-4-live") == "anthropic=a-key gemini=g-key" &&
            keys("ollama:qwen", "", null, "openai-realtime:gpt-realtime-2.1") == "openai=sk-o");
        checks.Add("the transcriber's key goes along", keys("gemini:flash", "g-new", "openai:gpt-4o-transcribe", "gemini-live:gemini-4-live") == "gemini=g-new openai=sk-o");
        checks.Add("planner reused only with the same keys", Brain.SameKeys(new Dictionary<string,string> { { "a", "1" } }, new Dictionary<string,string> { { "a", "1" } }) &&
            !Brain.SameKeys(new Dictionary<string,string> { { "a", "1" } }, new Dictionary<string,string> { { "a", "2" } }) &&
            !Brain.SameKeys(new Dictionary<string,string> { { "a", "1" } }, new Dictionary<string,string> { { "b", "1" } }) &&
            !Brain.SameKeys(new Dictionary<string,string>(), new Dictionary<string,string> { { "a", "1" } }));
        checks.Add("only the new words of a sentence count", Rest("make your text bigger", "") == "make your text bigger" && Rest("make your text bigger please", "make your text bigger") == "please" &&
            Rest("make your text bigger, and stop drawing", "make your text bigger") == "stop drawing" && Rest("open Paint", "make") == "open Paint");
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
                { "receipt lines", ReceiptCheck() },
                { "the local model suits the PC", LocalModel.For(16UL << 30) == LocalModel.Best && LocalModel.For(8UL << 30) == LocalModel.Small &&
                    Choices.Any(c => c.Spec == LocalModel.ForThisPc()) },
                { "a missing local model is noticed", LocalModel.Has("{\"models\":[{\"name\":\"qwen3-vl:4b-instruct\"}]}", "qwen3-vl:4b-instruct") &&
                    !LocalModel.Has("{\"models\":[{\"name\":\"qwen3-vl:4b\"}]}", "qwen3-vl:4b-instruct") && !LocalModel.Has("{}", "qwen3-vl:4b-instruct") },
                { "how far a download is", LocalModel.Far("{\"status\":\"pulling\",\"total\":3300000000,\"completed\":1650000000}").StartsWith("50% of 3") &&
                    LocalModel.Far("{\"status\":\"pulling manifest\"}") == null },
                { "retired model moves on", Settings.Current("gemini:gemini-2.5-flash") == "gemini:gemini-3.5-flash-lite" &&
                    Settings.Current("ollama:qwen3-vl:2b") == "ollama:qwen3-vl:2b-instruct" &&
                    Settings.Current("openai:gpt-6-luna") == "openai:gpt-6-luna" },
                { "routine name", Settings.RoutineName("  open\tmail \n inbox ") == "open mail inbox" &&
                    Settings.RoutineName(new string('a', 90)).Length == Settings.RoutineNameLimit },
            };
            var plan = new Dictionary<string,object> { { "request", "search cats" }, { "target", "Chrome" }, { "steps", new object[0] } };
            for (int i = 0; i < Settings.RoutineLimit + 3; i++) s.SaveRoutine("routine " + i, plan);
            s.SaveRoutine("ROUTINE 5", plan);
            s.Save(path);
            var routines = Settings.Load(path);
            checks.Add("routines capped, same name replaced", routines.Routines.Count == Settings.RoutineLimit &&
                routines.Routines[0].Name == "ROUTINE 5" && routines.Routines.Count(r => r.Name.Equals("routine 5", StringComparison.OrdinalIgnoreCase)) == 1);
            var row = routines.RoutineRows()[0] as Dictionary<string,object>;
            checks.Add("routine rows for the host", row != null && (string)row["name"] == "ROUTINE 5" &&
                (string)((Dictionary<string,object>)row["plan"])["target"] == "Chrome");
            File.WriteAllText(path, "{ not json");
            checks.Add("damaged file falls back", Settings.Load(path).Model == "fake:demo");
            back.Keys["openai"] = "AAAA";
            checks.Add("foreign key is dropped", back.Key("openai") == "" && !back.Keys.ContainsKey("openai"));
            LookCheck(checks, path);
            RoutineCheck(checks, path);
            LookTest.Add(checks);
            DrawingTest.Add(checks);
            File.WriteAllText("settings-test.txt", string.Join(Environment.NewLine, checks.Select(c => (c.Value ? "ok    " : "FAIL  ") + c.Key)));
            return checks.Values.All(v => v) ? 0 : 1;
        } finally {
            Directory.Delete(Path.GetDirectoryName(path), true);
        }
    }

    int RunTest(Application app, bool recognition, bool chromeTest, bool voiceTest) {
        if (!recognition && !voiceTest && !chromeTest) return RunPreviewTest(app);
        warmup.Stop();
        app.Exit += delegate {
            warmup.Stop();
            if (warm != null) warm.Dispose();
        };
        if (recognition) {
            app.Dispatcher.BeginInvoke(new Action(async () => {
                try { File.WriteAllText("recognition.txt",await VoiceTest.Recognize()); app.Shutdown(0); }
                catch (Exception e) { File.WriteAllText("recognition.txt",e.ToString()); app.Shutdown(1); }
            }));
            return app.Run();
        }
        if (chromeTest) {
            app.Dispatcher.BeginInvoke(new Action(async () => {
                try { app.Shutdown(await ChromeTest()); }
                catch (Exception e) { File.WriteAllText("launch-test.txt",e.ToString()); app.Shutdown(1); }
            }));
            return app.Run();
        }
        if (voiceTest) {
            app.Dispatcher.BeginInvoke(new Action(async () => {
                try { await VoiceTest.Run(); app.Shutdown(0); }
                catch (Exception e) { File.WriteAllText("voice-test.txt",e.ToString()); app.Shutdown(1); }
            }));
            return app.Run();
        }
        throw new InvalidOperationException("Unknown test");
    }

    int RunPreviewTest(Application app) {
        Preview();
        Provider.ApplyTemplate();
        UpdateModel();
        app.Dispatcher.BeginInvoke(new Action(async () => {
            int code = 1;
            try { code = await Smoke(); }
            catch (Exception e) { File.WriteAllText("smoke.txt", e.ToString()); }
            finally {
                if (warm != null) warm.Dispose();
                try { Directory.Delete(Path.GetDirectoryName(settingsPath), true); }
                catch (IOException error) { Trace.TraceWarning(error.Message); }
            }
            app.Shutdown(code);
        }));
        return app.Run();
    }
}
