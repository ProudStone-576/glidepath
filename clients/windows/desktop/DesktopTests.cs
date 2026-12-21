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
        Provider.SelectedItem = Choices.First(c => c.Spec == "ollama:qwen3-vl:2b");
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
        ok &= File.Exists(settingsPath) && Settings.Load(settingsPath).History.Count == 1;
        report.Add("History " + settings.History.Count + ", saved " + File.Exists(settingsPath));
        File.WriteAllText("smoke.txt", (ok ? "Passed" : "Failed") + Environment.NewLine + string.Join(Environment.NewLine, report));
        return ok ? 0 : 1;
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
            "{\"verdict\":\"unconfirmed\",\"checks\":[{\"goal\":\"start it at 3:15\",\"shows\":[\"3:15\"],\"seen\":false}],\"turns\":3,\"steps\":4}"));
        return verified[0].StartsWith("✓  Confirmed") && verified[1].Contains("✓ play the first video") &&
            verified[1].Contains("seen)") && verified[2].Contains("all checks hold") && verified[3].Contains("3 steps, 2 model turns") &&
            missing[0].StartsWith("?  Not confirmed") && missing[1].Contains("· start it at 3:15") && missing[1].Contains("not seen)");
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
                { "retired model moves on", Settings.Current("gemini:gemini-2.5-flash") == "gemini:gemini-3.5-flash-lite" &&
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
