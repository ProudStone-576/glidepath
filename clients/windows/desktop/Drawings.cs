using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Windows;
using System.Windows.Media;

// One drawing on the screen, as the host sends it (clients/core/src/draw.rs,
// Mark). Points and the text area are in physical pixels of the whole screen.
sealed class Drawing {
    public long Key;
    public string Shape, Text;
    public Point[] Points;
    public Rect? Area;
    public int? Number;
    public Color? Color;
    public double? Width, Speed, Life;  // Life in seconds
    public bool Straight;
    public double Born;
    internal FormattedText Laid;  // the text as laid out for LaidFor, in LaidIn
    internal Ink LaidFor;
    internal Size LaidIn;
    internal double FirstSize, LaidSize;  // text size when it appeared, and now

    public static Drawing From(IDictionary<string,object> mark, double now) {
        var d = new Drawing { Key = Convert.ToInt64(mark["key"]), Shape = (string)mark["shape"], Born = now };
        d.Points = ((IEnumerable)mark["points"]).Cast<IList>().Select(p => new Point(Real(p[0]), Real(p[1]))).ToArray();
        object value;
        if (mark.TryGetValue("text", out value)) d.Text = (string)value;
        if (mark.TryGetValue("text_area", out value)) {
            var a = (IList)value;
            d.Area = new Rect(Real(a[0]), Real(a[1]), Math.Max(0, Real(a[2])), Math.Max(0, Real(a[3])));
        }
        if (mark.TryGetValue("n", out value)) d.Number = Convert.ToInt32(value);
        if (mark.TryGetValue("color", out value)) d.Color = (Color)ColorConverter.ConvertFromString((string)value);
        if (mark.TryGetValue("width", out value)) d.Width = Real(value);
        if (mark.TryGetValue("speed", out value)) d.Speed = Real(value);
        if (mark.TryGetValue("life_ms", out value)) d.Life = Real(value) / 1000;
        d.Straight = mark.TryGetValue("straight", out value) && (bool)value;
        return d;
    }

    static double Real(object value) { return Convert.ToDouble(value, CultureInfo.InvariantCulture); }
}

// The colours and text size the user chose, ready to draw with.
sealed class Ink {
    public readonly Brush Text, Back;
    public readonly double Size;

    public Ink(string text, string back, double size) {
        Text = Solid(text, 255);
        Back = Solid(back, 240);
        Size = size;
    }

    static Brush Solid(string hex, byte alpha) {
        var c = (Color)ColorConverter.ConvertFromString(hex);
        return Frozen(Color.FromArgb(alpha, c.R, c.G, c.B));
    }

    public static Brush Frozen(Color color) {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }
}

// Every drawing that is up. The host decides what is drawn, where, and what
// has to go; this shows it, fades it when its time is over and never writes
// outside the text area the host checked.
sealed class DrawingBoard {
    const double FadeIn = 0.16, FadeOut = 0.45;
    static readonly Color Usual = Color.FromRgb(255, 90, 31);
    readonly List<Drawing> drawings = new List<Drawing>();

    public int Count { get { return drawings.Count; } }
    public int Shown { get; private set; }  // ever, for the self-test

    // What the host said: {"add":{...}}, {"remove":[1]} or {"move":{"keys":[1],"dx":3,"dy":4}}.
    // Returns the drawing it added, if any.
    public Drawing Apply(IDictionary<string,object> change, double now) {
        object value;
        if (change.TryGetValue("add", out value)) {
            var added = Drawing.From((IDictionary<string,object>)value, now);
            drawings.Add(added);
            Shown++;
            return added;
        }
        if (change.TryGetValue("remove", out value)) {
            var keys = Keys(value);
            drawings.RemoveAll(d => keys.Contains(d.Key));
        } else if (change.TryGetValue("move", out value)) {
            var move = (IDictionary<string,object>)value;
            var keys = Keys(move["keys"]);
            var by = new Vector(Convert.ToDouble(move["dx"], CultureInfo.InvariantCulture), Convert.ToDouble(move["dy"], CultureInfo.InvariantCulture));
            foreach (var d in drawings.Where(d => keys.Contains(d.Key))) {
                for (int i = 0; i < d.Points.Length; i++) d.Points[i] += by;
                if (d.Area.HasValue) d.Area = Rect.Offset(d.Area.Value, by);
            }
        }
        return null;
    }

    static HashSet<long> Keys(object list) {
        return new HashSet<long>(((IEnumerable)list).Cast<object>().Select(k => Convert.ToInt64(k)));
    }

    public void Clear() { drawings.Clear(); }

    public void Expire(double now) { drawings.RemoveAll(d => d.Life.HasValue && now - d.Born >= d.Life.Value); }

    // `local`: from screen pixels to the overlay; `dip`: text pixels per unit.
    public void Render(DrawingContext dc, double now, Func<Point,Point> local, Ink ink, double dip) {
        foreach (var d in drawings) {
            double age = now - d.Born;
            double opacity = Math.Min(1, age / FadeIn);
            if (d.Life.HasValue) opacity = Math.Min(opacity, (d.Life.Value - age) / FadeOut);
            dc.PushOpacity(Math.Max(0, opacity));
            Shape(dc, d, age, d.Points.Select(local).ToArray(), ink, dip);
            if (d.Text != null && d.Area.HasValue)
                Write(dc, d, new Rect(local(d.Area.Value.TopLeft), local(d.Area.Value.BottomRight)), d.Points.Select(local).ToArray(), ink, dip);
            dc.Pop();
        }
    }

    static Pen Line(Color color, double width, double extra, byte alpha) {
        var pen = new Pen(Ink.Frozen(extra > 0 ? Color.FromArgb(alpha, 0, 0, 0) : color), width + extra) {
            StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round, LineJoin = PenLineJoin.Round
        };
        pen.Freeze();
        return pen;
    }

    // Every line is drawn twice: a soft dark edge first, so it shows on any page.
    static void Trace(DrawingContext dc, Geometry shape, Color color, double width) {
        dc.DrawGeometry(null, Line(color, width, 3, 90), shape);
        dc.DrawGeometry(null, Line(color, width, 0, 0), shape);
    }

    static void Shape(DrawingContext dc, Drawing d, double age, Point[] p, Ink ink, double dip) {
        var color = d.Color ?? Usual;
        double width = d.Width ?? (d.Shape == "marker" ? 18 : 3.5);
        switch (d.Shape) {
            case "box":
                Trace(dc, new RectangleGeometry(new Rect(p[0], p[1]), 8, 8), color, width);
                break;
            case "circle": case "ellipse":
                Trace(dc, new EllipseGeometry(new Rect(p[0], p[1])), color, width);
                break;
            case "line":
                Trace(dc, new LineGeometry(p[0], p[1]), color, width);
                break;
            case "arrow":
                Trace(dc, Arrow(p[0], p[1], d.Straight, width), color, width);
                break;
            case "stroke": case "pen": case "marker":
                var path = Smooth(p);
                // Speed is in screen pixels per second; the overlay may be scaled.
                double scale = Distance(p) / Math.Max(1, Distance(d.Points));
                path = Until(path, d.Speed.HasValue ? age * d.Speed.Value * scale : double.PositiveInfinity);
                if (path.Count < 2) break;
                var ribbon = Polyline(path);
                if (d.Shape == "marker") dc.DrawGeometry(null, Line(Color.FromArgb(105, color.R, color.G, color.B), width, 0, 0), ribbon);
                else Trace(dc, ribbon, color, width);
                break;
            case "step":
                double r = 14 * ink.Size;
                dc.DrawEllipse(Ink.Frozen(Color.FromArgb(90, 0, 0, 0)), null, p[0], r + 2, r + 2);
                dc.DrawEllipse(Ink.Frozen(color), null, p[0], r, r);
                string hex = "#" + color.R.ToString("X2") + color.G.ToString("X2") + color.B.ToString("X2");
                var number = Plain((d.Number ?? 1).ToString(CultureInfo.InvariantCulture),
                    Look.Contrast("#FFFFFF", hex) >= 2.6 ? Brushes.White : Brushes.Black, 15 * ink.Size, dip);
                dc.DrawText(number, p[0] - new Vector(number.Width / 2, number.Height / 2));
                break;
        }
    }

    static Geometry Arrow(Point from, Point to, bool straight, double width) {
        var along = to - from;
        var middle = from + along / 2 + (straight ? new Vector() : new Vector(-along.Y, along.X) * 0.16);
        var into = to - middle;
        if (into.Length < 0.5) into = new Vector(0, 1);
        into.Normalize();
        double head = Math.Min(12 + width * 2, Math.Max(8, along.Length * 0.45));
        var side = new Vector(-into.Y, into.X);
        var shape = new StreamGeometry();
        using (var g = shape.Open()) {
            g.BeginFigure(from, false, false);
            g.QuadraticBezierTo(middle, to, true, true);
            g.BeginFigure(to - into * head + side * head * 0.6, false, false);
            g.LineTo(to, true, true);
            g.LineTo(to - into * head - side * head * 0.6, true, true);
        }
        shape.Freeze();
        return shape;
    }

    // A curve through every point (Catmull-Rom), as short straight pieces.
    public static List<Point> Smooth(Point[] p) {
        var path = new List<Point>();
        if (p.Length < 3) { path.AddRange(p); return path; }
        path.Add(p[0]);
        for (int i = 0; i + 1 < p.Length; i++) {
            Vector a = (Vector)p[Math.Max(0, i - 1)], b = (Vector)p[i], c = (Vector)p[i + 1], d = (Vector)p[Math.Min(p.Length - 1, i + 2)];
            int pieces = Math.Max(1, Math.Min(24, (int)((c - b).Length / 6)));
            for (int k = 1; k <= pieces; k++) {
                double t = k / (double)pieces, tt = t * t, ttt = tt * t;
                path.Add((Point)(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * tt + (3 * b - a - 3 * c + d) * ttt)));
            }
        }
        return path;
    }

    static double Distance(IList<Point> p) {
        double total = 0;
        for (int i = 1; i < p.Count; i++) total += (p[i] - p[i - 1]).Length;
        return total;
    }

    // The first `length` of a path: how far the pen has come.
    public static List<Point> Until(List<Point> path, double length) {
        var drawn = new List<Point>();
        for (int i = 0; i < path.Count; i++) {
            if (i == 0) { drawn.Add(path[0]); continue; }
            var step = path[i] - path[i - 1];
            if (step.Length > length) { drawn.Add(path[i - 1] + step * (Math.Max(0, length) / step.Length)); break; }
            length -= step.Length;
            drawn.Add(path[i]);
        }
        return drawn;
    }

    static Geometry Polyline(List<Point> path) {
        var shape = new StreamGeometry();
        using (var g = shape.Open()) {
            g.BeginFigure(path[0], false, false);
            g.PolyLineTo(path.Skip(1).ToList(), true, true);
        }
        shape.Freeze();
        return shape;
    }

    static FormattedText Plain(string value, Brush brush, double size, double dip) {
        return new FormattedText(value, CultureInfo.CurrentCulture, FlowDirection.LeftToRight,
            new Typeface("Segoe UI Semibold"), size, brush, dip);
    }

    static void Write(DrawingContext dc, Drawing d, Rect area, Point[] p, Ink ink, double dip) {
        bool answer = d.Shape == "answer", card = answer || d.Shape == "card" || d.Shape == "text";
        // At size 1: the space beside and above the text, its size, and a colour
        // bar that ties a card, a label or a shape's text to its drawing.
        double across = answer ? 18 : card ? 14 : 10, down = answer ? 16 : card ? 11 : 5, letters = answer ? 14.5 : card ? 14 : 13.5;
        double bar = d.Color.HasValue && !answer ? 4 : 0;
        if (d.Laid == null || d.LaidFor != ink || d.LaidIn != area.Size) {
            if (d.FirstSize == 0) d.FirstSize = ink.Size;
            // The area was made for the size the text had when it appeared. Made
            // bigger since then, it grows if it still fits; one line always has to.
            double line = area.Height / (letters * 1.4 + 2 * down);
            foreach (double size in new[] { ink.Size, Math.Min(ink.Size, d.FirstSize), Math.Min(Math.Min(ink.Size, d.FirstSize), line) }) {
                double wide = area.Width - (2 * across + bar) * size, high = area.Height - 2 * down * size;
                if (wide < 8 || high < 4) continue;
                var laid = answer ? Markdown.Lay(d.Text, ink, letters * size, dip) : Plain(d.Text, ink.Text, letters * size, dip);
                laid.MaxTextWidth = wide;
                bool fits = laid.Height <= high;
                laid.MaxTextHeight = high;
                laid.Trimming = TextTrimming.WordEllipsis;
                d.Laid = laid;
                d.LaidSize = size;
                if (fits) break;
            }
            d.LaidFor = ink;
            d.LaidIn = area.Size;
        }
        if (d.Laid == null) return;  // no room for a single letter
        var text = d.Laid;
        across *= d.LaidSize;
        down *= d.LaidSize;
        bar *= d.LaidSize;
        double w = Math.Min(area.Width, text.Width + 2 * across + bar + 1), h = Math.Min(area.Height, text.Height + 2 * down);
        // Text above its shape sits on it; an arrow's text is centred on the tail.
        double x = d.Shape == "arrow" ? area.X + (area.Width - w) / 2 : area.X;
        bool above = !card && d.Shape != "label" && d.Shape != "step" && area.Bottom <= p.Min(q => q.Y) + 1;
        double y = above ? area.Bottom - h : d.Shape == "step" ? area.Y + (area.Height - h) / 2 : area.Y;
        double round = (card ? 12 : 8) * d.LaidSize;
        var box = new Rect(x, y, w, h);
        dc.DrawRoundedRectangle(ink.Back, new Pen(Ink.Frozen(Color.FromArgb(70, 128, 128, 128)), 1), box, round, round);
        if (bar > 0) dc.DrawRoundedRectangle(Ink.Frozen(d.Color.Value), null, new Rect(x + 5 * d.LaidSize, y + down, bar, Math.Max(1, h - 2 * down)), bar / 2, bar / 2);
        dc.DrawText(text, new Point(x + across + bar, y + down));
    }
}

// The little markdown an answer card uses: headings, lists, **bold**,
// *italic* and `code`. Anything else shows as it was written.
static class Markdown {
    public struct Span { public int Start, Length; public char Kind; }  // h heading, b bold, i italic, c code

    public static string Read(string markdown, List<Span> spans) {
        var text = new StringBuilder();
        bool first = true;
        foreach (string raw in (markdown ?? "").Replace("\r", "").Split('\n')) {
            if (!first) text.Append('\n');
            first = false;
            string line = raw.TrimEnd();
            string trimmed = line.TrimStart();
            int marks = trimmed.TakeWhile(c => c == '#').Count();
            int start = text.Length;
            if (marks > 0 && marks <= 6 && trimmed.Length > marks && trimmed[marks] == ' ') {
                Inline(trimmed.Substring(marks + 1).Trim(), text, spans);
                spans.Add(new Span { Start = start, Length = text.Length - start, Kind = 'h' });
                continue;
            }
            if (trimmed.StartsWith("- ") || trimmed.StartsWith("* ")) {
                text.Append(' ', line.Length - trimmed.Length).Append("•  ");
                Inline(trimmed.Substring(2), text, spans);
            } else Inline(line, text, spans);
        }
        return text.ToString();
    }

    static void Inline(string line, StringBuilder text, List<Span> spans) {
        int i = 0;
        while (i < line.Length) {
            string mark = line[i] == '`' ? "`" : string.CompareOrdinal(line, i, "**", 0, 2) == 0 ? "**" : line[i] == '*' ? "*" : null;
            int inside = mark == null ? 0 : i + mark.Length;
            int end = mark == null || inside >= line.Length || (mark != "`" && line[inside] == ' ') ? -1 : line.IndexOf(mark, inside, StringComparison.Ordinal);
            if (end <= inside) { text.Append(line[i++]); continue; }  // not a pair: the character itself
            int start = text.Length;
            text.Append(line, inside, end - inside);
            spans.Add(new Span { Start = start, Length = end - inside, Kind = mark == "`" ? 'c' : mark == "*" ? 'i' : 'b' });
            i = end + mark.Length;
        }
    }

    public static FormattedText Lay(string markdown, Ink ink, double size, double dip) {
        var spans = new List<Span>();
        string text = Read(markdown, spans);
        var laid = new FormattedText(text, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, new Typeface("Segoe UI"), size, ink.Text, dip);
        foreach (var s in spans.Where(s => s.Length > 0)) {
            if (s.Kind == 'h') laid.SetFontSize(size * 1.18, s.Start, s.Length);
            if (s.Kind == 'h' || s.Kind == 'b') laid.SetFontWeight(FontWeights.SemiBold, s.Start, s.Length);
            if (s.Kind == 'i') laid.SetFontStyle(FontStyles.Italic, s.Start, s.Length);
            if (s.Kind == 'c') laid.SetFontFamily("Cascadia Mono, Consolas", s.Start, s.Length);
        }
        return laid;
    }
}
