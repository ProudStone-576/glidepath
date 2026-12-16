using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

// One planner process kept alive between requests. Python start-up and the
// engine import dominate a cold request, so the panel starts the brain as soon
// as a model is chosen and reuses it while the model, key and transcriber stay
// the same. Each request still opens its own session on the brain.
sealed class Brain : IDisposable {
    const int TailLines = 60;
    readonly Process process;
    readonly Queue<string> tail = new Queue<string>();
    readonly string model, key, transcriber;
    readonly Task listening;
    bool disposed;
    public readonly int Port;
    internal readonly string Owner;

    Brain(string model, string key, string transcriber) {
        this.model = model;
        this.key = key ?? "";
        this.transcriber = transcriber;
        Port = AvailablePort();
        var bytes = new byte[32];
        using (var rng = System.Security.Cryptography.RandomNumberGenerator.Create()) rng.GetBytes(bytes);
        Owner = Convert.ToBase64String(bytes);
        var start = Command(@"brain\python\python.exe",
            "-I -B -m glidepath.cli serve --decider local --port " + Port + " --provider " + Quote(model));
        if (transcriber != null) start.Arguments += " --stt " + Quote(transcriber);
        if (model != "fake:demo" && this.key.Length > 0) start.EnvironmentVariables[KeyName(model.Split(':')[0])] = this.key;
        // The brain exits when this stdin closes, so it never outlives the panel.
        start.RedirectStandardInput = true;
        start.EnvironmentVariables["GLIDEPATH_EXIT_WITH_APP"] = "1";
        start.EnvironmentVariables["GLIDEPATH_OWNER_TOKEN"] = Owner;
        process = new Process { StartInfo = start, EnableRaisingEvents = true };
        process.OutputDataReceived += (s, e) => Remember(e.Data);
        process.ErrorDataReceived += (s, e) => Remember(e.Data);
        process.Start();
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
        listening = WaitForPort();
    }

    public static Brain Start(string model, string key, string transcriber) {
        return new Brain(model, key, transcriber);
    }

    public bool Alive { get { return !disposed && !process.HasExited; } }

    public bool Serves(string model, string key, string transcriber) {
        return Alive && this.model == model && this.key == (key ?? "") && this.transcriber == transcriber;
    }

    public string Url { get { return "ws://127.0.0.1:" + Port + "/v1/session"; } }

    public async Task Ready(CancellationToken token) {
        var cancelled = Task.Delay(Timeout.Infinite, token);
        if (await Task.WhenAny(listening, cancelled) == cancelled) token.ThrowIfCancellationRequested();
        await listening;
    }

    public string Tail() {
        lock (tail) return string.Join(Environment.NewLine, tail);
    }

    void Remember(string line) {
        if (line == null) return;
        lock (tail) {
            tail.Enqueue(line);
            while (tail.Count > TailLines) tail.Dequeue();
        }
    }

    async Task WaitForPort() {
        var timer = Stopwatch.StartNew();
        while (timer.Elapsed.TotalSeconds < 60) {
            if (process.HasExited) throw new IOException("Planner exited. " + Tail());
            using (var socket = new TcpClient()) {
                try {
                    await socket.ConnectAsync(IPAddress.Loopback, Port);
                    if (!process.HasExited) return;
                } catch (SocketException e) {
                    if (e.SocketErrorCode != SocketError.ConnectionRefused) throw;
                }
            }
            await Task.Delay(60);
        }
        throw new TimeoutException("Planner did not start within a minute.");
    }

    internal static ProcessStartInfo Command(string path, string args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        return new ProcessStartInfo(Path.Combine(root, path), args) {
            WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
    }

    internal static string Quote(string value) {
        return "\"" + Regex.Replace(value, @"(\\*)(""|$)", m =>
            m.Groups[1].Value + m.Groups[1].Value + (m.Groups[2].Length == 0 ? "" : "\\\"")) + "\"";
    }

    internal static string KeyName(string vendor) {
        switch (vendor) {
            case "openai": case "anthropic": case "gemini": case "openrouter": case "deepseek":
                return vendor.ToUpperInvariant() + "_API_KEY";
            case "vercel": return "AI_GATEWAY_API_KEY";
            case "openai-compatible": return "OPENAI_COMPATIBLE_API_KEY";
            default: throw new ArgumentException("Clear the API key for this provider or configure its environment variable.");
        }
    }

    static int AvailablePort() {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        try { return ((IPEndPoint)listener.LocalEndpoint).Port; }
        finally { listener.Stop(); }
    }

    public void Dispose() {
        if (disposed) return;
        disposed = true;
        try { if (!process.HasExited) process.Kill(); }
        catch (InvalidOperationException) { if (!process.HasExited) throw; }
        catch (System.ComponentModel.Win32Exception) { if (!process.HasExited) throw; }
        process.Dispose();
    }
}
