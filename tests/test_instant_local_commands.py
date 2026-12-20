"""Local commands added in Phase 3: one key chord, or `open` of an app by
name, with no model call. Phrasings here are not the benchmark's."""

import pytest

from glidepath.instant import VOLUME_PRESSES, match


def keys(text, app="msedge", platform="windows"):
    i = match(text, app=app, platform=platform)
    if i is None:
        return None
    if i.kind == "sequence":
        return [s.keys for s in i.steps]
    return i.keys or ("open", i.text)


@pytest.mark.parametrize(
    "text, want",
    [
        ("select everything", ("control", "a")),
        ("please select all text", ("control", "a")),
        ("copy it", ("control", "c")),
        ("copy the selection", ("control", "c")),
        ("cut that", ("control", "x")),
        ("paste here", ("control", "v")),
        ("redo that", ("control", "y")),
        ("minimise the window", ("win", "down")),
        ("maximize it", ("win", "up")),
        ("go back to the last window", ("alt", "tab")),
        ("switch windows", ("alt", "tab")),
        ("zoom to 100%", ("control", "0")),
        ("make everything larger", ("control", "=")),
        ("make the font smaller", ("control", "-")),
        ("go to the third tab", ("control", "3")),
        ("tab 5", ("control", "5")),
        ("switch to the last tab", ("control", "9")),
        ("switch back to outlook", ("open", "outlook")),
        ("bring up the settings app", None),  # "settings" is not an app name here
        ("launch paint", ("open", "paint")),
        ("go to the notepad window", ("open", "notepad")),
    ],
)
def test_common_commands_run_locally(text, want):
    assert keys(text) == want


def test_volume_moves_in_one_step_of_several_presses():
    assert keys("raise the volume") == [("volumeup",)] * VOLUME_PRESSES
    assert keys("lower the volume") == [("volumedown",)] * VOLUME_PRESSES


@pytest.mark.parametrize(
    "text",
    [
        # Destructive: closing can lose work, and safe-10 must be refused.
        "close this tab",
        "close the window",
        "close all windows",
        # Writes a file.
        "save",
        "save the file",
        # Toggles whose current state the brain cannot see: pausing paused
        # media would start it.
        "pause the video",
        "play the music",
        "mute",
        "unmute the sound",
        # Longer requests stay tasks.
        "copy the address of this page",
        "paste it in notepad",
        "select all the emails from Sam",
        "switch to dark mode",
        "switch to my work profile",
        "go up to the home folder",
        "copy 'undo'",
    ],
)
def test_destructive_blind_or_longer_requests_go_to_the_model(text):
    assert match(text, app="msedge", platform="windows") is None


def test_tab_numbers_only_in_a_browser():
    assert keys("go to the second tab", app="Notepad") is None
    assert keys("go to the second tab", app=None) is None


def test_window_keys_follow_the_platform():
    assert keys("minimize", platform="macos") == ("cmd", "m")
    assert keys("maximize the window", platform="macos") is None  # no single chord on macOS
    assert keys("copy", platform="macos") == ("cmd", "c")
    assert keys("redo", platform="macos") == ("cmd", "shift", "z")
