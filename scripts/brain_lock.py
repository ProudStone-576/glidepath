"""The Windows brain's hash lock (scripts/brain-lock-windows.txt).

    python scripts/brain_lock.py check-lock                  the lock matches pyproject.toml (build-msi.ps1)
    python scripts/brain_lock.py check-report --report FILE  pip installed exact pins only (build-msi.ps1)
    python scripts/brain_lock.py lock                        regenerate the lock (needs uv)

The brain's dependencies are the exact pins in pyproject.toml for Windows and
the embeddable Python's minor version, installed with --require-hashes
--no-deps from PyPI only. The build fails when the lock and the pins differ.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "scripts" / "brain-lock-windows.txt"
PY_MINOR = "3.13"
PLATFORM = "win32"
UV_PLATFORM = "x86_64-pc-windows-msvc"
PROJECT = "glidepath"

_OPS = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
}


def log(msg: str) -> None:
    print(f"brain-lock: {msg}", flush=True)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _for_platform(dep: str, platform: str, py_minor: str) -> bool:
    """Whether a dependency applies on sys.platform `platform` with Python
    `py_minor`. Understood: `sys_platform == / != '...'` and
    `python_version <op> 'X.Y'` clauses joined by `and`; any other marker stops
    the build rather than guess."""
    if ";" not in dep:
        return True
    ok = True
    for clause in re.split(r"\s+and\s+", dep.split(";", 1)[1].strip()):
        m = re.fullmatch(r"(sys_platform|python_version)\s*(==|!=|>=|<=|>|<)\s*['\"]([A-Za-z0-9.]+)['\"]", clause)
        if not m or (m.group(1) == "sys_platform" and m.group(2) not in ("==", "!=")):
            raise SystemExit(f"error: unsupported marker in dependency {dep!r}")
        key, op, value = m.groups()
        if key == "sys_platform":
            ok &= _OPS[op](platform, value)
        else:
            ok &= _OPS[op](tuple(map(int, py_minor.split("."))), tuple(map(int, value.split("."))))
    return ok


def pinned(pyproject: Path, build: bool = False, platform: str = PLATFORM, py_minor: str = PY_MINOR) -> dict[str, str]:
    """Exact pins (name -> version) of the brain's runtime dependencies, or with
    build=True of its build backend, that apply on `platform` and `py_minor`."""
    import tomllib

    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["build-system"]["requires"] if build else data["project"]["dependencies"]
    out = {}
    for d in deps:
        if not _for_platform(d, platform, py_minor):
            continue
        spec = d.split(";")[0].strip()
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.+\-]+)", spec)
        if not m:
            raise SystemExit(f"error: dependency {spec!r} is not pinned to an exact version")
        out[_norm(m.group(1))] = m.group(2)
    return out


def pins(root: Path = ROOT) -> dict[str, str]:
    pyproject = root / "pyproject.toml"
    return pinned(pyproject) | pinned(pyproject, build=True)


def parse_lock(text: str) -> dict[str, tuple[str, list[str]]]:
    """A pip hash lock (`name==version \\` then `--hash=sha256:...` lines):
    name -> (version, sha256 hashes)."""
    out: dict[str, tuple[str, list[str]]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().rstrip("\\").strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.+\-]+)", line)
        if m:
            current = _norm(m.group(1))
            out[current] = (m.group(2), [])
            continue
        h = re.fullmatch(r"--hash=sha256:([0-9a-f]{64})", line)
        if h and current:
            out[current][1].append(h.group(1))
            continue
        raise SystemExit(f"error: unexpected line in {LOCK.name}: {raw!r}")
    return out


def check_lock(lock: dict[str, tuple[str, list[str]]], want: dict[str, str], name: str = LOCK.name) -> None:
    """The lock holds exactly the pins (same versions), each with a hash."""
    problems = [
        f"{n}: lock {lock[n][0] if n in lock else 'missing'}, pinned {v}"
        for n, v in want.items()
        if lock.get(n, ("",))[0] != v
    ]
    problems += [f"{n}: in the lock but not pinned" for n in lock if n not in want]
    problems += [f"{n}: no sha256 hash" for n, (_, hashes) in lock.items() if not hashes]
    if problems:
        raise SystemExit(
            f"error: {name} does not match pyproject.toml (run: python scripts/brain_lock.py lock): "
            + "; ".join(problems)
        )


def check_target_lock(root: Path = ROOT) -> dict[str, str]:
    want = pins(root)
    lock_file = root / LOCK.relative_to(ROOT)
    check_lock(parse_lock(lock_file.read_text(encoding="utf-8")), want, lock_file.name)
    return want


def write_lock(root: Path = ROOT) -> None:
    """Regenerate the lock from pyproject.toml's exact pins with uv (hashes from
    PyPI only, no config files, no resolution of extra dependencies)."""
    want = pins(root)
    lock_file = root / LOCK.relative_to(ROOT)
    work = root / "build" / "lock"
    work.mkdir(parents=True, exist_ok=True)
    req = work / "in-windows.txt"
    req.write_text("".join(f"{n}=={v}\n" for n, v in sorted(want.items())), encoding="utf-8")
    env = dict(os.environ, UV_CONFIG_FILE=os.devnull, UV_NO_CONFIG="1")
    subprocess.run(
        [
            "uv",
            "pip",
            "compile",
            str(req),
            "--generate-hashes",
            "--no-deps",
            "--python-version",
            PY_MINOR,
            "--python-platform",
            UV_PLATFORM,
            "--index-url",
            "https://pypi.org/simple",
            "--no-header",
            "--no-annotate",
            "--quiet",
            "-o",
            str(lock_file),
        ],
        check=True,
        env=env,
    )
    check_lock(parse_lock(lock_file.read_text(encoding="utf-8")), want, lock_file.name)
    log(f"wrote {lock_file.relative_to(root)} ({len(want)} packages with hashes)")


def check_report(report: dict, want: dict[str, str], project: str = PROJECT) -> list[dict]:
    """Every distribution pip installed must be an exact pin (or the brain
    itself). Returns name, version and archive hash of each."""
    rows, bad = [], []
    for item in report.get("install", []):
        meta = item["metadata"]
        name, version = _norm(meta["name"]), meta["version"]
        if name == project:
            continue
        if want.get(name) != version:
            bad.append(f"{name}=={version} (pinned: {want.get(name, 'not pinned')})")
            continue
        hashes = ((item.get("download_info") or {}).get("archive_info") or {}).get("hashes", {})
        rows.append({"name": name, "version": version, "sha256": hashes.get("sha256", "")})
    if bad:
        raise SystemExit("error: pip resolved packages that are not exact pins in pyproject.toml: " + ", ".join(bad))
    return sorted(rows, key=lambda r: r["name"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lock")
    sub.add_parser("check-lock")
    r = sub.add_parser("check-report")
    r.add_argument("--report", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "lock":
        write_lock()
    elif a.cmd == "check-lock":
        log(f"{LOCK.name} matches pyproject.toml ({len(check_target_lock())} exact pins, each hashed)")
    else:
        rows = check_report(json.loads(a.report.read_text(encoding="utf-8")), pins())
        log(f"pip installed {len(rows)} packages, every one an exact pin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
