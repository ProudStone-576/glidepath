using System.Windows;
using System.Windows.Media;
using Microsoft.Win32;

// Black and white palettes, switched with Windows' app theme setting. The only
// colors are the status dot and errors.
static class Theme {
    public static bool SystemDark() {
        using (var key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")) {
            object light = key == null ? null : key.GetValue("AppsUseLightTheme");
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
