"""Install the Overdrive stop guard from the files bundled with this skill. Nothing is downloaded.

    python3 -I <skill folder>/bundle/install.py cursor [--link | --project DIR]
    python3 -I <skill folder>/bundle/install.py claude
    python3 -I <skill folder>/bundle/install.py verify

Every file under ``claude-plugin/`` must hash to its entry in ``PIN.json``, the set of files must match exactly, and
the stop guard must be the pinned release. On any mismatch this exits 1 before writing anything, so an installed hook
stays as it was.

- ``cursor``: copies the verified stop guard to ``~/.overdrive/stop-guard-hook.py`` (atomic replace) and runs its
  ``install cursor`` with the remaining arguments.
- ``claude``: copies the verified plugin to ``~/.overdrive/claude-plugin`` and installs it with
  ``claude plugin marketplace add`` and ``claude plugin install overdrive@overdrive``. Claude Code loads a directory
  plugin in place, so it runs that verified copy, not the skill folder.

The bundle is found next to this file, never from the current directory. Python 3.9+, standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent
PIN_FILE = "PIN.json"
TREE = "claude-plugin"
HOOK = TREE + "/plugins/overdrive/hooks/stop_guard_hook.py"
PLUGIN = "overdrive@overdrive"
SHA = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """The bundle does not match PIN.json. Nothing was written."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tree_files(bundle: Path) -> dict[str, Path]:
    """Every file under claude-plugin/, by its path relative to the bundle. A symlink or other non-file refuses."""
    found: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(bundle / TREE):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(bundle).as_posix()
            if path.is_symlink():
                raise Refused(f"{rel} is a symlink; the bundle holds only plain files")
            if name in filenames and not path.is_file():
                raise Refused(f"{rel} is not a plain file")
        for name in filenames:
            path = Path(dirpath) / name
            found[path.relative_to(bundle).as_posix()] = path
    return found


def verify(bundle: Path = BUNDLE) -> tuple[dict, dict[str, bytes]]:
    """Check the bundle against PIN.json. Returns the pin and the verified bytes of every file, or raises Refused."""
    try:
        pin = json.loads((bundle / PIN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Refused(f"cannot read {PIN_FILE} ({error})") from error
    files = pin.get("files") if isinstance(pin, dict) else None
    guard = pin.get("stop_guard_sha256") if isinstance(pin, dict) else None
    if not isinstance(guard, str) or not SHA.fullmatch(guard) or not isinstance(files, dict) or not files:
        raise Refused(f"{PIN_FILE} needs stop_guard_sha256 and a files map")
    for rel, want in files.items():
        if not isinstance(want, str) or not SHA.fullmatch(want) or not rel.startswith(TREE + "/") or ".." in rel.split("/"):
            raise Refused(f"{PIN_FILE} has a bad entry for {rel!r}")
    if files.get(HOOK) != guard:
        raise Refused(f"{PIN_FILE} lists {HOOK} with a hash other than the pinned stop guard {guard}")
    on_disk = _tree_files(bundle)
    if set(on_disk) != set(files):
        extra = sorted(set(on_disk) - set(files))
        missing = sorted(set(files) - set(on_disk))
        raise Refused(f"bundle files do not match {PIN_FILE} (not listed: {extra}, missing: {missing})")
    verified: dict[str, bytes] = {}
    for rel in sorted(files):
        data = on_disk[rel].read_bytes()
        got = _sha(data)
        if got != files[rel]:
            raise Refused(f"{rel} hashes to {got}, but {PIN_FILE} pins {files[rel]}")
        verified[rel] = data
    return pin, verified


def _overdrive_dir(home: Path) -> Path:
    folder = home / ".overdrive"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def install_hook(guard: bytes, home: Path) -> Path:
    """Put the verified stop guard at ~/.overdrive/stop-guard-hook.py with one atomic rename."""
    live = _overdrive_dir(home) / "stop-guard-hook.py"
    if live.is_file() and _sha(live.read_bytes()) == _sha(guard):
        return live
    fd, tmp = tempfile.mkstemp(dir=live.parent, prefix=".stop-guard-hook.", suffix=".partial")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(guard)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, live)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return live


def install_plugin_copy(verified: dict[str, bytes], home: Path) -> Path:
    """Write the verified claude-plugin/ tree to ~/.overdrive/claude-plugin, swapped in whole. If the swap fails,
    the copy that was there stays in place."""
    parent = _overdrive_dir(home)
    target = parent / TREE
    staging = Path(tempfile.mkdtemp(dir=parent, prefix=".claude-plugin."))
    old = None
    try:
        for rel, data in verified.items():
            path = staging / rel[len(TREE) + 1:]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            os.chmod(path, 0o755 if rel.endswith(".py") else 0o644)
        if target.exists():
            old = Path(tempfile.mkdtemp(dir=parent, prefix=".claude-plugin.old."))
            os.replace(target, old / TREE)
        os.replace(staging, target)
    except BaseException:
        if old is not None and (old / TREE).exists() and not target.exists():
            os.replace(old / TREE, target)
        for leftover in (staging, old):
            if leftover is not None:
                shutil.rmtree(leftover, ignore_errors=True)
        raise
    if old is not None:
        try:
            shutil.rmtree(old)
        except OSError as error:
            print(f"Installed, but could not remove the previous copy at {old} ({error}).", file=sys.stderr)
    return target


def _run(command: list[str]) -> int:
    print("$ " + " ".join(command), flush=True)
    return subprocess.run(command).returncode


def main(argv: list[str]) -> int:
    surface = argv[0] if argv else ""
    if surface not in ("verify", "cursor", "claude"):
        print("usage: install.py verify | cursor [--link | --project DIR] | claude", file=sys.stderr)
        return 2
    try:
        pin, verified = verify()
    except Refused as error:
        print(f"Refused: {error}. Nothing was installed; any installed hook was left as it was.", file=sys.stderr)
        return 1
    guard = pin["stop_guard_sha256"]
    print(f"Bundled stop guard verified: sha256 {guard}")
    home = Path.home()
    if surface == "verify":
        return 0
    if surface == "cursor":
        live = install_hook(verified[HOOK], home)
        return _run([sys.executable, str(live), "install", "cursor", *argv[1:]])
    if argv[1:]:
        print("install.py claude takes no other arguments", file=sys.stderr)
        return 2
    claude = shutil.which("claude")
    if not claude:
        print("The claude command is not on PATH, so the plugin was not installed.", file=sys.stderr)
        return 1
    marketplace = install_plugin_copy(verified, home)
    for step in (["plugin", "marketplace", "add", str(marketplace)], ["plugin", "install", PLUGIN]):
        code = _run([claude, *step])
        if code:
            print(f"claude {' '.join(step[:2])} failed (exit {code}).", file=sys.stderr)
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
