using System;
using System.Diagnostics;
using System.Drawing;
using System.Windows.Forms;

// An interactive test target. A UI Automation invocation raises Click without MouseDown.
static class ButtonWindow {
    [STAThread]
    static void Main() {
        Application.EnableVisualStyles();
        using (var window = new Form {
            Text = "Glidepath input test", FormBorderStyle = FormBorderStyle.None,
            StartPosition = FormStartPosition.CenterScreen, ClientSize = new Size(520, 250),
            TopMost = true, BackColor = Color.FromArgb(25, 32, 48), ForeColor = Color.White,
            Font = new Font("Segoe UI", 13), Padding = new Padding(28)
        })
        using (var timer = new Timer { Interval = 150000 }) {
            var title = new Label { Text = "Waiting for Glidepath", Dock = DockStyle.Top,
                Height = 60, TextAlign = ContentAlignment.MiddleCenter };
            var hint = new Label { Text = "Please leave the mouse still. Esc closes this test.",
                Dock = DockStyle.Bottom, Height = 60, TextAlign = ContentAlignment.MiddleCenter };
            var button = new Button { Text = "Press me", Dock = DockStyle.Fill,
                BackColor = Color.White, ForeColor = Color.Black, FlatStyle = FlatStyle.Flat };
            window.Controls.AddRange(new Control[] { button, title, hint });
            bool mouseDown = false;
            button.MouseDown += (s, e) => mouseDown = e.Button == MouseButtons.Left;
            button.Click += delegate {
                window.BackColor = Color.FromArgb(14, 103, 73);
                title.Text = mouseDown ? "Mouse click received" : "Accessibility action received";
                button.Text = "Pressed";
                button.Enabled = false;
                hint.Text = "Press Esc to close this result.";
                timer.Stop();
                timer.Interval = 20000;
                timer.Start();
                window.Refresh();
                Console.Out.WriteLine(mouseDown ? "mouse" : "invoke");
            };
            window.KeyPreview = true;
            window.KeyDown += (s, e) => { if (e.KeyCode == Keys.Escape) window.Close(); };
            timer.Tick += delegate { window.Close(); };
            window.Shown += async delegate {
                timer.Start();
                window.Refresh();
                Console.Out.WriteLine("ready pid=" + Process.GetCurrentProcess().Id);
                string phase = Environment.GetEnvironmentVariable("GLIDEPATH_TEST_MODE");
                title.Text = phase == "drive" ? "Take over · waiting for permission" : "One app · connecting";
                await ReadStatus(title);
            };
            Application.Run(window);
        }
    }

    static async System.Threading.Tasks.Task ReadStatus(Label title) {
        string status = await System.Threading.Tasks.Task.Run(() => Console.ReadLine());
        if (!title.IsDisposed && status != null && title.Text.Contains("·")) title.Text = status;
    }
}
