using System;
using System.Collections.Generic;
using System.Linq;

// Part of --settings-test: which words change Glidepath's own look, and which
// are ordinary requests that go to the AI.
static class LookTest {
    static string Said(string request) {
        var c = Look.Requested(request);
        if (c == null) return "";
        var parts = new List<string>();
        if (c.Text != null) parts.Add("text " + Look.ColorName(c.Text));
        if (c.Back != null) parts.Add("back " + Look.ColorName(c.Back));
        if (c.Step.HasValue) parts.Add("step " + c.Step);
        if (c.Size.HasValue) parts.Add("size " + Look.SizeNames[Look.SizeIndex(c.Size.Value)]);
        if (c.Pointer != null) parts.Add("pointer " + c.Pointer);
        if (c.Draw.HasValue) parts.Add("draw " + c.Draw);
        if (c.Reset) parts.Add("reset");
        return string.Join(", ", parts);
    }

    public static void Add(Dictionary<string,bool> checks) {
        var asked = new Dictionary<string,string> {
            { "Make your text yellow", "text Yellow" },
            { "Can you please make your on-screen text yellow?", "text Yellow" },
            { "change your text color to light blue", "text Light blue" },
            { "Change the colour of your text to dark grey", "text Dark gray" },
            { "use yellow for your text", "text Yellow" },
            { "make the text in your answers orange", "text Orange" },
            { "Make your background black.", "back Black" },
            { "use black for your background", "back Black" },
            { "put your text on a navy background", "back Navy" },
            { "make your text white on a blue background", "text White, back Blue" },
            { "Make your text yellow and your background black", "text Yellow, back Black" },
            { "make your text bigger", "step 1" },
            { "bigger text for your answers", "step 1" },
            { "Make your text a little smaller please", "step -1" },
            { "make your text huge", "size Huge" },
            { "set your text size to normal", "size Normal" },
            { "slow down your cursor", "pointer slower" },
            { "slow your cursor down", "pointer slower" },
            { "Move your cursor faster", "pointer faster" },
            { "make your mouse slower", "pointer slower" },
            { "set your cursor speed to instant", "pointer instant" },
            { "make Glidepath's text green", "text Green" },
            { "make Glidepath’s cursor slow", "pointer slow" },
            { "stop drawing on my screen", "draw False" },
            { "turn on drawing", "draw True" },
            { "reset your colors", "reset" },
        };
        foreach (var a in asked) checks.Add("look: " + a.Key, Said(a.Key) == a.Value);
        foreach (string other in new[] {
            "", "make the text bigger", "make the text yellow", "make this heading blue", "type your text in the box",
            "change the background to black", "move the cursor to the end", "send your text to Sam", "make your text yellow and open Notepad",
            "open Paint and draw a cat", "draw a circle around the search box", "write your answer in Word", "make your text plaid",
            "make my mouse faster", "delete your text", "what color is your text", "make your text yellow in the document", "write your text in blue in Word", "highlight your answers",
        }) checks.Add("not look: " + other, Look.Requested(other) == null);

        var s = new Settings();
        string said = Look.Apply(s, Look.Requested("make your text yellow"));
        checks.Add("look applied and said", s.TextColor == "#FFE14D" && s.BackColor == Look.DefaultBack && said == "My text is now yellow.");
        said = Look.Apply(s, Look.Requested("make your background white"));
        checks.Add("unreadable pair fixed", s.BackColor == "#FFFFFF" && s.TextColor == "#000000" && said.Contains("the text is black"));
        said = Look.Apply(s, Look.Requested("make your text white"));
        checks.Add("the colour asked for stays", s.TextColor == "#FFFFFF" && s.BackColor == "#000000" && said.Contains("the background is black"));
        checks.Add("every pair ends readable", Look.Colors.All(a => Look.Colors.All(b => {
            var pair = new Settings { TextColor = a.Value };
            Look.Apply(pair, new LookChange { Back = b.Value });
            var other = new Settings { BackColor = b.Value };
            Look.Apply(other, new LookChange { Text = a.Value });
            return pair.BackColor == b.Value && other.TextColor == a.Value &&
                Look.Contrast(pair.TextColor, pair.BackColor) >= 3 && Look.Contrast(other.TextColor, other.BackColor) >= 3;
        })));
        for (int i = 0; i < 8; i++) said = Look.Apply(s, new LookChange { Step = 1 });
        checks.Add("text size ends at huge", s.TextSize == Look.Sizes.Last() && said.Contains("already as big"));
        Look.Apply(s, new LookChange { Pointer = "slower" });
        checks.Add("cursor steps down", s.Pointer == "fast" && Look.PixelsPerSecond(s.Pointer) == 4000);
        for (int i = 0; i < 5; i++) Look.Apply(s, new LookChange { Pointer = "slower" });
        checks.Add("cursor ends at slow", s.Pointer == "slow");
        Look.Apply(s, new LookChange { Pointer = "instant", Draw = false, Reset = true });
        checks.Add("reset keeps cursor and drawing", s.TextColor == Look.DefaultText && s.BackColor == Look.DefaultBack && s.TextSize == 1 &&
            Look.PixelsPerSecond(s.Pointer) == null && !s.DrawOnScreen);
        checks.Add("contrast", Math.Abs(Look.Contrast("#FFFFFF", "#000000") - 21) < 0.01 && Math.Abs(Look.Contrast("#808080", "#808080") - 1) < 0.01);
    }
}
