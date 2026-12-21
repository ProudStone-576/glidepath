using System;
using System.IO;
using System.Speech.AudioFormat;
using System.Speech.Synthesis;
using System.Speech.Recognition;
using System.Threading.Tasks;
using System.Collections.Generic;

static class VoiceTest {
    public static async Task<string> Recognize() {
        if (LocalVoice.Available) {
            var result = await LocalVoice.Decode(Utterance());
            if (!result.TrimEnd('.','!','?').Equals("Search the document",StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Unexpected local transcript: " + result);
            return result;
        }
        using (var stream = new MemoryStream())
        using (var synth = new SpeechSynthesizer())
        using (var engine = new SpeechRecognitionEngine()) {
            synth.SetOutputToWaveStream(stream);
            synth.Speak("Search the document");
            synth.SetOutputToNull();
            stream.Position = 0;
            SpeechInput.Configure(engine);
            engine.SetInputToWaveStream(stream);
            var phrase = engine.Recognize();
            if (phrase == null || phrase.Text.Length == 0) throw new InvalidDataException("No transcript.");
            return phrase.Text;
        }
    }

    static byte[] Utterance() {
        using (var buffer = new MemoryStream())
        using (var synth = new SpeechSynthesizer()) {
            var format = new SpeechAudioFormatInfo(24000, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
            synth.SetOutputToAudioStream(buffer,format);
            synth.Speak("Search the document");
            return buffer.ToArray();
        }
    }

    static List<byte[]> Frames() {
        var stream = new List<byte[]>();
        var gate = new SpeechGate(stream.Add);
        for (int i = 0; i < 20; i++) gate.Feed(new byte[2400]);
        if (stream.Count != 0) throw new InvalidDataException("Silence was sent");
        byte[] voice = Utterance();
        for (int pos = 0; pos < voice.Length; pos += 2400) {
            var frame = new byte[2400];
            Buffer.BlockCopy(voice,pos,frame,0,Math.Min(2400,voice.Length-pos));
            gate.Feed(frame);
        }
        for (int i = 0; i < 20; i++) gate.Feed(new byte[2400]);
        if (stream.Count < 16 || stream[stream.Count-1] != null) throw new InvalidDataException("Missing speech boundary");
        return stream;
    }

    public static async Task Run() {
        var frames = Frames();
        var ready = new TaskCompletionSource<bool>();
        var done = new TaskCompletionSource<bool>();
        int replies = 0;
        using (var session = new Session(item => {
            if (item.ContainsKey("ready")) ready.TrySetResult(true);
            if (item.ContainsKey("say")) replies++;
            if (item.ContainsKey("state") && (string)item["state"] == "Listening" && replies > 0)
                done.TrySetResult(true);
            if (item.ContainsKey("warning")) done.TrySetException(new Exception((string)item["warning"]));
        })) {
            var host = session.Run(new Request { Model = "fake:demo", Key = "", Mode = "dry-run", Transcriber = "fake:search" });
            var timeout = Task.Delay(60000);
            if (await Task.WhenAny(ready.Task,host,timeout) != ready.Task) {
                if (host.IsCompleted) await host;
                throw new TimeoutException("No voice session");
            }
            for (int turn = 1; turn <= 2; turn++) {
                done = new TaskCompletionSource<bool>();
                foreach (var frame in frames) {
                    if (frame == null) await session.Send(3,new byte[0]);
                    else await session.Send(2,frame);
                    await Task.Delay(50);
                }
                if (await Task.WhenAny(done.Task,host,timeout) != done.Task) {
                    if (host.IsCompleted) await host;
                    throw new TimeoutException("No reply on turn " + turn);
                }
                await done.Task;
                if (replies != turn) throw new InvalidDataException("Unexpected reply count " + replies);
            }
            session.Cancel();
            try { await host; }
            catch (OperationCanceledException) {
                File.WriteAllText("voice-test.txt","Passed two spoken turns, " + frames.Count + " packets per turn, then Stop.");
                return;
            }
            throw new InvalidOperationException("Stop did not cancel the host");
        }
    }
}
