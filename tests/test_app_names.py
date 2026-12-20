import pytest

from glidepath.app_names import image_for, opened_is_front


@pytest.mark.parametrize(
    "opened, front",
    [
        ("Microsoft Edge", "msedge"),
        ("edge", "msedge.exe"),
        ("Google Chrome", "chrome"),
        ("File Explorer", "explorer"),
        ("Downloads", "explorer"),
        ("Calculator", "CalculatorApp"),
        ("Visual Studio Code", "Code"),
        ("Notepad", "Notepad"),
        ("winword", "WINWORD"),
    ],
)
def test_what_open_starts_on_windows_counts_as_in_front(opened, front):
    assert opened_is_front(opened, front)


@pytest.mark.parametrize(
    "opened, front",
    [
        ("Microsoft Edge", "chrome"),
        ("Downloads", "msedge"),
        ("Notepad", "notepad++"),
        ("", "msedge"),
        ("Notepad", ""),
    ],
)
def test_another_app_in_front_does_not(opened, front):
    assert not opened_is_front(opened, front)


def test_image_names_mirror_the_windows_clients_aliases():
    assert image_for("  Microsoft   Edge ") == "msedge"
    assert image_for("notepad.exe") == "notepad"
    assert image_for("Spotify") == "spotify"
