using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Threading;
using System.Speech.Synthesis;
using System.Threading.Tasks;
using System.Text;
using Forms = System.Windows.Forms;

static class HardwareTest {
    const string Phrase = "Press the button";
    static async Task<string> Listen() {
        using (var recognizer = new LocalVoice())
        using (var speaker = new SpeechSynthesizer())
        using (var notice = new Forms.Form {
            Text = "Glidepath · Microphone test", Width = 430, Height = 145, TopMost = true,
            StartPosition = Forms.FormStartPosition.Manual, Left = 24, Top = 24, ControlBox = false
        }) {
            var captured = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            var label = new Forms.Label { Dock=Forms.DockStyle.Fill, TextAlign=System.Drawing.ContentAlignment.MiddleCenter,
                Text="Get ready to say “Press the button”" };
            var meter = new Forms.ProgressBar { Dock=Forms.DockStyle.Bottom };
            notice.Controls.Add(label);
            notice.Controls.Add(meter);
            notice.Show();
            notice.Refresh();
            speaker.SetOutputToDefaultAudioDevice();
            speaker.Speak("Microphone test. Speak after the beep.");
            Console.Beep(800,180);
            label.Text = "Listening now. Say “Press the button”";
            recognizer.Start(false, level => meter.Value = (int)(level*100), text => captured.TrySetResult(text),
                error => captured.TrySetException(error));
            string heard = (await captured.Task).Trim().TrimEnd('.','!','?');
            Console.WriteLine("Peak mic level " + recognizer.Peak);
            return heard.Equals(Phrase,StringComparison.OrdinalIgnoreCase) ? heard : null;
        }
    }

    static async Task<int> Check(string fixture, string test) {
        bool mic = test == "mic";
        bool drive = test == "drive";
        var start = new ProcessStartInfo(fixture) {
            UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardInput = true, CreateNoWindow = true
        };
        start.EnvironmentVariables["GLIDEPATH_TEST_MODE"] = test;
        using (var app = Process.Start(start)) {
            bool verified = false;
            try {
                string line = await app.StandardOutput.ReadLineAsync();
                if (line != "ready pid=" + app.Id) throw new IOException("Fixture not ready");
                var pressed = app.StandardOutput.ReadLineAsync();
                string request = mic ? await Listen() : Phrase;
                if (request == null) { Console.WriteLine("Phrase not recognized"); return 2; }
                Console.WriteLine(mic ? "Mic recognized the phrase" : "Text control");
                var connected = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                var timer = Stopwatch.StartNew();
                var executed = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                string step = null;
                using (var session = new Session(item => {
                    if (item.ContainsKey("ready")) connected.TrySetResult(true);
                    if (item.ContainsKey("step")) step = item["step"] as string;
                    if (step == (drive ? "click" : "press") && item.ContainsKey("ok") && (bool)item["ok"])
                        executed.TrySetResult(true);
                    foreach(var key in new[]{"step","state","ok","reason","warning","say"})
                        if (item.ContainsKey(key)) Console.WriteLine(key + " " + item[key]);
                })) {
                    var task = session.Run(new Request { Model = "ollama:qwen3-vl:2b", Key = "",
                        Text = null, Transcriber = null, Mode = drive ? "drive" : "background",
                        Target = Path.GetFileNameWithoutExtension(fixture), ProcessId = app.Id });
                    if (await Task.WhenAny(connected.Task,task,Task.Delay(90000)) != connected.Task) {
                        if (task.IsCompleted) await task;
                        throw new TimeoutException("Desktop connection failed");
                    }
                    Console.WriteLine("Connected in " + timer.ElapsedMilliseconds + " ms");
                    app.StandardInput.WriteLine(drive ? "Take over · sending mouse click" : "One app · activating button");
                    await Task.Delay(900);
                    if (pressed.IsCompleted) throw new IOException("Fixture was activated before the command");
                    timer.Restart();
                    await session.Send(1,Encoding.UTF8.GetBytes(request));
                    var first = await Task.WhenAny(pressed,task,Task.Delay(45000));
                    if (first == task) await task;
                    if (first == pressed) {
                        string observed = await pressed;
                        Console.WriteLine("Window received " + observed);
                        if (observed != (drive ? "mouse" : "invoke")) throw new IOException("Unexpected input event");
                        if (await Task.WhenAny(executed.Task,Task.Delay(3000)) != executed.Task)
                            throw new IOException("Press did not have a matching agent command");
                        verified = true;
                        Console.WriteLine("Verified button press in " + timer.ElapsedMilliseconds + " ms");
                        return 0;
                    }
                    throw new IOException("Button press was not verified");
                }
            } finally { if (!verified && !app.HasExited) app.Kill(); }
        }
    }

    [STAThread]
    static int Main(string[] args) {
        int result = 1;
        var dispatcher = Dispatcher.CurrentDispatcher;
        dispatcher.BeginInvoke(new Action(async () => {
            try { result = await Check(args[0],args[1]); }
            catch (Exception error) { Console.Error.WriteLine(error.Message); }
            finally { dispatcher.InvokeShutdown(); }
        }));
        Dispatcher.Run();
        return result;
    }
}
