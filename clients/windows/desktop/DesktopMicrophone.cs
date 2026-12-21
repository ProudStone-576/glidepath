using System;
using System.Speech.Recognition;
using System.Windows;
using System.Windows.Controls;

sealed partial class Desktop {
    bool OfflineSpeech { get { return LocalVoice.Available && SpeechSource.SelectedIndex == 0; } }

    void EndLocalVoice() {
        if (localVoice == null) return;
        localVoice.Dispose();
        localVoice = null;
        Get<Button>("MicTest").Content = "Test microphone";
        ShowLevel("Level", 0);
        ShowLevel("MicTestLevel", 0);
    }

    void RecordOnce(bool test) {
        Action<string> report = text => {
            if (test) Label("MicTestResult",text);
            else Log.Text = text;
        };
        if (localVoice != null) {
            EndLocalVoice();
            Label("Status","Ready");
            report("Recording cancelled.");
            return;
        }
        Action<Exception> fail = error => {
            EndLocalVoice();
            Label("Status","Mic error");
            report(error.Message);
        };
        try {
            localVoice = new LocalVoice();
            Label("Status","Listening");
            report("Listening locally. Speak, then pause to finish.");
            if (test) Get<Button>("MicTest").Content = "Stop test";
            localVoice.Start(false, v => ShowLevel(test ? "MicTestLevel" : "Level", v*100), text => {
                int peak = localVoice.Peak;
                EndLocalVoice();
                Label("Status","Ready");
                if (text.Length == 0) {
                    report(peak < 8 ? Diagnose(peak,peak) : "Local Whisper heard sound but no clear words. Try again.");
                    return;
                }
                if (test) report("Heard “" + text + "” · level " + peak + "/100");
                else {
                    Prompt.Text = text;
                    Prompt.CaretIndex = text.Length;
                    Prompt.Focus();
                    report("Review the transcript and press Enter.");
                }
            },fail);
        } catch (Exception error) { fail(error); }
    }

    void Dictate() {
        if (micTest != null) { Log.Text = "Finish the microphone test first."; return; }
        if (localVoice != null || OfflineSpeech) { RecordOnce(false); return; }
        if (speech != null) { speech.RecognizeAsyncCancel(); return; }
        string device = MicState.Problem();
        if (device != null) { Log.Text = device; return; }
        try {
            speech = new SpeechRecognitionEngine();
            speech.InitialSilenceTimeout = TimeSpan.FromSeconds(15);
            int peak = 0;
            speech.AudioLevelUpdated += (s,e) => { peak = Math.Max(peak, e.AudioLevel); ShowLevel("Level", e.AudioLevel); };
            speech.SpeechHypothesized += (s,e) => {
                string heard = e.Result.Text;
                panel.Dispatcher.BeginInvoke(new Action(() => { if (speech != null) Prompt.Text = heard; }));
            };
            SpeechInput.Configure(speech);
            speech.SetInputToDefaultAudioDevice();
            speech.RecognizeCompleted += (sender,e) => panel.Dispatcher.BeginInvoke(new Action(() => {
                if (e.Error != null) Log.Text = e.Error.Message;
                else if (!e.Cancelled && e.Result != null) Prompt.Text = e.Result.Text;
                else if (!e.Cancelled) Log.Text = Diagnose(peak, peak);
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
        ShowLevel("Level", 0);
        Label("Status", "Ready");
        Prompt.Focus();
    }

    // Level is Windows' 0-100 audio level; the bar fills its track.
    void ShowLevel(string bar, double level) {
        panel.Dispatcher.BeginInvoke(new Action(() => {
            var fill = Get<Border>(bar);
            var track = (FrameworkElement)fill.Parent;
            fill.Width = Math.Max(0, Math.Min(1, level / 100.0)) * track.ActualWidth;
        }));
    }

    // recorder: the level the Windows default microphone delivers (0-100);
    // speech: the level Windows Speech saw (0-100), or -1 when it did not run.
    static string Diagnose(int recorder, int speech) {
        string device = MicState.Problem();
        if (device != null) return device;
        if (recorder < 2)
            return "No sound reaches Glidepath from the microphone. Check the mute key, Sound settings > Input (pick the right microphone and speak to see its bar move), and Privacy > Microphone for desktop apps.";
        if (speech == 0)
            return "The microphone works (level " + recorder + " of 100), but Windows Speech is listening to another input. Choose OpenAI or Whisper in Continuous voice, or set the microphone in Control Panel > Speech Recognition > Advanced speech options.";
        if (recorder < 8)
            return "The microphone is very quiet (level " + recorder + " of 100). Speak closer, or raise the input volume in Sound settings.";
        return "The microphone works (level " + recorder + " of 100), but Windows Speech could not make out the words. The built-in Windows recognizer is weak with laptop mics: choose OpenAI in Continuous voice for much better transcription, or type.";
    }

    static int RecorderLevel(byte[] frame) {
        double energy = 0;
        for (int i = 0; i + 1 < frame.Length; i += 2) {
            double sample = BitConverter.ToInt16(frame, i);
            energy += sample * sample;
        }
        double rms = Math.Sqrt(energy * 2 / Math.Max(2, frame.Length));
        return (int)Math.Min(100, rms / 50);
    }

    // Listens once with Windows Speech and reports the level and the words heard.
    void TestMicrophone() {
        if (active == null && speech == null && (localVoice != null || OfflineSpeech)) { RecordOnce(true); return; }
        var button = Get<Button>("MicTest");
        if (micTest != null) { micTest.RecognizeAsyncCancel(); return; }
        if (speech != null || active != null) { Label("MicTestResult", "Stop the microphone or the running request first."); return; }
        string device = MicState.Problem();
        if (device != null) { Label("MicTestResult", device); return; }
        int peak = 0, recorded = 0;
        var recorder = new Microphone();
        try { recorder.Start(frame => { int level = RecorderLevel(frame); recorded = Math.Max(recorded, level); ShowLevel("MicTestLevel", level); },
            error => Label("MicTestResult",error.Message)); }
        catch (InvalidOperationException e) { recorder.Dispose(); Label("MicTestResult", "The microphone could not open: " + e.Message); return; }
        try {
            var engine = micTest = new SpeechRecognitionEngine();
            engine.InitialSilenceTimeout = TimeSpan.FromSeconds(8);
            engine.BabbleTimeout = TimeSpan.FromSeconds(10);
            SpeechInput.Configure(engine);
            engine.SetInputToDefaultAudioDevice();
            engine.AudioLevelUpdated += (s,e) => peak = Math.Max(peak, e.AudioLevel);
            engine.SpeechHypothesized += (s,e) => {
                string heard = e.Result.Text;
                panel.Dispatcher.BeginInvoke(new Action(() => Label("MicTestResult", "Hearing: " + heard)));
            };
            engine.RecognizeCompleted += (s,e) => panel.Dispatcher.BeginInvoke(new Action(() => {
                string result;
                if (e.Error != null) result = "The microphone could not start: " + e.Error.Message;
                else if (e.Cancelled) result = "Test stopped. Microphone level " + recorded + " of 100.";
                else if (e.Result != null && e.Result.Text.Length > 0)
                    result = "Heard: \u201c" + e.Result.Text + "\u201d (confidence " + (int)(e.Result.Confidence * 100) + "%, level " + recorded + " of 100)." +
                        (e.Result.Confidence < 0.6 ? " Low confidence: OpenAI transcription will understand you better." : " Your microphone works.");
                else result = Diagnose(recorded, peak);
                recorder.Dispose();
                Label("MicTestResult", result);
                ShowLevel("MicTestLevel", 0);
                button.Content = "Test microphone";
                engine.Dispose();
                micTest = null;
            }));
            button.Content = "Stop test";
            Label("MicTestResult", "Listening for 8 seconds. Say a short sentence, like \u201copen the calculator\u201d.");
            engine.RecognizeAsync(RecognizeMode.Single);
        } catch (InvalidOperationException e) {
            recorder.Dispose();
            Label("MicTestResult", "No usable microphone: " + e.Message);
            if (micTest != null) { micTest.Dispose(); micTest = null; }
            button.Content = "Test microphone";
        }
    }

}
