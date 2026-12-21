using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Media;
using Microsoft.Win32;

// Black and white palettes, switched with Windows' app theme setting. The only
// colors are the status dot and errors.
static class Theme {
    const string Personalize = @"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";
    const string Apps = "AppsUseLightTheme", SystemUi = "SystemUsesLightTheme";
    static readonly Regex Request = new Regex(
        @"^(?:please )?(?:(?:turn on|enable|activate|switch to|change to|use|set|set windows to|switch windows to|change windows to) )?" +
        @"(?:the )?(?:windows )?(?<style>dark|light) (?:mode|theme)(?: on)?(?: (?:in|on|for) windows(?: 1[01])?)?[.!?]?$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint message, IntPtr wparam, string setting,
        uint flags, uint timeout, out UIntPtr result);

    public static bool? RequestedDark(string text) {
        var match = Request.Match(Regex.Replace(text.Trim(), @"\s+", " "));
        if (!match.Success) return null;
        return match.Groups["style"].Value.Equals("dark", StringComparison.OrdinalIgnoreCase);
    }

    static bool Matches(RegistryKey key, int value) {
        return key != null && Equals(key.GetValue(Apps), value) && Equals(key.GetValue(SystemUi), value);
    }

    public static string SetWindowsMode(bool dark) {
        int value = dark ? 0 : 1;
        string mode = dark ? "Dark mode" : "Light mode";
        using (var key = Registry.CurrentUser.OpenSubKey(Personalize))
            if (Matches(key, value)) return mode + " is already on for Windows and apps.";
        using (var key = Registry.CurrentUser.CreateSubKey(Personalize)) {
            key.SetValue(Apps, value, RegistryValueKind.DWord);
            key.SetValue(SystemUi, value, RegistryValueKind.DWord);
            if (!Matches(key, value)) throw new IOException("Windows did not retain both theme preferences.");
        }
        UIntPtr result;
        SendMessageTimeout(new IntPtr(0xffff), 0x001a, IntPtr.Zero, "ImmersiveColorSet", 2, 100, out result);
        return mode + " is on for Windows and apps. Some apps may need to reopen.";
    }

    public static bool SystemDark() {
        using (var key = Registry.CurrentUser.OpenSubKey(Personalize)) {
            object light = key == null ? null : key.GetValue(Apps);
            return light is int && (int)light == 0;
        }
    }

    static void Set(ResourceDictionary resources, string name, string color) {
        var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(color));
        brush.Freeze();
        resources[name] = brush;
    }

    public static void Apply(ResourceDictionary resources, bool dark) {
        Set(resources, "Accent", dark ? "#FAFAFA" : "#0A0A0A");
        Set(resources, "OnAccent", dark ? "#0A0A0A" : "#FFFFFF");
        Set(resources, "Danger", dark ? "#F87171" : "#DC2626");
        Set(resources, "Success", dark ? "#4ADE80" : "#16A34A");
        Set(resources, "Surface", dark ? "#0A0A0A" : "#FFFFFF");
        Set(resources, "Card", dark ? "#171717" : "#F5F5F5");
        Set(resources, "Edge", dark ? "#2A2A2A" : "#E5E5E5");
        Set(resources, "Ink", dark ? "#FAFAFA" : "#0A0A0A");
        Set(resources, "Muted", dark ? "#A3A3A3" : "#737373");
        Set(resources, "Selected", dark ? "#2A2A2A" : "#FFFFFF");
        Set(resources, "AccentSoft", dark ? "#171717" : "#F5F5F5");
        Set(resources, "AccentInk", dark ? "#FAFAFA" : "#0A0A0A");
    }
}
