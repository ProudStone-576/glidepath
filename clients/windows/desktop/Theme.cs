using System.Windows;
using System.Windows.Media;
using Microsoft.Win32;

// Light and dark palettes, switched with Windows' app theme setting.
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
        Set(resources, "Accent", "#2F6BFF");
        Set(resources, "Danger", dark ? "#FF6B81" : "#D92D50");
        Set(resources, "Success", dark ? "#4ADE80" : "#16A34A");
        Set(resources, "Surface", dark ? "#1C1E24" : "#FFFFFF");
        Set(resources, "Card", dark ? "#262932" : "#F2F4F8");
        Set(resources, "Edge", dark ? "#353946" : "#DDE1EA");
        Set(resources, "Ink", dark ? "#ECEEF3" : "#161A23");
        Set(resources, "Muted", dark ? "#9AA2B4" : "#5B6275");
        Set(resources, "Selected", dark ? "#3A3F4D" : "#FFFFFF");
        Set(resources, "AccentSoft", dark ? "#22304F" : "#E8EFFF");
        Set(resources, "AccentInk", dark ? "#9DB9FF" : "#1D4ED8");
    }
}
