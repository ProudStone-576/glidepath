using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Collections.Generic;

sealed class Request {
    public string Model, Key, Mode, Target, Text, Transcriber;
    public int ProcessId;
    public List<object> Routines;
}

// One request: a desktop host process connected to a running brain. Stop ends
// the host and leaves the brain warm for the next request.
sealed class Session : IDisposable {
    readonly CancellationTokenSource stop = new CancellationTokenSource();
    readonly Action<Dictionary<string,object>> report;
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    readonly SemaphoreSlim writing = new SemaphoreSlim(1,1);
    readonly bool ownsBrain;
    Brain brain;
    Stream pipe;
    Process client;

    public Session(Action<Dictionary<string,object>> report, Brain brain = null) {
        this.report = report;
        this.brain = brain;
        ownsBrain = brain == null;
    }

    async Task Write(byte[] data) {
        await writing.WaitAsync(stop.Token);
        try {
            var bytes = new byte[data.Length+4];
            BitConverter.GetBytes(data.Length).CopyTo(bytes,0);
            data.CopyTo(bytes,4);
            await pipe.WriteAsync(bytes,0,bytes.Length,stop.Token);
            await pipe.FlushAsync(stop.Token);
        } finally { writing.Release(); }
    }

    public async Task Send(byte type, byte[] bytes) {
        var packet = new byte[1 + bytes.Length];
        packet[0] = type;
        bytes.CopyTo(packet,1);
        await Write(packet);
    }

    async Task Read(StreamReader reader, string text) {
        string line;
        while ((line = await reader.ReadLineAsync()) != null) {
            if (stop.IsCancellationRequested) continue;
            var item = json.Deserialize<Dictionary<string,object>>(line);
            report(item);
            if (item.ContainsKey("ready") && text != null) await Send(1,Encoding.UTF8.GetBytes(text));
        }
    }

    public async Task Run(Request request) {
        string model = request.Model, mode = request.Mode, target = request.Target;
        bool demo = model == "fake:demo";
        if (demo && mode != "dry-run") throw new ArgumentException("Choose Dry-run for Demo.");
        if (mode == "background" && target == null) throw new ArgumentException("Select a target app for Background.");
        if (brain == null) brain = Brain.Start(model, request.Key, request.Transcriber);
        await brain.Ready(stop.Token);
        stop.Token.ThrowIfCancellationRequested();
        var host = Brain.Command(@"bin\desktop.exe", "");
        host.RedirectStandardInput = true;
        var process = client = Process.Start(host);
        pipe = process.StandardInput.BaseStream;
        var diagnostics = process.StandardError.ReadToEndAsync();
        var hello = new { mode, model, target, pid = request.ProcessId, demo, live = request.Text == null,
            url = brain.Url, owner = mode == "drive" ? brain.Owner : null,
            routines = request.Routines ?? new List<object>() };
        await Write(Encoding.UTF8.GetBytes(json.Serialize(hello)));
        await Read(process.StandardOutput, request.Text);
        stop.Token.ThrowIfCancellationRequested();
        int exit;
        try { exit = await Task.Run(() => { process.WaitForExit(); return process.ExitCode; }); }
        catch (InvalidOperationException) {
            if (stop.IsCancellationRequested) throw new OperationCanceledException(stop.Token);
            throw;
        }
        stop.Token.ThrowIfCancellationRequested();
        if (!brain.Alive) throw new IOException("Planner exited. " + brain.Tail());
        if (exit != 0) throw new IOException("Desktop host exited (" + exit + "). " + await diagnostics);
    }

    public void Cancel() {
        stop.Cancel();
        // Closing the pipe asks the host to stop and release any held keys;
        // killing it covers a host that is stuck in a modal prompt.
        if (pipe != null) {
            try { pipe.Dispose(); }
            catch (IOException error) { Trace.TraceWarning("Desktop pipe closed during Stop: " + error.Message); }
            pipe = null;
        }
        var host = client;
        client = null;
        if (host != null) Task.Run(() => {
            using (host) {
                if (host.WaitForExit(3000)) return;
                try { host.Kill(); }
                catch (InvalidOperationException) { if (!host.HasExited) throw; }
            }
        });
        if (ownsBrain && brain != null) { brain.Dispose(); brain = null; }
    }

    public void Dispose() {
        Cancel();
        stop.Dispose();
    }
}
