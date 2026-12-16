"""Sign a Glidepath release for the built-in updater (src/glidepath/update.py).

The private key never goes to GitHub: keep it offline, sign on your own
machine, then upload the two files it writes to the release.

    # once: make a key pair, put the printed public key in src/glidepath/update_keys.json
    python scripts/sign_update.py new-key ~/.glidepath/signing/update-ed25519.pem

    # each release
    python scripts/sign_update.py sign --key ~/.glidepath/signing/update-ed25519.pem \\
        --version 0.3.0 --asset windows-x64=dist/Glidepath-windows-x64.msi --out dist
    gh release upload v0.3.0 dist/glidepath-update.json dist/glidepath-update.json.sig
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from glidepath.update import ASSET_KEYS, MANIFEST_NAME, SIGNATURE_NAME, parse_manifest, verify_signature  # noqa: E402

REPO_URL = "https://github.com/ProudStone-576/glidepath"


def public_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def new_key(path: Path) -> str:
    if path.exists():
        raise SystemExit(f"{path} exists; refusing to overwrite a signing key.")
    key = Ed25519PrivateKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(pem)
    return public_b64(key)


def load_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit(f"{path} is not an Ed25519 private key.")
    return key


def manifest(version: str, assets: dict[str, Path], publisher: str | None, published: str | None = None) -> bytes:
    entries = {}
    for platform, file in assets.items():
        if platform not in ASSET_KEYS:
            raise SystemExit(f"Unknown platform {platform!r}; use one of {', '.join(ASSET_KEYS)}.")
        entry = {
            "name": file.name,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "size": file.stat().st_size,
        }
        if "publisher" in ASSET_KEYS[platform]:
            entry["publisher"] = publisher
        if "team_id" in ASSET_KEYS[platform]:
            entry["team_id"] = None
        entries[platform] = entry
    data = {
        "schema": 1,
        "version": version,
        "tag": f"v{version}",
        "published": published or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "notes_url": f"{REPO_URL}/releases/tag/v{version}",
        "assets": entries,
    }
    raw = json.dumps(data, indent=2, sort_keys=True).encode() + b"\n"
    parse_manifest(raw)  # the updater must accept what we sign
    return raw


def sign(key: Ed25519PrivateKey, raw: bytes, out: Path) -> tuple[Path, Path]:
    signature = base64.b64encode(key.sign(raw)) + b"\n"
    verify_signature(raw, signature, [base64.b64decode(public_b64(key))])
    out.mkdir(parents=True, exist_ok=True)
    (out / MANIFEST_NAME).write_bytes(raw)
    (out / SIGNATURE_NAME).write_bytes(signature)
    return out / MANIFEST_NAME, out / SIGNATURE_NAME


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("new-key", help="write a new private key and print its public key")
    k.add_argument("path", type=Path)
    s = sub.add_parser("sign", help="write glidepath-update.json and its signature")
    s.add_argument("--key", type=Path, required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--asset", action="append", required=True, metavar="PLATFORM=FILE")
    s.add_argument("--publisher", help="Authenticode publisher of the Windows installer, if signed")
    s.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "new-key":
        print(json.dumps({"id": datetime.date.today().strftime("%Y-%m"), "ed25519": new_key(args.path.expanduser())}))
        return 0
    assets = {}
    for item in args.asset:
        platform, _, file = item.partition("=")
        assets[platform] = Path(file)
    files = sign(load_key(args.key.expanduser()), manifest(args.version, assets, args.publisher), args.out)
    for f in files:
        print(f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
