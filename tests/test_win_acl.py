"""The Windows check behind trusting the Codex CLI: who may replace a file."""

import os
import subprocess
import sys

import pytest

from glidepath.providers import _win_acl, chatgpt

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows security descriptors")


@windows
def test_system_folders_are_safe_and_shared_ones_are_not():
    root = os.environ.get("SystemRoot", r"C:\Windows")
    assert _win_acl.safe(os.path.join(root, "System32"))
    assert not _win_acl.safe(os.environ["PUBLIC"])  # every account may add files there


@windows
def test_a_file_only_this_user_can_write_is_safe_until_everyone_may_write(tmp_path):
    f = tmp_path / "codex.exe"
    f.write_bytes(b"MZ")
    subprocess.run(
        ["icacls", str(f), "/inheritance:r", "/grant:r", f"*{_win_acl.current_user_sid()}:F"],
        check=True,
        capture_output=True,
    )
    acl = subprocess.run(["icacls", str(f)], check=True, capture_output=True, text=True).stdout
    assert _win_acl.safe(f), acl
    subprocess.run(["icacls", str(f), "/grant", "*S-1-1-0:M"], check=True, capture_output=True)  # Everyone: modify
    assert not _win_acl.safe(f)
    subprocess.run(
        ["icacls", str(f), "/remove:g", "*S-1-1-0", "/grant", "*S-1-1-0:RX"], check=True, capture_output=True
    )
    assert _win_acl.safe(f), "read and execute for others is fine"


@windows
def test_rights_of_the_owner_are_the_owners(tmp_path):
    """An OWNER RIGHTS entry is for the owner, who is checked: this user's file stays trusted."""
    f = tmp_path / "codex.exe"
    f.write_bytes(b"MZ")
    me = _win_acl.current_user_sid()
    subprocess.run(
        ["icacls", str(f), "/inheritance:r", "/grant:r", f"*{me}:F", "/grant", "*S-1-3-4:F"],
        check=True,
        capture_output=True,
    )
    assert _win_acl.safe(f)


@windows
def test_missing_files_are_never_safe(tmp_path):
    assert not _win_acl.safe(tmp_path / "nope.exe")


@windows
def test_the_provider_can_check_ownership_on_windows():
    assert chatgpt.ownership_issue() is None
    assert chatgpt.CODEX_EXE == "codex.exe"
    env = chatgpt.child_env(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), env=dict(os.environ))
    assert "SystemRoot" in env or "SYSTEMROOT" in env
    assert not any(k.endswith("_API_KEY") for k in env)


def test_other_platforms_never_trust_through_this_module(tmp_path):
    if sys.platform == "win32":
        pytest.skip("POSIX behaviour")
    assert not _win_acl.safe(tmp_path)
