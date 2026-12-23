using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

// Part of --settings-test: draws what the host can send and looks at the
// pixels. Also leaves drawings.png, to look at by eye.
static class DrawingTest {
    const int W = 1000, H = 700;
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static readonly string Long = string.Join(" ", Enumerable.Repeat("Every word of this has to stay inside.", 60));

    static Dictionary<string,object> Line(string json) { return Json.Deserialize<Dictionary<string,object>>(json); }

    static string Mark(int key, string shape, string points, string more = "") {
        return "{\"add\":{\"key\":" + key + ",\"shape\":\"" + shape + "\",\"points\":" + points + more + "}}";
    }

    static string Written(string text, string area) { return ",\"text\":" + Json.Serialize(text) + ",\"text_area\":" + area; }

    static RenderTargetBitmap Picture(DrawingBoard board, double now, Ink ink, Brush page = null) {
        var visual = new DrawingVisual();
        using (var dc = visual.RenderOpen()) {
            if (page != null) dc.DrawRectangle(page, null, new Rect(0, 0, W, H));
            board.Render(dc, now, p => p, ink, 1);
        }
        var bitmap = new RenderTargetBitmap(W, H, 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(visual);
        return bitmap;
    }

    // Which pixels are drawn on (any opacity at all).
    static Func<int,int,bool> Pixels(string[] lines, double now, Ink ink = null) {
        var board = new DrawingBoard();
        foreach (string line in lines) board.Apply(Line(line), 0);
        var data = new byte[W * H * 4];
        Picture(board, now, ink ?? new Ink(Look.DefaultText, Look.DefaultBack, 1)).CopyPixels(data, W * 4, 0);
        return (x, y) => data[(y * W + x) * 4 + 3] != 0;
    }

    // How many pixels have the colour of the text.
    static int Letters(DrawingBoard board, double size) {
        var data = new byte[W * H * 4];
        Picture(board, 1, new Ink("#FFFFFF", "#000000", size)).CopyPixels(data, W * 4, 0);
        int found = 0;
        for (int i = 0; i < data.Length; i += 4) if (data[i] > 150 && data[i + 1] > 150 && data[i + 2] > 150) found++;
        return found;
    }

    static bool Inside(Func<int,int,bool> on, int x, int y, int w, int h) {
        bool any = false;
        for (int py = 0; py < H; py++) for (int px = 0; px < W; px++) {
            if (!on(px, py)) continue;
            // One pixel for the soft edge of a border drawn on the rim.
            if (px < x - 1 || py < y - 1 || px > x + w || py > y + h) return false;
            any = true;
        }
        return any;
    }

    public static void Add(Dictionary<string,bool> checks) {
        var on = Pixels(new[] { Mark(1, "box", "[[100,100],[300,200]]") }, 1);
        checks.Add("box is an outline", on(200, 100) && on(300, 150) && !on(200, 150) && !on(90, 90));
        on = Pixels(new[] { Mark(1, "ellipse", "[[100,100],[300,200]]", ",\"color\":\"#FF00FF00\",\"width\":4") }, 1);
        checks.Add("ellipse is round", on(200, 100) && on(100, 150) && !on(103, 103) && !on(200, 150));
        on = Pixels(new[] { Mark(1, "arrow", "[[100,300],[500,300]]", ",\"straight\":true") }, 1);
        checks.Add("arrow has a head at its end", on(300, 300) && on(498, 300) && on(488, 294) && !on(112, 306) && !on(520, 300));
        on = Pixels(new[] { Mark(1, "arrow", "[[100,300],[500,300]]") }, 1);
        checks.Add("arrow bends", !on(300, 300) && on(498, 300));
        on = Pixels(new[] { Mark(1, "step", "[[400,300]]", ",\"n\":3") }, 1);
        checks.Add("step badge", on(400, 300) && on(410, 300) && !on(420, 300));
        string pen = Mark(1, "pen", "[[100,500],[500,500],[900,500]]", ",\"speed\":400.0");
        on = Pixels(new[] { pen }, 1);
        checks.Add("ink comes at its speed", on(250, 500) && on(480, 500) && !on(520, 500));
        on = Pixels(new[] { pen }, 3);
        checks.Add("ink gets to the end", on(890, 500));
        foreach (double size in new[] { 0.85, 1.0, 2.2 }) foreach (string shape in new[] { "text", "card", "label", "answer" }) {
            on = Pixels(new[] { Mark(1, shape, "[[300,200]]", Written(Long, "[300,200,320,180]")) }, 1, new Ink("#FFFFFF", "#0B1F4B", size));
            checks.Add(shape + " stays in its area at size " + size, Inside(on, 300, 200, 320, 180));
        }
        // Asked for bigger text while a label is up: it stays readable.
        var label = new DrawingBoard();
        label.Apply(Line(Mark(1, "label", "[[300,200]]", Written("Not this one", "[300,200,130,33]"))), 0);
        int small = Letters(label, 1), large = Letters(label, 2.2);
        checks.Add("a label stays readable when the text gets bigger", small > 80 && large >= small);
        var card = new DrawingBoard();
        card.Apply(Line(Mark(1, "card", "[[300,200]]", Written("Short", "[300,200,300,120]"))), 0);
        checks.Add("a card with room grows with the text", Letters(card, 1) * 2 < Letters(card, 2.2));
        checks.Add("a list shows names", new[] { "Gemini Live" }.SequenceEqual(new[] { Desktop.VoiceName(1) }));
        on = Pixels(new[] { Mark(1, "box", "[[300,300],[500,400]]", Written("Save is here", "[300,240,320,54]")) }, 1);
        checks.Add("text above a box sits on it", on(306, 285) && !on(306, 245) && on(400, 300));
        on = Pixels(new[] { Mark(1, "box", "[[100,100],[300,200]]"), "{\"move\":{\"keys\":[1],\"dx\":400,\"dy\":50.5}}" }, 1);
        checks.Add("a drawing follows its window", !on(200, 100) && on(600, 150));
        on = Pixels(new[] { Mark(1, "box", "[[100,100],[300,200]]"), Mark(2, "box", "[[500,100],[700,200]]"), "{\"remove\":[1]}" }, 1);
        checks.Add("a removed drawing is gone", !on(200, 100) && on(600, 100));

        var board = new DrawingBoard();
        board.Apply(Line(Mark(1, "circle", "[[0,0],[9,9]]", ",\"life_ms\":6000")), 10);
        board.Apply(Line(Mark(2, "circle", "[[0,0],[9,9]]")), 10);
        board.Expire(15.9);
        int before = board.Count;
        board.Expire(16.1);
        checks.Add("a drawing goes when its time is over, a kept one stays", before == 2 && board.Count == 1 && board.Shown == 2);

        var spans = new List<Markdown.Span>();
        string text = Markdown.Read("## Saving\nPress **Save** or `Ctrl+S`.\n- one\n* *two*\n2 * 3 * 4 ** x\n", spans);
        checks.Add("markdown text", text == "Saving\nPress Save or Ctrl+S.\n•  one\n•  two\n2 * 3 * 4 ** x\n");
        checks.Add("markdown styles", string.Join(" ", spans.Select(s => s.Kind + ":" + text.Substring(s.Start, s.Length))) == "h:Saving b:Save c:Ctrl+S i:two");
        checks.Add("a message stays long enough to read", Companion.ReadingTime("ok") == 4.5 && Math.Abs(Companion.ReadingTime(new string('a', 200)) - 12.5) < 0.001 &&
            Companion.ReadingTime(new string('a', 5000)) == 30);
        Gallery();
    }

    static void Gallery() {
        var board = new DrawingBoard();
        foreach (string line in new[] {
            Mark(1, "box", "[[60,90],[260,150]]", Written("Open this menu first", "[60,50,300,36]")),
            Mark(2, "circle", "[[340,60],[440,160]]", ",\"color\":\"#FF1E8E4E\"" + Written("Save", "[450,95,200,30]")),
            Mark(3, "arrow", "[[620,60],[520,190]]", ",\"color\":\"#FF1F6FEB\""),
            Mark(4, "arrow", "[[760,60],[760,190]]", ",\"straight\":true,\"width\":6"),
            Mark(5, "step", "[[80,240]]", ",\"n\":1" + Written("Click here", "[104,222,240,36]")),
            Mark(6, "step", "[[80,290]]", ",\"n\":2,\"color\":\"#FFFFE14D\"" + Written("Then type your name", "[104,272,280,36]")),
            Mark(7, "marker", "[[420,250],[560,246],[700,252]]", ",\"color\":\"#FFFFE14D\""),
            Mark(8, "pen", "[[420,320],[470,280],[520,340],[570,290],[640,330]]"),
            Mark(9, "label", "[[60,340]]", ",\"color\":\"#FFE5383B\"" + Written("Not this one", "[60,340,260,34]")),
            Mark(10, "card", "[[60,400]]", Written("Two things are missing: the date and your signature on page 3.", "[60,400,300,120]")),
            Mark(11, "answer", "[[420,390]]", Written("## How to save\nPress **Save** or `Ctrl+S`.\n- It keeps the *newest* version\n- The old one stays in History\n\n" + Long, "[420,390,520,280]")),
        }) board.Apply(Line(line), 0);
        Save(Picture(board, 2, new Ink(Look.DefaultText, Look.DefaultBack, 1), Brushes.White), "drawings.png");
        Save(Picture(board, 2, new Ink("#FFE14D", "#0B1F4B", 1.3), Brushes.DimGray), "drawings-large.png");
    }

    public static void Save(BitmapSource picture, string name) {
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(picture));
        using (var file = File.Create(name)) encoder.Save(file);
    }
}
