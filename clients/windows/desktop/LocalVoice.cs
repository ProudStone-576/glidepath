using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Threading;

sealed class LocalVoice : IDisposable {
    static readonly string Folder = Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"speech");
    static readonly string Exe = Path.Combine(Folder,"whisper-cli.exe");
    public static bool Available {
        get { return File.Exists(Exe) && File.Exists(Path.Combine(Folder,"base.en.bin")); }
    }

    readonly Microphone mic = new Microphone();
    readonly MemoryStream samples = new MemoryStream();
    readonly Queue<byte[]> pending = new Queue<byte[]>();
    readonly DispatcherTimer timeout = new DispatcherTimer { Interval = TimeSpan.FromSeconds(16) };
    bool disposed, decoding;
    public int Peak { get; private set; }

    public void Start(bool live, Action<double> level, Action<string> heard, Action<Exception> failed) {
        var gate = new SpeechGate(async chunk => {
            if (chunk != null) { samples.Write(chunk,0,chunk.Length); return; }
            timeout.Stop();
            if (pending.Count >= 2) {
                failed(new InvalidOperationException("Whisper is falling behind. Please pause between commands."));
                return;
            }
            pending.Enqueue(samples.ToArray());
            samples.SetLength(0);
            if (!decoding) await DecodePending(live, heard, failed);
        });
        mic.Start(data => {
            if (!live && decoding) return;
            double value = gate.Feed(data);
            Peak = Math.Max(Peak, (int)Math.Round(value * 100));
            level(value);
        },failed);
        if (!live) {
            timeout.Tick += delegate { timeout.Stop(); heard(""); };
            timeout.Start();
        }
    }

    // WinMM and the continuations run on the UI dispatcher. Capture the next
    // sentence while decoding the previous one, but always deliver in order.
    async Task DecodePending(bool live, Action<string> heard, Action<Exception> failed) {
        decoding = true;
        try {
            while (!disposed && pending.Count > 0) {
                string text = await Decode(pending.Dequeue());
                if (!disposed && (text.Length != 0 || !live)) heard(text);
            }
        } catch (Exception error) { if (!disposed) failed(error); }
        finally { decoding = false; }
    }

    // WinMM records 24 kHz mono. Each three input samples span two 16 kHz samples.
    static void Wave(Stream stream, byte[] pcm) {
        const int lead = 6400;
        int payload = pcm.Length / 6 * 4;
        int size = Math.Max(64000, lead + payload + 12800);
        using (var writer = new BinaryWriter(stream,Encoding.ASCII,true)) {
            writer.Write(Encoding.ASCII.GetBytes("RIFF"));
            writer.Write(size+36);
            writer.Write(Encoding.ASCII.GetBytes("WAVEfmt "));
            writer.Write(16);
            writer.Write((short)1);
            writer.Write((short)1);
            writer.Write(16000);
            writer.Write(32000);
            writer.Write((short)2);
            writer.Write((short)16);
            writer.Write(Encoding.ASCII.GetBytes("data"));
            writer.Write(size);
            writer.Write(new byte[lead]);
            for (int i=0; i+5<pcm.Length; i+=6) {
                int middle=BitConverter.ToInt16(pcm,i+2);
                writer.Write((short)((2*BitConverter.ToInt16(pcm,i)+middle)/3));
                writer.Write((short)((2*BitConverter.ToInt16(pcm,i+4)+middle)/3));
            }
            writer.Write(new byte[size - lead - payload]);
        }
    }

    public static async Task<string> Decode(byte[] pcm) {
        var start = new ProcessStartInfo(Exe,"-m base.en.bin -l en -np -nt -t 3 -bs 1 -bo 1 -otxt -of - -f -") {
            WorkingDirectory=Folder, RedirectStandardInput=true, RedirectStandardOutput=true,
            RedirectStandardError=true, UseShellExecute=false, CreateNoWindow=true,
            StandardOutputEncoding=Encoding.UTF8
        };
        using (var process=Process.Start(start)) {
            var output=process.StandardOutput.ReadToEndAsync();
            var errors=process.StandardError.ReadToEndAsync();
            bool exited = await Task.Run(() => {
                using (var input=process.StandardInput.BaseStream) Wave(input,pcm);
                return process.WaitForExit(30000);
            });
            if (!exited) {
                process.Kill();
                throw new TimeoutException("Local speech took more than 30 seconds.");
            }
            string diagnostic = await errors;
            if (process.ExitCode!=0) throw new IOException("Local speech failed. " + diagnostic);
            string text=(await output).Trim();
            if (text.StartsWith("[") || text.StartsWith("(") || text.StartsWith("♪")) return "";
            return text;
        }
    }

    public void Dispose() {
        if (disposed) return;
        disposed = true;
        timeout.Stop();
        mic.Dispose();
        pending.Clear();
        samples.Dispose();
    }
}
