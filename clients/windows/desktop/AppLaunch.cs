using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;

static class AppLaunch {
    static readonly Regex Intent = new Regex(
        @"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?<app>[a-z ]{1,45})[.!?]?$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    static string Browser(string relative) {
        foreach (var folder in new[] { Environment.SpecialFolder.ProgramFiles,
            Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.LocalApplicationData }) {
            var root = Environment.GetFolderPath(folder);
            if (string.IsNullOrEmpty(root)) continue;
            var candidate = Path.Combine(root,relative);
            if (File.Exists(candidate)) return candidate;
        }
        throw new FileNotFoundException("This browser isn't installed in a standard Windows location.");
    }

    public static string Resolve(string request) {
        var match = Intent.Match(request.Trim());
        if (!match.Success) return null;
        switch (match.Groups["app"].Value.Trim().ToLowerInvariant()) {
            case "chrome": case "google chrome": case "chrome browser":
                return Browser(@"Google\Chrome\Application\chrome.exe");
            case "edge": case "microsoft edge":
                return Browser(@"Microsoft\Edge\Application\msedge.exe");
            case "firefox": case "mozilla firefox":
                return Browser(@"Mozilla Firefox\firefox.exe");
            case "calculator": return Path.Combine(Environment.SystemDirectory, "calc.exe");
            case "notepad": return Path.Combine(Environment.SystemDirectory, "notepad.exe");
            case "paint": return Path.Combine(Environment.SystemDirectory, "mspaint.exe");
            case "file explorer": case "explorer":
                return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe");
            default: return null;
        }
    }

    public static void Open(string path) {
        using (var process = Process.Start(new ProcessStartInfo(path) {
            WorkingDirectory = Path.GetDirectoryName(path), UseShellExecute = false
        })) {
            if (process == null) throw new InvalidOperationException("Windows did not start the application.");
        }
    }
}
