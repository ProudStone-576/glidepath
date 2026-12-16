using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

sealed class HistoryEntry {
    public string Text { get; set; }
    public string Model { get; set; }
    public string Mode { get; set; }
    public string Outcome { get; set; }
    public double Seconds { get; set; }
    public DateTime At { get; set; }

    public override string ToString() { return Text; }
}

// Panel settings in %APPDATA%\Glidepath\settings.json. API keys are encrypted
// with Windows DPAPI for the current user, so the file alone does not reveal
// them and another account on the machine cannot decrypt them.
sealed class Settings {
    public const int HistoryLimit = 50;
    static readonly byte[] Entropy = Encoding.UTF8.GetBytes("Glidepath API key v1");

    public string Model { get; set; }
    public string Mode { get; set; }
    public int SpeechSource { get; set; }
    public bool KeepHistory { get; set; }
    public bool Welcomed { get; set; }
    public Dictionary<string,string> Keys { get; set; }
    public List<HistoryEntry> History { get; set; }

    public Settings() {
        Model = "fake:demo";
        Mode = "dry-run";
        KeepHistory = true;
        Keys = new Dictionary<string,string>();
        History = new List<HistoryEntry>();
    }

    public static string DefaultPath {
        get {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "Glidepath", "settings.json");
        }
    }

    public static Settings Load(string path) {
        if (!File.Exists(path)) return new Settings();
        try {
            var loaded = new JavaScriptSerializer().Deserialize<Settings>(File.ReadAllText(path, Encoding.UTF8));
            if (loaded == null) return new Settings();
            if (loaded.Keys == null) loaded.Keys = new Dictionary<string,string>();
            if (loaded.History == null) loaded.History = new List<HistoryEntry>();
            if (string.IsNullOrEmpty(loaded.Model)) loaded.Model = "fake:demo";
            if (string.IsNullOrEmpty(loaded.Mode)) loaded.Mode = "dry-run";
            return loaded;
        } catch (ArgumentException) {
            // A damaged file is replaced on the next save, never fatal.
            return new Settings();
        } catch (InvalidOperationException) {
            return new Settings();
        }
    }

    public void Save(string path) {
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        string temp = path + ".tmp";
        File.WriteAllText(temp, new JavaScriptSerializer().Serialize(this), new UTF8Encoding(false));
        if (File.Exists(path)) File.Replace(temp, path, null);
        else File.Move(temp, path);
    }

    public static string Vendor(string model) {
        int colon = (model ?? "").IndexOf(':');
        return colon > 0 ? model.Substring(0, colon) : "";
    }

    public string Key(string vendor) {
        string sealedKey;
        if (vendor.Length == 0 || !Keys.TryGetValue(vendor, out sealedKey)) return "";
        try {
            return Encoding.UTF8.GetString(ProtectedData.Unprotect(Convert.FromBase64String(sealedKey), Entropy, DataProtectionScope.CurrentUser));
        } catch (CryptographicException) {
            // Encrypted by another Windows account or machine: ask again.
            Keys.Remove(vendor);
            return "";
        } catch (FormatException) {
            Keys.Remove(vendor);
            return "";
        }
    }

    public void SetKey(string vendor, string key) {
        if (vendor.Length == 0) return;
        if (string.IsNullOrEmpty(key)) { Keys.Remove(vendor); return; }
        Keys[vendor] = Convert.ToBase64String(ProtectedData.Protect(Encoding.UTF8.GetBytes(key), Entropy, DataProtectionScope.CurrentUser));
    }

    public void Remember(HistoryEntry entry) {
        if (!KeepHistory || string.IsNullOrWhiteSpace(entry.Text)) return;
        History.RemoveAll(e => string.Equals(e.Text, entry.Text, StringComparison.OrdinalIgnoreCase));
        History.Insert(0, entry);
        if (History.Count > HistoryLimit) History.RemoveRange(HistoryLimit, History.Count - HistoryLimit);
    }
}
