using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

// Everything Glidepath shows on the screen itself: its cursor, what it says
// next to it, and its drawings. Clicks go through it and it stays out of the
// pictures the AI gets.
sealed class Companion : Window {
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr window, int index, int value);
    [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr window, uint affinity);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    // After a request ends, drawings stay this long at most (Esc clears them at once).
    public const double Linger = 90;
    static readonly Brush Accent = Ink.Frozen(Color.FromRgb(17, 17, 17));
    readonly Stopwatch time = Stopwatch.StartNew();
    readonly Geometry drop = Geometry.Parse("M0,0 L17,4 C30,9 24,28 11,23 Q6,22 4,15 Z");
    readonly Point[] trail = new Point[12];
    readonly DrawingBoard board = new DrawingBoard();
    Ink ink = new Ink(Look.DefaultText, Look.DefaultBack, 1);
    Point position, target;
    Point activation;
    double activatedAt = double.NegativeInfinity;
    Vector speed;
    double last, changed, dismiss = double.PositiveInfinity, over = double.PositiveInfinity;
    string status = "Working", message = "";
    public double Level { get; set; }
    public int Flights { get; private set; }
    public int AnimatedFrames { get; private set; }
    public DrawingBoard Board { get { return board; } }

    public Companion() {
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.NoResize;
        AllowsTransparency = Topmost = true;
        ShowInTaskbar = ShowActivated = Focusable = IsHitTestVisible = false;
        Background = Brushes.Transparent;
        Left = SystemParameters.VirtualScreenLeft;
        Top = SystemParameters.VirtualScreenTop;
        Width = SystemParameters.VirtualScreenWidth;
        Height = SystemParameters.VirtualScreenHeight;
        position = target = new Point(SystemParameters.WorkArea.Right - Left - 180, 100 - Top);
        SourceInitialized += delegate {
            var hwnd = new WindowInteropHelper(this).Handle;
            SetWindowLong(hwnd, -20, GetWindowLong(hwnd, -20) | 0x080000a0);
            SetWindowDisplayAffinity(hwnd, 0x11);
        };
        Closed += delegate { CompositionTarget.Rendering -= Animate; };
    }

    public void Start() {
        if (IsVisible) return;
        Show();
        last = time.Elapsed.TotalSeconds;
        CompositionTarget.Rendering += Animate;
    }

    // The user's colours and text size, also in the middle of a request.
    public void Wear(Settings settings) {
        ink = new Ink(settings.TextColor, settings.BackColor, settings.TextSize);
    }

    public void Fly(double x, double y) {
        target = PointFromScreen(new Point(x, y));
        Flights++;
    }

    public void MarkActivation() {
        activation = target;
        activatedAt = time.Elapsed.TotalSeconds;
    }

    // A drawing, or a change to the ones that are up. Returns what was added.
    public Drawing Draw(IDictionary<string,object> change) {
        return board.Apply(change, time.Elapsed.TotalSeconds);
    }

    public void Wipe() { board.Clear(); }

    // How long a finished message stays: long enough to read it.
    public static double ReadingTime(string text) {
        return Math.Min(30, Math.Max(4.5, 1.5 + (text ?? "").Length * 0.055));
    }

    public void Tell(string state, string text, bool complete = false) {
        string next = text ?? "";
        double now = time.Elapsed.TotalSeconds;
        // Speech arrives word by word, and of a long reply only the end: go on
        // writing, do not start again.
        bool goesOn = message.Length > 0 && (next.StartsWith(message, StringComparison.Ordinal) || state == "Speaking" && status == state);
        if (!goesOn) changed = now;
        status = state;
        message = next;
        dismiss = complete ? now + ReadingTime(next) : double.PositiveInfinity;
        over = complete ? now : double.PositiveInfinity;
    }

    void Animate(object sender, EventArgs e) {
        double now = time.Elapsed.TotalSeconds;
        board.Expire(now);
        // During a request the host sees Esc and says what goes; afterwards nobody else does.
        if (now > over && (now > over + Linger || (GetAsyncKeyState(0x1b) & 0x8000) != 0)) board.Clear();
        if (now > dismiss && board.Count == 0) { Close(); return; }
        double dt = Math.Min(0.04, now - last);
        last = now;
        for (int i = trail.Length - 1; i > 0; i--) trail[i] = trail[i - 1];
        trail[0] = position;
        speed += ((target - position) * 235 - speed * 26) * dt;
        position += speed * dt;
        if (speed.Length > 1) AnimatedFrames++;
        InvalidateVisual();
    }

    protected override void OnRender(DrawingContext dc) {
        base.OnRender(dc);
        board.Render(dc, last, PointFromScreen, ink, VisualTreeHelper.GetDpi(this).PixelsPerDip);
        if (last > dismiss) return;  // only the drawings stay to be read
        double phase = (last - activatedAt) / 1.6;
        if (phase >= 0 && phase < 1) {
            double radius = 14 + 26 * phase;
            dc.PushOpacity(1 - phase);
            dc.DrawEllipse(null, new Pen(Brushes.Black, 6), activation, radius, radius);
            dc.DrawEllipse(null, new Pen(Brushes.SpringGreen, 3), activation, radius, radius);
            dc.Pop();
        }
        var color = status == "Failed" ? Brushes.Crimson : status == "Waiting" ? Brushes.DarkOrange :
            status == "Not confirmed" ? Brushes.Goldenrod : status == "Finished" || status == "Answered" ? Brushes.SeaGreen : Accent;
        for (int i = 1; i < trail.Length; i++) {
            if (trail[i] == new Point() || (trail[i] - position).Length < 3) continue;
            dc.PushOpacity((12 - i) / 20.0);
            dc.DrawEllipse(color, null, trail[i] + new Vector(12,12), 6 - i * .43, 6 - i * .43);
            dc.Pop();
        }
        dc.PushTransform(new TranslateTransform(position.X, position.Y));
        dc.PushTransform(new RotateTransform(Math.Max(-24, Math.Min(24, -speed.X / 70))));
        double breath = 1 + .05 * Math.Sin(last * 5) + Level * .25;
        dc.PushTransform(new ScaleTransform(breath, breath));
        dc.PushOpacity(.17);
        dc.DrawEllipse(color, null, new Point(14,14), 15 + Level * 8, 15 + Level * 8);
        dc.Pop();
        dc.DrawGeometry(color, new Pen(Brushes.White, 1.4), drop);
        string glyph = status == "Finished" || status == "Answered" ? "✓" : status == "Failed" ? "!" : status == "Waiting" ? "Ⅱ" :
            status == "Not confirmed" ? "?" : "•";
        dc.DrawText(Text(glyph, Brushes.White, 12), new Point(10,6));
        dc.Pop(); dc.Pop(); dc.Pop();
        Bubble(dc);
    }

    FormattedText Text(string value, Brush color, double size) {
        return new FormattedText(value, System.Globalization.CultureInfo.CurrentCulture,
            FlowDirection.LeftToRight, new Typeface("Segoe UI Semibold"), size, color,
            VisualTreeHelper.GetDpi(this).PixelsPerDip);
    }

    void Bubble(DrawingContext dc) {
        string value = message.Length == 0 ? status : message;
        int count = Math.Min(value.Length, (int)((last - changed) * Math.Max(46, value.Length / .9)) + 1);
        if (status == "Listening") count = value.Length;
        if (count <= 0) return;
        double s = ink.Size;
        var label = Text(value.Substring(0, count), ink.Text, 13 * s);
        label.MaxTextWidth = 320 * s;
        label.MaxTextHeight = 210 * s;
        label.Trimming = TextTrimming.CharacterEllipsis;
        double w = label.Width + 24 * s, h = label.Height + 14 * s;
        var screen = System.Windows.Forms.Screen.FromPoint(new System.Drawing.Point(
            (int)PointToScreen(position).X, (int)PointToScreen(position).Y)).WorkingArea;
        var a = PointFromScreen(new Point(screen.Left, screen.Top));
        var b = PointFromScreen(new Point(screen.Right, screen.Bottom));
        double x = Math.Max(a.X + 5, Math.Min(position.X + 31, b.X - w - 6));
        double y = position.Y + 34 + h < b.Y ? position.Y + 34 : Math.Max(a.Y + 5, position.Y - h - 9);
        dc.DrawRoundedRectangle(ink.Back, null, new Rect(x,y,w,h), 13 * s, 13 * s);
        dc.DrawText(label, new Point(x + 12 * s, y + 6 * s));
    }
}
