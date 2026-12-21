using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

sealed class Companion : Window {
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr window, int index, int value);
    [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr window, uint affinity);
    static readonly Brush Accent = Frozen(Color.FromRgb(17, 17, 17));
    readonly Stopwatch time = Stopwatch.StartNew();
    readonly Geometry drop = Geometry.Parse("M0,0 L17,4 C30,9 24,28 11,23 Q6,22 4,15 Z");
    readonly Point[] trail = new Point[12];
    Point position, target;
    Point activation;
    double activatedAt = double.NegativeInfinity;
    Vector speed;
    double last, changed, dismiss = double.PositiveInfinity;
    string status = "Working", message = "";
    public double Level { get; set; }
    public int Flights { get; private set; }
    public int AnimatedFrames { get; private set; }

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

    public void Fly(double x, double y) {
        target = PointFromScreen(new Point(x, y));
        Flights++;
    }

    public void MarkActivation() {
        activation = target;
        activatedAt = time.Elapsed.TotalSeconds;
    }

    public void Tell(string state, string text, bool complete = false) {
        status = state;
        message = text ?? "";
        changed = time.Elapsed.TotalSeconds;
        dismiss = complete ? changed + 4.5 : double.PositiveInfinity;
    }

    void Animate(object sender, EventArgs e) {
        double now = time.Elapsed.TotalSeconds;
        if (now > dismiss) { Close(); return; }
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
        double phase = (last - activatedAt) / 1.6;
        if (phase >= 0 && phase < 1) {
            double radius = 14 + 26 * phase;
            dc.PushOpacity(1 - phase);
            dc.DrawEllipse(null, new Pen(Brushes.Black, 6), activation, radius, radius);
            dc.DrawEllipse(null, new Pen(Brushes.SpringGreen, 3), activation, radius, radius);
            dc.Pop();
        }
        var color = status == "Failed" ? Brushes.Crimson : status == "Waiting" ? Brushes.DarkOrange :
            status == "Not confirmed" ? Brushes.Goldenrod : status == "Finished" ? Brushes.SeaGreen : Accent;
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
        string glyph = status == "Finished" ? "✓" : status == "Failed" ? "!" : status == "Waiting" ? "Ⅱ" :
            status == "Not confirmed" ? "?" : "•";
        dc.DrawText(Text(glyph, Brushes.White, 12), new Point(10,6));
        dc.Pop(); dc.Pop(); dc.Pop();
        Bubble(dc);
    }

    static Brush Frozen(Color color) {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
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
        var label = Text(value.Substring(0, count), Brushes.White, 13);
        label.MaxTextWidth = 280;
        label.MaxTextHeight = 88;
        label.Trimming = TextTrimming.CharacterEllipsis;
        double w = label.Width + 24, h = label.Height + 14;
        var screen = System.Windows.Forms.Screen.FromPoint(new System.Drawing.Point(
            (int)PointToScreen(position).X, (int)PointToScreen(position).Y)).WorkingArea;
        var a = PointFromScreen(new Point(screen.Left, screen.Top));
        var b = PointFromScreen(new Point(screen.Right, screen.Bottom));
        double x = Math.Max(a.X + 5, Math.Min(position.X + 31, b.X - w - 6));
        double y = position.Y + 34 + h < b.Y ? position.Y + 34 : position.Y - h - 9;
        dc.DrawRoundedRectangle(new SolidColorBrush(Color.FromArgb(239,31,33,40)), null,
            new Rect(x,y,w,h), 13,13);
        dc.DrawText(label, new Point(x+12,y+6));
    }
}
