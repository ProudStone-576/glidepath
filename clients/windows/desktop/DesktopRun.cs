using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Speech.Recognition;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using Forms = System.Windows.Forms;

sealed partial class Desktop {
    string lastStep, routineRequest;
    bool hasDestination, reportedWait, hotkey;
    Dictionary<string,object> routineOffer;
    void Receive(Dictionary<string,object> item) {
        if (ReceiveLive(item)) return;
        if (item.ContainsKey("ready")) {
            answer = "";
            Append("✓  Connected in " + clock.Elapsed.TotalSeconds.ToString("0.0") + " s");
            buddy.Start();
            if (live) StartVoice();
        } else if (item.ContainsKey("step")) {
            var point = item["point"] as System.Collections.IList;
            hasDestination = point != null;
            if (point != null) buddy.Fly(Convert.ToDouble(point[0]), Convert.ToDouble(point[1]));
            string step = lastStep = (string)item["step"];
            steps++;
            buddy.Tell("Working", step);
            Append("›  " + step);
        } else if (item.ContainsKey("receipt")) {
            var receipt = item["receipt"] as Dictionary<string,object>;
            if (receipt != null) foreach (var line in ReceiptText.Lines(receipt)) Append(line);
        } else if (item.ContainsKey("routine")) {
            routineOffer = item["routine"] as Dictionary<string,object>;
        } else if (item.ContainsKey("replayed")) {
            Replayed((Dictionary<string,object>)item["replayed"]);
        } else if (item.ContainsKey("unconfirmed")) {
            unconfirmed = true;
        } else if (item.ContainsKey("answered")) {
            answered = true;
        } else if (item.ContainsKey("say")) {
            answer = (string)item["say"];
            Append(answer);
            buddy.Tell("Working", answer);
        } else if (item.ContainsKey("state")) {
            string state = (string)item["state"];
            stopped = state == "Stopped";
            Label("Status", state);
            buddy.Tell(state, state == "Finished" || state == "Answered" ? answer : state);
        } else if (item.ContainsKey("warning")) Append((string)item["warning"]);
        else if (item.ContainsKey("ok")) {
            if (!(bool)item["ok"]) Append("×  " + item["reason"]);
            else if (mode != "dry-run" && mode != "guide" && (lastStep == "press" || lastStep == "click")) {
                string result = lastStep == "click" ? "Click completed" :
                    hasDestination ? "Control activated via accessibility" : "Key press completed";
                Append("✓  " + result);
                if (hasDestination) buddy.MarkActivation();
                buddy.Tell("Working", result);
            }
        }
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
        if (realtime != null) return;  // the host records and plays
        if (OfflineSpeech) {
            localVoice = new LocalVoice();
            localVoice.Start(true, v => { buddy.Level = v; ShowLevel("Level", v*100); },
                async phrase => await SubmitVoice(phrase), VoiceFailure);
            return;
        }
        if (Transcriber(true) != null) {
            var gate = new SpeechGate(async frame => {
                if (frame == null) await Forward(3,new byte[0]);
                else await Forward(2,frame);
            });
            mic = new Microphone();
            mic.Start(frame => { buddy.Level = gate.Feed(frame); ShowLevel("Level", buddy.Level * 100); }, VoiceFailure);
            return;
        }
        var engine = speech = new SpeechRecognitionEngine();
        SpeechInput.Configure(engine);
        engine.SetInputToDefaultAudioDevice();
        engine.AudioLevelUpdated += (s,e) => { buddy.Level = e.AudioLevel / 100.0; ShowLevel("Level", e.AudioLevel); };
        engine.SpeechHypothesized += (s,e) => {
            string phrase = e.Result.Text;
            panel.Dispatcher.BeginInvoke(new Action(() => {
                if (speech == engine) buddy.Tell("Listening",phrase);  // the prompt is for typing
            }));
        };
        engine.SpeechRecognized += (s,e) => {
            string phrase = e.Result.Text.Trim();
            panel.Dispatcher.BeginInvoke(new Action(async () => {
                if (speech != engine || phrase.Length == 0) return;
                await SubmitVoice(phrase);
            }));
        };
        engine.RecognizeCompleted += (s,e) => panel.Dispatcher.BeginInvoke(new Action(() => {
            if (speech == engine) VoiceFailure(e.Error ?? new InvalidOperationException("Voice input ended."));
        }));
        engine.RecognizeAsync(RecognizeMode.Multiple);
    }

    async System.Threading.Tasks.Task SubmitVoice(string phrase, string how = "Heard") {
        if (active == null) return;
        if (SaysStop(phrase)) {
            active.Cancel();
            return;
        }
        Append(how + " “" + phrase + "”");
        if (ChangeLook(phrase)) return;
        if (Get<TextBlock>("Status").Text == "Listening" && Target.SelectedIndex == 0 &&
            RunDirect(phrase, null)) return;
        await Forward(1,System.Text.Encoding.UTF8.GetBytes(phrase));
    }

    void Append(string line) {
        if (Log.Text.Length > 16000) Log.Text = Log.Text.Substring(8000);
        string stamp = clock.IsRunning ? clock.Elapsed.TotalSeconds.ToString("0.0").PadLeft(5) + "  " : "";
        Log.AppendText((Log.Text.Length == 0 ? "" : Environment.NewLine) + stamp + line);
        Log.ScrollToEnd();
    }

    bool Confirm(string model, string target, string stt) {
        if (model == "fake:demo" && mode != "dry-run") { Log.Text = "The demo only works in Preview. To let Glidepath act, pick a real AI in Settings (the gear)."; return false; }
        if (model == "fake:demo" && !live) return true;
        if (!model.Contains(":")) { Log.Text = "Choose an AI in Settings (the gear) first."; return false; }
        if (mode == "background" && target == null) { Log.Text = "One app needs an app: pick it in the list under the mode buttons."; return false; }
        string scope = target == null ? "your whole screen" : "the " + target + " window";
        if (mode == "drive" && !live) return true;
        string action = mode == "background" ? "Glidepath can click and type in that app." : mode == "drive" ? "Next it asks to use your mouse and keyboard." : "Glidepath will not click or type.";
        string voice = !live ? "" : realtime != null ? "The microphone stays on until Stop. Your voice goes to " + LiveName(realtime) +
                ", which answers aloud and can start on a step while you are still speaking. You can also type.\n\n" :
            "The microphone stays on until Stop. Each phrase can start a new task. " +
            (stt == null ? "Speech is transcribed locally." : "Audio goes to " + stt + ".") + "\n\n";
        string sharing = model == "fake:demo" ? "Start the practice demo?" : "Glidepath will look at " + scope + " and send pictures of it, " +
            (realtime != null ? "to " + LiveName(realtime) + ", and for longer jobs to " : "with your request, to ") + FriendlyName(model) + ". Continue?";
        return MessageBox.Show(panel, voice + sharing + "\n\n" + action +
            " Press Esc twice to stop.", "Glidepath · " + ModeNames[Array.IndexOf(Modes, mode)], MessageBoxButton.OKCancel, MessageBoxImage.Information,
            MessageBoxResult.Cancel) == MessageBoxResult.OK;
    }

    void Busy(bool running) {
        EnableControls(running);
        Get<WrapPanel>("Examples").Visibility = !running && Prompt.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        Get<Button>("Stop").Visibility = running ? Visibility.Visible : Visibility.Collapsed;
        Get<Button>("History").IsEnabled = !running && settings.History.Count > 0;
        Get<Button>("Routines").IsEnabled = !running;
        Get<Button>("Options").IsEnabled = !running;
        if (hotkey) Label("Shortcut", running ? "Ctrl + Space or Esc twice to stop" : "Ctrl + Space to show Glidepath");
        Get<System.Windows.Shapes.Ellipse>("Dot").SetResourceReference(System.Windows.Shapes.Shape.FillProperty, running ? "Accent" : "Success");
        if (running) {
            clock.Restart();
            timer.Start();
            Label("Time", "0:00");
            Label("Status", "Working");
            Recent.Visibility = Visibility.Collapsed;
            ShowPart("Saved", false);
            Get<Border>("Settings").Visibility = Visibility.Collapsed;
        } else { timer.Stop(); clock.Stop(); }
    }

    void StopActive() { if (active != null) active.Cancel(); }

    void CompactDrive(bool compact) { if (mode == "drive") Compact(compact); }

    void Compact(bool compact) {
        if (compact) savedPosition = new Point(panel.Left, panel.Top);
        panel.Topmost = compact;
        TuckControls(compact);
        Log.MaxHeight = compact ? 62 : 200;
        panel.Width = compact ? 350 : 440;
        panel.Left = compact ? SystemParameters.WorkArea.Right - panel.Width : savedPosition.X;
        panel.Top = compact ? SystemParameters.WorkArea.Top : savedPosition.Y;
    }

    bool RunDirect(string task, string target) {
        if (target != null || mode != "drive" || Model == "fake:demo") return false;
        try {
            var watch = Stopwatch.StartNew();
            bool? dark = Theme.RequestedDark(task);
            string message;
            if (dark.HasValue) {
                message = Theme.SetWindowsMode(dark.Value);
                Theme.Apply(panel.Resources, Theme.SystemDark());
            } else {
                string path = AppLaunch.Resolve(task);
                if (path == null) return false;
                AppLaunch.Open(path);
                message = "Windows accepted the launch request for " + Path.GetFileName(path) + ".";
            }
            if (live) {
                Append(message);
                buddy.Tell("Listening", message);
                return true;
            }
            Label("Status", dark.HasValue ? "Finished" : "Launched");
            Label("TaskName", task);
            Label("Time", watch.ElapsedMilliseconds + " ms");
            Log.Text = "⚡  Ran locally: no AI call" + Environment.NewLine + "    " + message + " No screen capture was needed.";
            return true;
        } catch (Exception e) {
            if (!live) Label("Status", "Failed");
            Append("Windows action failed. " + e.Message);
            return true;
        }
    }

    async System.Threading.Tasks.Task Run(bool continuous = false) {
        if (active != null) { if (live && !continuous) await SendTyped(); return; }
        if (speech != null || micTest != null || localVoice != null) { Log.Text = "Finish dictation or the microphone test first."; return; }
        live = continuous;
        stopped = false;
        unconfirmed = answered = false;
        routineOffer = null;
        routineName = null;
        ShowPart("SaveRoutine", false);
        ShowPart("ShowAgain", false);
        CloseTeach();
        steps = 0;
        reportedWait = false;
        lastStep = null;
        string task = Prompt.Text.Trim();
        string model = Model;
        string target = model != "fake:demo" && Target.SelectedIndex > 0 ? Target.SelectedItem.ToString() : null;
        if (!live && task.Length == 0) { Log.Text = "Enter a request or use the microphone first."; Prompt.Focus(); return; }
        if (!live && (ChangeLook(task) || RunDirect(task, target))) return;
        realtime = null;
        if (live) {
            OfferRealtime();
            if (model != "fake:demo" && !string.IsNullOrEmpty(settings.LiveModel)) realtime = settings.LiveModel;
            string missing = RealtimeProblem();
            if (missing != null) { Log.Text = missing; return; }
        }
        string stt = realtime == null ? Transcriber(live) : null;
        if (model == "fake:demo" && stt != null) { Log.Text = "Use Windows Speech for the offline demo."; return; }
        if (!Confirm(model, target, stt)) return;
        if (buddy != null && buddy.IsVisible) buddy.Close();
        buddy = new Companion();
        buddy.Wear(settings);
        heard = handled = "";
        Busy(true);
        Label("TaskName", live ? "Live voice · microphone on when ready" : task);
        Log.Text = "";
        var keys = KeysFor(stt);
        bool reused = Warm(model, keys, stt);
        Brain brain;
        try { brain = EnsureBrain(model, keys, stt); }
        catch (ArgumentException e) { Busy(false); Log.Text = e.Message; return; }
        Append(reused ? "Planner warm, opening a session…" : "Starting planner…");
        tray.Text = "Glidepath · working";
        using (active = new Session(Receive, brain)) {
            try {
                CompactDrive(true);
                await active.Run(new Request {
                    Model = model, Keys = keys, Live = realtime, Mode = mode, Target = target,
                    Draw = settings.DrawOnScreen, Pointer = Look.PixelsPerSecond(settings.Pointer), TextSize = settings.TextSize,
                    ProcessId = target == null ? 0 : instances[target], Text = live ? null : task, Transcriber = stt,
                    Routines = settings.RoutineRows()
                });
                Label("Status", stopped ? "Stopped" : unconfirmed ? "Not confirmed" : answered ? "Answered" : "Finished");
            } catch (OperationCanceledException) { Label("Status", "Stopped"); }
            catch (Exception e) { Label("Status", "Failed"); Append(e.Message); }
            finally {
                EndLocalVoice();
                if (mic != null) { mic.Dispose(); mic = null; }
                if (speech != null) { speech.Dispose(); speech = null; }
                string end = Get<TextBlock>("Status").Text;
                if (end == "Finished" && routineOffer != null && !live) {
                    routineRequest = task;
                    if (routineName == null) routineName = Settings.RoutineName(task);
                    OfferRoutine();
                    Append("Confirmed on screen. Save it as a routine to replay it later without the AI.");
                } else if (end != "Finished" && end != "Answered" && target != null && !live) {
                    routineRequest = task;
                    teachApp = target;
                    ShowPart("ShowAgain", true);
                }
                pause.Stop();
                if (end == "Stopped") buddy.Wipe();
                else if (buddy.Board.Count > 0) Append("The drawings fade by themselves. Esc clears them now.");
                buddy.Tell(end, end == "Finished" || end == "Answered" ? answer : end, true);
                double seconds = clock.Elapsed.TotalSeconds;
                CompactDrive(false);
                Busy(false);
                realtime = null;
                ShowLevel("Level", 0);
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
                        end == "Failed" ? Forms.ToolTipIcon.Error :
                        end == "Not confirmed" ? Forms.ToolTipIcon.Warning : Forms.ToolTipIcon.Info);
                if (mode == "drive" && !panel.IsVisible) Show();
            }
        }
        active = null;
        ShowHistory();
        if (warm != null && !warm.Alive) { warm.Dispose(); warm = null; }
    }

    void Show() { panel.Show(); panel.Activate(); Prompt.Focus(); }

    static System.Drawing.Icon TrayIcon() {
        using (var bitmap = new System.Drawing.Bitmap(32, 32))
        using (var g = System.Drawing.Graphics.FromImage(bitmap))
        using (var accent = new System.Drawing.SolidBrush(System.Drawing.Color.FromArgb(10, 10, 10))) {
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
            hotkey = true;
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

    // The one shortcut that works from every app. While Glidepath acts it
    // stops, like Esc twice; the tray icon shows the panel without stopping.
    void ToggleOrStop() {
        if (active != null) { StopActive(); Show(); }
        else if (panel.IsVisible && panel.IsActive) panel.Hide();
        else Show();
    }

    IntPtr Hotkey(IntPtr h, int msg, IntPtr w, IntPtr l, ref bool handled) {
        if (msg == 0x312 && w.ToInt32() == 1) {
            ToggleOrStop();
            handled = true;
        }
        return IntPtr.Zero;
    }

}
