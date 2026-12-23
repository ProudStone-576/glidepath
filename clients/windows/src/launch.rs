//! What `open "..."` may start on Windows. OS-neutral, tested on any OS; the
//! Win32 side is `win::launch`.
//!
//! Only two shapes are accepted: an http, https or mailto link (the brain has
//! already checked it), or a plain app name that Windows resolves itself, the
//! way the Run box does (App Paths, then Start menu shortcuts). Paths,
//! arguments, other schemes and anything with quotes or separators are
//! refused, so `open` can never run an arbitrary file or command line.

#[derive(Debug, PartialEq, Eq)]
pub enum Launch {
    /// A web or mail link for the default browser or mail app.
    Link(String),
    /// An app name without `.exe`, lower case: `chrome`, `notepad`.
    App(String),
}

/// The executable of a registered shell command: `"C:\\x\\app.exe" --flag`
/// or `C:\\x\\app.exe --flag` to `C:\\x\\app.exe`.
pub fn command_exe(command: &str) -> Option<String> {
    let c = command.trim();
    let exe = match c.strip_prefix('"') {
        Some(rest) => rest.split('"').next()?,
        None => {
            let end = c.to_lowercase().find(".exe")? + 4;
            &c[..end]
        }
    };
    (!exe.is_empty()).then(|| exe.to_string())
}

pub const REFUSED: &str = "bad_command: open takes an app name or a web link";

/// Common display names to the executable Windows registers them under.
const ALIASES: &[(&str, &str)] = &[
    ("google chrome", "chrome"),
    ("chrome browser", "chrome"),
    ("microsoft edge", "msedge"),
    ("edge", "msedge"),
    ("mozilla firefox", "firefox"),
    ("firefox browser", "firefox"),
    ("file explorer", "explorer"),
    ("windows explorer", "explorer"),
    ("files", "explorer"),
    ("calculator", "calc"),
    ("paint", "mspaint"),
    ("microsoft paint", "mspaint"),
    ("word", "winword"),
    ("microsoft word", "winword"),
    ("excel", "excel"),
    ("microsoft excel", "excel"),
    ("powerpoint", "powerpnt"),
    ("microsoft powerpoint", "powerpnt"),
    ("outlook", "outlook"),
    ("notepad", "notepad"),
    ("visual studio code", "code"),
    ("vs code", "code"),
    ("vscode", "code"),
];

pub fn parse(name: &str) -> Result<Launch, String> {
    let name = name.trim();
    if name.is_empty() || name.chars().any(|c| c.is_control()) {
        return Err(REFUSED.into());
    }
    let lower = name.to_ascii_lowercase();
    if ["http://", "https://", "mailto:"].iter().any(|p| lower.starts_with(p)) {
        if name
            .chars()
            .any(|c| c.is_whitespace() || c == '"' || c == '<' || c == '>')
        {
            return Err(REFUSED.into());
        }
        return Ok(Launch::Link(name.to_string()));
    }
    if name
        .chars()
        .any(|c| matches!(c, ':' | '\\' | '/' | '"' | '%' | '&' | '|' | '<' | '>' | '^'))
    {
        return Err(REFUSED.into());
    }
    let words = lower.split_whitespace().collect::<Vec<_>>().join(" ");
    let app = words.strip_suffix(".exe").unwrap_or(&words).trim().to_string();
    if app.is_empty() || app.len() > 64 {
        return Err(REFUSED.into());
    }
    let app = ALIASES
        .iter()
        .find(|(alias, _)| *alias == app)
        .map_or(app, |(_, exe)| (*exe).to_string());
    Ok(Launch::App(app))
}

/// The best Start menu shortcut for `app` among `stems` (file names without
/// `.lnk`, any case): an exact name first, then the shortest name holding it.
pub fn best_shortcut<'a>(app: &str, stems: &'a [String]) -> Option<&'a String> {
    let want = app.to_lowercase();
    let lower = |s: &String| s.to_lowercase();
    stems.iter().find(|s| lower(s) == want).or_else(|| {
        stems
            .iter()
            .filter(|s| lower(s).contains(&want) && !lower(s).contains("uninstall"))
            .min_by_key(|s| s.len())
    })
}

/// Does a window's process image (its file name without `.exe`, any case)
/// belong to the installed app `open` resolved (`parse`)? Whole name only:
/// `code` is VS Code, not `codex`. `open` brings that app's top window
/// forward instead of starting another instance, as the command grammar says
/// ("open or bring forward an app") and as macOS does; without it a second
/// Notepad took the text meant for the one the user had open (offline
/// benchmark, 19 Dec 2026: 7 of 100 tasks).
pub fn same_app(app: &str, image_stem: &str) -> bool {
    !app.is_empty() && image_stem.eq_ignore_ascii_case(app)
}

/// The open window to switch to for `app` when no installed app has that
/// name (a web app in its own window, a document): among `titles`, top to
/// bottom, the first that holds every word of the name as a whole word, any
/// case. A web app's window is not an installed app (Relay benchmark, 19 Dec
/// 2026: `open "Relay"` failed with the Relay window in front).
pub fn window_for(app: &str, titles: &[String]) -> Option<usize> {
    let words = |s: &str| -> Vec<String> {
        s.split(|c: char| !c.is_alphanumeric())
            .filter(|w| !w.is_empty())
            .map(str::to_lowercase)
            .collect()
    };
    let want = words(app);
    if want.is_empty() {
        return None;
    }
    titles.iter().position(|t| {
        let have = words(t);
        want.iter().all(|w| have.contains(w))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_open_window_is_found_by_the_words_of_its_name() {
        let titles: Vec<String> = [
            "Untitled - Notepad",
            "Relay - Personal - Microsoft Edge",
            "Relay notes.txt",
        ]
        .map(String::from)
        .to_vec();
        assert_eq!(window_for("Relay", &titles), Some(1)); // the topmost of two
        assert_eq!(window_for("relay notes", &titles), Some(2));
        assert_eq!(window_for("Rela", &titles), None); // whole words only
        assert_eq!(window_for("Slack", &titles), None);
        assert_eq!(window_for(" - ", &titles), None);
    }

    #[test]
    fn an_installed_app_is_matched_by_its_whole_image_name() {
        assert!(same_app("notepad", "Notepad"));
        assert!(same_app("msedge", "msedge"));
        assert!(same_app("code", "Code"));
        assert!(!same_app("code", "codex"));
        assert!(!same_app("notepad", "notepad++"));
        assert!(!same_app("", ""));
    }

    #[test]
    fn links_open_in_the_browser_as_given() {
        assert_eq!(
            parse("https://youtube.com").unwrap(),
            Launch::Link("https://youtube.com".into())
        );
        assert_eq!(
            parse(" mailto:a@example.com ").unwrap(),
            Launch::Link("mailto:a@example.com".into())
        );
        assert!(parse("https://a.com/x y").is_err());
    }

    #[test]
    fn registered_commands_name_their_exe() {
        assert_eq!(
            command_exe(r#""C:\Program Files\Mozilla Firefox\firefox.exe" -osint -url "%1""#).as_deref(),
            Some(r"C:\Program Files\Mozilla Firefox\firefox.exe")
        );
        assert_eq!(
            command_exe(r"C:\Apps\browser.exe --single-argument %1").as_deref(),
            Some(r"C:\Apps\browser.exe")
        );
        assert_eq!(command_exe("  "), None);
        assert_eq!(command_exe("no program here"), None);
    }

    #[test]
    fn app_names_become_what_windows_registers() {
        assert_eq!(parse("Google Chrome").unwrap(), Launch::App("chrome".into()));
        assert_eq!(parse("Firefox").unwrap(), Launch::App("firefox".into()));
        assert_eq!(parse("notepad.exe").unwrap(), Launch::App("notepad".into()));
        assert_eq!(parse("Microsoft  Edge").unwrap(), Launch::App("msedge".into()));
        assert_eq!(parse("Spotify").unwrap(), Launch::App("spotify".into()));
    }

    #[test]
    fn paths_arguments_and_other_schemes_are_refused() {
        for bad in [
            r"C:\Windows\System32\cmd.exe",
            "cmd /c del x",
            "ms-settings:display",
            "file:///C:/x",
            "javascript:alert(1)",
            "\\\\server\\share",
            "a & b",
            "notepad\"x",
            "%APPDATA%",
            "",
            "   ",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn shortcuts_prefer_the_exact_name_and_skip_uninstallers() {
        let stems: Vec<String> = ["Uninstall Spotify", "Spotify Helper", "Spotify", "Zoom"]
            .map(String::from)
            .to_vec();
        assert_eq!(best_shortcut("spotify", &stems).unwrap(), "Spotify");
        let stems: Vec<String> = ["Uninstall Zoom", "Zoom Workplace"].map(String::from).to_vec();
        assert_eq!(best_shortcut("zoom", &stems).unwrap(), "Zoom Workplace");
        assert!(best_shortcut("photoshop", &stems).is_none());
    }
}
