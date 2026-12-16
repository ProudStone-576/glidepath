"""~/.glidepath holds the brain's control socket, so it must stay private (0700)."""

import pytest

from glidepath.server import socket_path
from glidepath.tasks import TaskStore


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".glidepath" / "tasks.sqlite").close()
    assert mode(home / ".glidepath") == 0o700


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".glidepath" / "tasks.sqlite").close()
    assert socket_path(8765) == home / ".glidepath" / "control-8765.sock"


def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".glidepath").mkdir(mode=0o755)
    (home / ".glidepath").chmod(0o755)
    socket_path(8765)
    assert mode(home / ".glidepath") == 0o700


@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".glidepath").mkdir()
    (home / ".glidepath").chmod(unsafe)
    with pytest.raises(PermissionError):
        socket_path(8765)
    assert mode(home / ".glidepath") == unsafe
