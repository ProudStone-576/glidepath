using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.RegularExpressions;

// What a request to change Glidepath's own look asks for. Null: not asked.
sealed class LookChange {
    public string Text, Back, Pointer;
    public int? Step;      // text size: +1 bigger, -1 smaller
    public double? Size;   // text size: exactly this
    public bool? Draw;
    public bool Reset;
}

// How Glidepath's own text on the screen looks, how fast its cursor moves and
// whether it may draw. Set in Settings, or by asking for it in plain words
// ("make your text yellow"): that runs here, without the AI, in every mode. A
// request has to be about Glidepath itself ("your", "Glidepath's"): "make the
// text bigger" is about the document on the screen and stays a normal request.
static class Look {
    public const string DefaultText = "#FFFFFF", DefaultBack = "#1F2128";
    public static readonly KeyValuePair<string,string>[] Colors = {
        Pair("White", "#FFFFFF"), Pair("Yellow", "#FFE14D"), Pair("Light green", "#7CF29A"), Pair("Light blue", "#8CCBFF"),
        Pair("Orange", "#FF9F2E"), Pair("Pink", "#FF7AB8"), Pair("Red", "#E5383B"), Pair("Green", "#1E8E4E"),
        Pair("Blue", "#1F6FEB"), Pair("Purple", "#7A3FD1"), Pair("Gray", "#8A8F98"), Pair("Dark gray", "#1F2128"),
        Pair("Navy", "#0B1F4B"), Pair("Brown", "#6B4423"), Pair("Teal", "#0F7C7C"), Pair("Black", "#000000"),
    };
    public static readonly double[] Sizes = { 0.85, 1.0, 1.3, 1.7, 2.2 };
    public static readonly string[] SizeNames = { "Small", "Normal", "Large", "Extra large", "Huge" };
    public static readonly string[] Pointers = { "instant", "fast", "normal", "slow" };
    public static readonly string[] PointerNames = { "Instant (quickest)", "Fast", "Normal", "Slow, easy to follow" };

    static readonly Dictionary<string,string> Other = new Dictionary<string,string> {
        { "grey", "Gray" }, { "dark grey", "Dark gray" }, { "dark blue", "Navy" }, { "lime", "Light green" },
        { "cyan", "Light blue" }, { "sky blue", "Light blue" }, { "violet", "Purple" }, { "dark green", "Green" },
        { "turquoise", "Teal" }, { "gold", "Yellow" },
    };
    const RegexOptions Plain = RegexOptions.CultureInvariant;
    static readonly string Named = "(?<color>" + string.Join("|", Colors.Select(c => c.Key.ToLowerInvariant())
        .Concat(Other.Keys).OrderByDescending(n => n.Length).Select(Regex.Escape)) + ")";
    const string Words = "(?:on-?screen )?(?:text|words|letters|writing|font)";
    const string Cursor = "(?:cursor|pointer|mouse)";
    static readonly Regex Polite = new Regex(@"^(?:(?:please|hey|ok|okay|glidepath|can you|could you|would you|i want you to)[ ,]+)+|[ ,]+(?:please|for me|now)$", Plain);
    static readonly Regex Owner = new Regex(@"\b(?:your|glidepath'?s)\b ?", Plain);
    static readonly Regex Lead = new Regex(@"^(?:make|turn|change|set|use|switch|move|show|write|have|give me|put)\b ?(?:the |a |an |to )?", Plain);
    // "the text in your answers" is its text.
    static readonly Regex Where = new Regex(@" (?:in|for|of|on) (?:the |all )?(?:answers?|replies|reply|cards?|bubbles?|labels?|drawings?)\b", Plain);
    static readonly Regex TextColor = new Regex("^(?:" + Words + "(?: colou?r)?|colou?r (?:of|for) " + Words + ")(?: to| in| into)? (?:be )?" + Named + "$", Plain);
    static readonly Regex ColorText = new Regex("^" + Named + " (?:for )?" + Words + "$", Plain);
    static readonly Regex BackColor = new Regex("^(?:" + Words + " )?(?:background|bubble|card)(?: colou?r)?(?: to| in)? " + Named + "$", Plain);
    static readonly Regex ColorBack = new Regex("^(?:" + Words + " )?(?:on |with )?(?:a |an )?" + Named + " (?:for )?(?:background|bubble)$", Plain);
    static readonly Regex Both = new Regex("^(?:" + Named + " " + Words + "|" + Words + "(?: to| in)? " + Named + ") (?:on|with) (?:a |an )?" + Named.Replace("color", "back") + "(?: background)?$", Plain);
    static readonly Regex Resize = new Regex("^(?:" + Words + "(?: size)?(?: to| be)? (?<size>[a-z ]+)|(?<size>[a-z ]+?) " + Words + "(?: size)?)$", Plain);
    static readonly Regex Speed = new Regex("^(?:" + Cursor + "(?: speed)?(?: go| move)?(?: to| at)?(?: a)? (?<speed>[a-z]+)(?: speed)?|(?<speed>[a-z]+) " + Cursor + "(?: speed)?)$", Plain);
    static readonly Regex Slow = new Regex("^(?:slow(?: down)? (?:the )?" + Cursor + "(?: down)?)$", Plain);
    static readonly Regex Quick = new Regex("^(?:speed(?: up)? (?:the )?" + Cursor + "(?: up)?)$", Plain);
    static readonly Regex Drawing = new Regex(@"^(?:(?<on>start|turn on|enable)|stop|turn off|disable|don'?t) (?:the )?draw(?:ings?)?(?: on (?:my |the )?screen)?$", Plain);
    static readonly Regex ResetAll = new Regex("^reset (?:the )?(?:look|colou?rs?|text|style|" + Words + "(?: colou?r| size)?)$", Plain);

    static KeyValuePair<string,string> Pair(string name, string hex) { return new KeyValuePair<string,string>(name, hex); }

    public static string Hex(string name) {
        string known = name.Trim().ToLowerInvariant(), other;
        if (Other.TryGetValue(known, out other)) known = other.ToLowerInvariant();
        return Colors.First(c => c.Key.ToLowerInvariant() == known).Value;
    }

    public static string ColorName(string hex) {
        var found = Colors.FirstOrDefault(c => string.Equals(c.Value, hex, StringComparison.OrdinalIgnoreCase));
        return found.Key ?? hex;
    }

    // Null: not a request about Glidepath's own look, or only partly one.
    public static LookChange Requested(string request) {
        string said = Regex.Replace((request ?? "").Trim().ToLowerInvariant().Replace('’', '\''), @"\s+", " ").TrimEnd('.', '!', '?', ' ');
        if (said.Length == 0 || said.Length > 160) return null;
        said = Polite.Replace(Polite.Replace(said, ""), "");
        bool own = Owner.IsMatch(said);
        var change = new LookChange();
        foreach (string part in Regex.Split(said, @"(?:,? and |, )")) {
            string clause = Owner.Replace(part, "").Trim();
            // Drawing is something only Glidepath does; the rest names whose it is.
            var drawing = Drawing.Match(clause);
            if (drawing.Success) { change.Draw = drawing.Groups["on"].Success; continue; }
            if (!own || !Clause(clause, change)) return null;
        }
        return change;
    }

    static bool Clause(string clause, LookChange change) {
        if (ResetAll.IsMatch(clause)) { change.Reset = true; return true; }
        if (Slow.IsMatch(clause)) { change.Pointer = "slower"; return true; }
        if (Quick.IsMatch(clause)) { change.Pointer = "faster"; return true; }
        clause = Where.Replace(Lead.Replace(clause, "", 1), "");
        Match m;
        if ((m = Both.Match(clause)).Success) {
            change.Text = Hex(m.Groups["color"].Value);
            change.Back = Hex(m.Groups["back"].Value);
            return true;
        }
        if ((m = TextColor.Match(clause)).Success || (m = ColorText.Match(clause)).Success) { change.Text = Hex(m.Groups["color"].Value); return true; }
        if ((m = BackColor.Match(clause)).Success || (m = ColorBack.Match(clause)).Success) { change.Back = Hex(m.Groups["color"].Value); return true; }
        if ((m = Speed.Match(clause)).Success) {
            switch (m.Groups["speed"].Value) {
                case "faster": case "quicker": change.Pointer = "faster"; return true;
                case "slower": change.Pointer = "slower"; return true;
                case "slow": case "slowly": change.Pointer = "slow"; return true;
                case "normal": case "medium": change.Pointer = "normal"; return true;
                case "fast": case "quick": case "quickly": change.Pointer = "fast"; return true;
                case "instant": case "instantly": change.Pointer = "instant"; return true;
                default: return false;
            }
        }
        if ((m = Resize.Match(clause)).Success) {
            switch (m.Groups["size"].Value.Trim()) {
                case "bigger": case "larger": case "a bit bigger": case "a little bigger": case "a bit larger": change.Step = 1; return true;
                case "smaller": case "a bit smaller": case "a little smaller": change.Step = -1; return true;
                case "small": change.Size = Sizes[0]; return true;
                case "normal": case "normal size": change.Size = Sizes[1]; return true;
                case "big": case "large": change.Size = Sizes[2]; return true;
                case "extra large": case "very big": case "very large": change.Size = Sizes[3]; return true;
                case "huge": change.Size = Sizes[4]; return true;
                default: return false;
            }
        }
        return false;
    }

    public static int SizeIndex(double size) {
        int best = 0;
        for (int i = 1; i < Sizes.Length; i++) if (Math.Abs(Sizes[i] - size) < Math.Abs(Sizes[best] - size)) best = i;
        return best;
    }

    // Changes the settings and says what happened, in words for the user.
    public static string Apply(Settings s, LookChange change) {
        var said = new List<string>();
        if (change.Reset) {
            s.TextColor = DefaultText; s.BackColor = DefaultBack; s.TextSize = 1.0;
            said.Add("My text is back to normal.");
        }
        if (change.Text != null) { s.TextColor = change.Text; said.Add("My text is now " + ColorName(change.Text).ToLowerInvariant() + "."); }
        if (change.Back != null) { s.BackColor = change.Back; said.Add("The background is now " + ColorName(change.Back).ToLowerInvariant() + "."); }
        if ((change.Text != null || change.Back != null) && Contrast(s.TextColor, s.BackColor) < 3) {
            // Unreadable together: the one not asked for (else the text) gives way.
            string readable = Contrast("#FFFFFF", change.Back != null ? s.BackColor : s.TextColor) >= 4 ? "#FFFFFF" : "#000000";
            if (change.Back != null) s.TextColor = readable; else s.BackColor = readable;
            said.Add("To keep it readable, " + (change.Back != null ? "the text" : "the background") + " is " + ColorName(readable).ToLowerInvariant() + ".");
        }
        if (change.Step.HasValue || change.Size.HasValue) {
            int now = SizeIndex(s.TextSize);
            int next = change.Size.HasValue ? SizeIndex(change.Size.Value) : Math.Max(0, Math.Min(Sizes.Length - 1, now + change.Step.Value));
            bool same = next == now && change.Step.HasValue;
            s.TextSize = Sizes[next];
            said.Add(same ? "My text is already as " + (change.Step > 0 ? "big" : "small") + " as it gets." : "Text size: " + SizeNames[next].ToLowerInvariant() + ".");
        }
        if (change.Pointer != null) {
            int now = Math.Max(0, Array.IndexOf(Pointers, s.Pointer));
            int next = change.Pointer == "slower" ? Math.Min(Pointers.Length - 1, now + 1) :
                change.Pointer == "faster" ? Math.Max(0, now - 1) : Array.IndexOf(Pointers, change.Pointer);
            s.Pointer = Pointers[next];
            said.Add("My cursor speed is now " + s.Pointer + ".");
        }
        if (change.Draw.HasValue) {
            s.DrawOnScreen = change.Draw.Value;
            said.Add(change.Draw.Value ? "I can draw on your screen again, from the next request." : "I will not draw on your screen from the next request.");
        }
        return string.Join(" ", said);
    }

    // Pixels per second; null: the cursor is there at once.
    public static double? PixelsPerSecond(string pointer) {
        switch (pointer) {
            case "fast": return 4000;
            case "normal": return 2000;
            case "slow": return 800;
            default: return null;
        }
    }

    public static bool IsHex(string color) {
        return color != null && Regex.IsMatch(color, "^#[0-9A-Fa-f]{6}$");
    }

    static double Luminance(string hex) {
        double total = 0;
        double[] weights = { 0.2126, 0.7152, 0.0722 };
        for (int i = 0; i < 3; i++) {
            double c = int.Parse(hex.Substring(1 + 2 * i, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture) / 255.0;
            total += weights[i] * (c <= 0.04045 ? c / 12.92 : Math.Pow((c + 0.055) / 1.055, 2.4));
        }
        return total;
    }

    // WCAG contrast ratio, 1 to 21.
    public static double Contrast(string a, string b) {
        double x = Luminance(a), y = Luminance(b);
        return (Math.Max(x, y) + 0.05) / (Math.Min(x, y) + 0.05);
    }
}
