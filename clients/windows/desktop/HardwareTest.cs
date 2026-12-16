using System;
using System.Diagnostics;
using System.IO;
using System.Speech.Recognition;
using System.Speech.Synthesis;
using System.Threading.Tasks;
using System.Text;

static class HardwareTest {
    const string Phrase = "Press the button";
    static async Task<string> Listen() {
        using (var recognizer = new SpeechRecognitionEngine())
        using (var speaker = new SpeechSynthesizer()) {
            var captured = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            int peak = 0;
            SpeechInput.Configure(recognizer);
            recognizer.SetInputToDefaultAudioDevice();
            recognizer.AudioLevelUpdated += (s,e) => peak = Math.Max(peak,e.AudioLevel);
            recognizer.SpeechRecognized += (s,e) => {
                string heard = e.Result.Text.Trim().TrimEnd('.','!','?');
                if (heard.Equals(Phrase,StringComparison.OrdinalIgnoreCase)) captured.TrySetResult(heard);
            };
            recognizer.RecognizeCompleted += (s,e) => {
                if (e.Error != null) captured.TrySetException(e.Error);
            };
            recognizer.RecognizeAsync(RecognizeMode.Multiple);
            try {
                Console.WriteLine("Listening for test phrase");
                await Task.Delay(1200);
                speaker.SetOutputToDefaultAudioDevice();
                speaker.SpeakAsync(Phrase);
                var first = await Task.WhenAny(captured.Task,Task.Delay(10000));
                Console.WriteLine("Peak mic level " + peak);
                return first == captured.Task ? await captured.Task : null;
            } finally { recognizer.RecognizeAsyncCancel(); }
        }
    }

    static async Task<int> Check(string fixture, bool mic) {
        string request = mic ? await Listen() : Phrase;
        if (request == null) { Console.WriteLine("Phrase not recognized"); return 2; }
        Console.WriteLine(mic ? "Mic recognized the phrase" : "Text control");
        var start = new ProcessStartInfo(fixture) {
            UseShellExecute = false, RedirectStandardOutput = true, CreateNoWindow = true
        };
        using (var app = Process.Start(start)) {
            try {
                string line = await app.StandardOutput.ReadLineAsync();
                if (line != "ready pid=" + app.Id) throw new IOException("Fixture not ready");
                var pressed = app.StandardOutput.ReadLineAsync();
                var connected = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                using (var session = new Session(item => {
                    if (item.ContainsKey("ready")) connected.TrySetResult(true);
                    foreach(var key in new[]{"step","state","ok","reason","warning","say"})
                        if (item.ContainsKey(key)) Console.WriteLine(key + " " + item[key]);
                })) {
                    var task = session.Run(new Request { Model = "ollama:qwen3-vl:2b", Key = "",
                        Text = null, Transcriber = null, Mode = "background", Target = "glidepath-fixture", ProcessId = app.Id });
                    var timeout = Task.Delay(116000);
                    if (await Task.WhenAny(connected.Task,task,timeout) != connected.Task) {
                        if (task.IsCompleted) await task;
                        throw new TimeoutException("Desktop connection failed");
                    }
                    await session.Send(1,Encoding.UTF8.GetBytes(request));
                    var first = await Task.WhenAny(pressed,task,timeout);
                    if (first == task) await task;
                    if (first == pressed && await pressed == "pressed name=") {
                        Console.WriteLine("Fixture verified the button press");
                        return 0;
                    }
                    throw new IOException("Button press was not verified");
                }
            } finally { if (!app.HasExited) app.Kill(); }
        }
    }

    static int Main(string[] args) {
        try { return Check(args[0],args[1] == "mic").GetAwaiter().GetResult(); }
        catch (Exception error) { Console.Error.WriteLine(error.Message); return 1; }
    }
}

