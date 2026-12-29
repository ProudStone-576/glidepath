using System.Collections;
using System.Collections.Generic;

// Proof of done (src/glidepath/receipt.py) as lines for the panel log: the
// verdict, each planned check with whether the screen showed it, and the last
// check's detail. The brain sends only goals and texts its check plan named.
static class ReceiptText {
    public static string Header(string verdict) {
        switch (verdict) {
            case "verified": return "✓  Confirmed on screen";
            case "unchecked": return "✓  Done (nothing on screen could confirm it)";
            case "answered": return "✓  Answered (nothing on the screen was changed)";
            case "unconfirmed": return "?  Not confirmed: nothing on the screen proves it";
            default: return "×  Not finished";
        }
    }

    public static List<string> Lines(Dictionary<string,object> receipt) {
        var lines = new List<string>();
        bool local = receipt.ContainsKey("local") && receipt["local"] is bool && (bool)receipt["local"];
        lines.Add(local ? "⚡  Ran locally: no AI call" : Header(Text(receipt, "verdict")));
        var checks = receipt.ContainsKey("checks") ? receipt["checks"] as IList : null;
        if (checks != null) {
            foreach (var item in checks) {
                var check = item as Dictionary<string,object>;
                if (check == null) continue;
                bool seen = check.ContainsKey("seen") && check["seen"] is bool && (bool)check["seen"];
                var shown = new List<string>();
                var shows = check.ContainsKey("shows") ? check["shows"] as IList : null;
                if (shows != null) foreach (var s in shows) shown.Add("“" + s + "”");
                lines.Add("    " + (seen ? "✓ " : "· ") + Text(check, "goal") +
                    (shown.Count > 0 ? "  (" + string.Join(", ", shown) + (seen ? " seen)" : " not seen)") : ""));
            }
        }
        string evidence = Text(receipt, "evidence");
        if (evidence.Length > 0) lines.Add("    " + evidence);
        var after = receipt.ContainsKey("after") ? receipt["after"] as IList : null;
        if (after != null) foreach (var said in after) lines.Add("    The screen then said: “" + said + "”");
        lines.Add("    " + Number(receipt, "steps") + " steps" + (local ? "" : ", " + Number(receipt, "turns") + " model turns"));
        return lines;
    }

    static string Text(Dictionary<string,object> d, string key) {
        return d.ContainsKey(key) && d[key] != null ? d[key].ToString() : "";
    }

    static int Number(Dictionary<string,object> d, string key) {
        return d.ContainsKey(key) && d[key] is int ? (int)d[key] : 0;
    }
}
