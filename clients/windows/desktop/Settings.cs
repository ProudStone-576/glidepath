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

// A routine the user saved after a verified run: its name and the brain's plan
// (named controls and words of the request, never typed text or secrets; the
// brain checks every plan again). "run <name>" replays it without the model,
// with the same safety checks and confirmations as any action.
sealed class SavedRoutine {
    public string Name { get; set; }
    public Dictionary<string,object> Plan { get; set; }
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
    public List<SavedRoutine> Routines { get; set; }
    // The realtime model for hands-free voice. Null: never chosen; empty:
    // phrase by phrase, with the AI chosen above.
    public string LiveModel { get; set; }
    // How Glidepath's own text, cursor and drawings look (Look.cs).
    public string TextColor { get; set; }
    public string BackColor { get; set; }
    public double TextSize { get; set; }
    public string Pointer { get; set; }
    public bool DrawOnScreen { get; set; }
    public const int RoutineLimit = 32;  // the brain's routines.set limit
    public const int RoutineNameLimit = 60;

    public Settings() {
        Model = "fake:demo";
        Mode = "dry-run";
        KeepHistory = true;
        Keys = new Dictionary<string,string>();
        History = new List<HistoryEntry>();
        Routines = new List<SavedRoutine>();
        TextColor = Look.DefaultText;
        BackColor = Look.DefaultBack;
        TextSize = 1;
        Pointer = "instant";
        DrawOnScreen = true;
    }

    // A name for a request: its words, at most RoutineNameLimit characters.
    public static string RoutineName(string request) {
        var name = string.Join(" ", (request ?? "").Split((char[])null, StringSplitOptions.RemoveEmptyEntries));
        var printable = new StringBuilder();
        foreach (char c in name) if (!char.IsControl(c)) printable.Append(c);
        name = printable.ToString();
        return name.Length <= RoutineNameLimit ? name : name.Substring(0, RoutineNameLimit).TrimEnd();
    }

    // The same name (any case) replaces the old routine; the newest is first.
    public bool SaveRoutine(string name, Dictionary<string,object> plan) {
        if (string.IsNullOrEmpty(name) || plan == null) return false;
        Routines.RemoveAll(r => string.Equals(r.Name, name, StringComparison.OrdinalIgnoreCase));
        Routines.Insert(0, new SavedRoutine { Name = name, Plan = plan });
        if (Routines.Count > RoutineLimit) Routines.RemoveRange(RoutineLimit, Routines.Count - RoutineLimit);
        return true;
    }

    // Rows for the host's hello, as routines.set takes them.
    public List<object> RoutineRows() {
        var rows = new List<object>();
        foreach (var r in Routines) if (r.Plan != null) rows.Add(new Dictionary<string,object> { { "name", r.Name }, { "plan", r.Plan } });
        return rows;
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
            if (loaded.Routines == null) loaded.Routines = new List<SavedRoutine>();
            if (string.IsNullOrEmpty(loaded.Model)) loaded.Model = "fake:demo";
            loaded.Model = Current(loaded.Model);
            if (string.IsNullOrEmpty(loaded.Mode)) loaded.Mode = "dry-run";
            // Edited by hand or by a newer version: fall back to what works.
            if (!Look.IsHex(loaded.TextColor)) loaded.TextColor = Look.DefaultText;
            if (!Look.IsHex(loaded.BackColor)) loaded.BackColor = Look.DefaultBack;
            loaded.TextSize = Look.Sizes[Look.SizeIndex(loaded.TextSize)];
            if (Array.IndexOf(Look.Pointers, loaded.Pointer) < 0) loaded.Pointer = "instant";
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

    // Models the provider has retired, and the one its error names instead.
    static readonly Dictionary<string,string> Retired = new Dictionary<string,string> {
        { "gemini:gemini-2.5-flash", "gemini:gemini-3.5-flash-lite" },
    };

    public static string Current(string model) {
        string next;
        return model != null && Retired.TryGetValue(model, out next) ? next : model;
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
