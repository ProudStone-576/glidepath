"""scripts/sign_update.py writes what the updater accepts, and nothing else does."""

import base64
import importlib.util
import json
from pathlib import Path

import pytest

from glidepath.update import UpdateError, parse_manifest, verify_signature

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sign_update.py"
spec = importlib.util.spec_from_file_location("sign_update", SCRIPT)
sign_update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sign_update)


def test_signed_release_verifies_with_the_printed_public_key(tmp_path, capsys):
    key_path = tmp_path / "keys" / "update.pem"
    assert sign_update.main(["new-key", str(key_path)]) == 0
    public = base64.b64decode(json.loads(capsys.readouterr().out)["ed25519"])
    msi = tmp_path / "Glidepath-windows-x64.msi"
    msi.write_bytes(b"installer bytes")

    args = [
        "sign",
        "--key",
        str(key_path),
        "--version",
        "1.2.3",
        "--asset",
        f"windows-x64={msi}",
        "--out",
        str(tmp_path / "out"),
    ]
    assert sign_update.main(args) == 0
    raw = (tmp_path / "out" / "glidepath-update.json").read_bytes()
    sig = (tmp_path / "out" / "glidepath-update.json.sig").read_bytes()

    verify_signature(raw, sig, [public])
    m = parse_manifest(raw)
    assert m.tag == "v1.2.3"
    assert m.assets["windows-x64"].size == len(b"installer bytes")
    with pytest.raises(UpdateError):
        verify_signature(raw.replace(b"1.2.3", b"1.2.4"), sig, [public])


def test_never_overwrites_a_key(tmp_path):
    key_path = tmp_path / "update.pem"
    key_path.write_text("keep me")
    with pytest.raises(SystemExit):
        sign_update.main(["new-key", str(key_path)])
    assert key_path.read_text() == "keep me"


def test_unknown_platform_is_refused(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"x")
    with pytest.raises(SystemExit):
        sign_update.manifest("1.0.0", {"amiga": f}, None)
