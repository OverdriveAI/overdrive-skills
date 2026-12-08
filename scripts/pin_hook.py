"""Keep the overdrive-connect bundle equal to the live stop-guard release.

The skill installs only what ships in ``skills/overdrive-connect/bundle/``: the Claude Code plugin as a local
marketplace (its ``hooks/stop_guard_hook.py`` is also the standalone Cursor hook) and ``PIN.json``, which pins the
stop guard's sha256 and the sha256 of every bundled file. ``bundle/install.py`` refuses to install on any mismatch.

The live release is the ``release`` field of https://mcp.useoverdrive.ai/hooks/current.json. That document is data:
this script never follows its ``url`` field and never runs anything it names. A bump downloads the hook from
``/hooks/v/<sha>/stop-guard-hook.py`` and the plugin zip from ``/claude-plugin/overdrive.zip``, requires the hook to
hash to the target, the zip to hash to the sha256 in ``/claude-plugin/marketplace.json``, and the zip's hook to be the
same bytes, then rewrites the bundle and ``PIN.json``.

A bump changes code users run, so its pull request is opened and checked but never auto-merged: a person reviews and
merges it. The check refuses a diff that touches anything but the bundled plugin tree and ``PIN.json``.

``repository_dispatch`` with ``live`` true and a sha256 (a production promote, or the train cut) pins that sha even
if current.json has not flipped yet. Every other run reads current.json.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ISSUER = "https://mcp.useoverdrive.ai"
LIVE_URL = ISSUER + "/hooks/current.json"
HOOK_URL = ISSUER + "/hooks/v/{sha}/stop-guard-hook.py"
MARKETPLACE_URL = ISSUER + "/claude-plugin/marketplace.json"
ZIP_URL = ISSUER + "/claude-plugin/overdrive.zip"
BUNDLE_REL = "skills/overdrive-connect/bundle"
PIN_REL = BUNDLE_REL + "/PIN.json"
TREE_REL = BUNDLE_REL + "/claude-plugin"
PLUGIN_NAME = "overdrive"
ZIP_HOOK = "hooks/stop_guard_hook.py"
MAX_DOWNLOAD = 16 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]
REPO = "OverdriveAI/overdrive-skills"
AUTHOR_NAME = "kmak95"
AUTHOR_EMAIL = "makhija.kunal@gmail.com"
SHA = re.compile(r"^[0-9a-f]{64}$")


def _installer(root: Path = ROOT):
    """bundle/install.py: the one verifier, shared by the installer and this bump. Loaded without writing a
    __pycache__ into the bundle, which a bump would otherwise commit."""
    spec = importlib.util.spec_from_file_location("overdrive_bundle_install", root / BUNDLE_REL / "install.py")
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_pin(root: Path = ROOT) -> str:
    pin = json.loads((root / PIN_REL).read_text(encoding="utf-8"))
    guard = pin.get("stop_guard_sha256") if isinstance(pin, dict) else None
    if not isinstance(guard, str) or not SHA.fullmatch(guard):
        raise SystemExit(f"{PIN_REL} has no stop_guard_sha256")
    return guard


def live_release(body: str) -> str:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as error:
        raise SystemExit(f"current.json is not JSON ({error})") from error
    if not isinstance(data, dict):
        raise SystemExit("current.json was not an object")
    release = data.get("release")
    if not isinstance(release, str) or not SHA.fullmatch(release):
        raise SystemExit("current.json release is not a sha256")
    return release


def choose_target(live_flag: str, payload_sha: str, fetched: str) -> str:
    """A live dispatch pins the sha the deploy is publishing. Anything else uses current.json."""
    if str(live_flag).strip().lower() in {"1", "true", "yes"}:
        if not SHA.fullmatch(payload_sha or ""):
            raise SystemExit("live dispatch did not include a sha256")
        return payload_sha
    if not SHA.fullmatch(fetched or ""):
        raise SystemExit("live release is not a sha256")
    return fetched


def plugin_files(plugin_zip: bytes) -> dict[str, bytes]:
    """The plugin zip's files by path. Refuses absolute paths, '..', symlinks and duplicate names."""
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(plugin_zip)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(info.filename)
            if name.is_absolute() or ".." in name.parts or "\\" in info.filename:
                raise SystemExit(f"plugin zip has an unsafe path {info.filename!r}")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise SystemExit(f"plugin zip has a symlink {info.filename!r}")
            if info.filename in files:
                raise SystemExit(f"plugin zip lists {info.filename!r} twice")
            files[info.filename] = archive.read(info)
    return files


def local_marketplace(server: dict, version: str) -> bytes:
    """The server's marketplace.json with the plugin's source pointed at the bundled copy."""
    plugins = server.get("plugins")
    if server.get("name") != PLUGIN_NAME or not isinstance(plugins, list) or len(plugins) != 1:
        raise SystemExit("marketplace.json should hold exactly the overdrive plugin")
    entry = dict(plugins[0])
    if entry.get("name") != PLUGIN_NAME or entry.get("version") != version:
        raise SystemExit(f"marketplace.json names {entry.get('name')} {entry.get('version')}, the zip is {version}")
    entry["source"] = "./plugins/" + PLUGIN_NAME
    return (json.dumps({**server, "plugins": [entry]}, indent=2, sort_keys=True) + "\n").encode("utf-8")


def marketplace_zip_sha(server_marketplace: dict) -> str:
    """The plugin zip sha256 the server's marketplace.json pins."""
    plugins = server_marketplace.get("plugins") if isinstance(server_marketplace, dict) else None
    first = plugins[0] if isinstance(plugins, list) and plugins and isinstance(plugins[0], dict) else {}
    zip_pin = first["source"].get("sha256") if isinstance(first.get("source"), dict) else None
    if not isinstance(zip_pin, str) or not SHA.fullmatch(zip_pin):
        raise SystemExit("marketplace.json does not pin the plugin zip with a sha256")
    return zip_pin


def write_bundle(root: Path, target: str, hook: bytes, plugin_zip: bytes, server_marketplace: dict) -> dict:
    """Replace the bundled plugin tree and PIN.json with this release, verified. Returns the new PIN.json."""
    if not SHA.fullmatch(target) or _sha(hook) != target:
        raise SystemExit(f"the downloaded stop guard hashes to {_sha(hook)}, not the target {target}")
    zip_pin = marketplace_zip_sha(server_marketplace)
    if _sha(plugin_zip) != zip_pin:
        raise SystemExit(f"the plugin zip hashes to {_sha(plugin_zip)}, not the marketplace sha256 {zip_pin}")
    files = plugin_files(plugin_zip)
    if files.get(ZIP_HOOK) != hook:
        raise SystemExit(f"the plugin zip's {ZIP_HOOK} is not the stop guard {target}; the plugin is on another release")
    manifest = json.loads(files.get(".claude-plugin/plugin.json") or b"{}")
    version = manifest.get("version")
    if manifest.get("name") != PLUGIN_NAME or not isinstance(version, str):
        raise SystemExit("the plugin zip's plugin.json does not name the overdrive plugin and a version")
    tree = {"plugins/" + PLUGIN_NAME + "/" + path: data for path, data in files.items()}
    tree[".claude-plugin/marketplace.json"] = local_marketplace(server_marketplace, version)
    out = root / TREE_REL
    shutil.rmtree(out, ignore_errors=True)
    for rel, data in sorted(tree.items()):
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.chmod(path, 0o755 if rel.endswith(".py") else 0o644)
    pin = {
        "stop_guard_sha256": target,
        "plugin": {"version": version, "zip_sha256": zip_pin},
        "files": {"claude-plugin/" + rel: _sha(data) for rel, data in sorted(tree.items())},
    }
    (root / PIN_REL).write_text(json.dumps(pin, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _installer(root).verify(root / BUNDLE_REL)
    return pin


def bundle_bump_ok(changed: list[str], root: Path, new: str) -> str:
    """'' when a bump to stop guard ``new`` is safe to offer for review, else the reason it is not."""
    if PIN_REL not in changed:
        return f"{PIN_REL} did not change"
    stray = [path for path in changed if path != PIN_REL and not path.startswith(TREE_REL + "/")]
    if stray:
        return f"the diff changes files outside the bundle: {', '.join(stray)}"
    installer = _installer(root)
    try:
        pin, _ = installer.verify(root / BUNDLE_REL)
    except installer.Refused as error:
        return f"the bundle does not match PIN.json: {error}"
    if pin["stop_guard_sha256"] != new:
        return f"PIN.json pins {pin['stop_guard_sha256']}, not the target {new}"
    return ""


def _get(url: str) -> bytes:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise SystemExit(f"{url} redirected; not following it")

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "overdrive-skills-pin"})
    try:
        with opener.open(request, timeout=60) as response:
            if response.status != 200:
                raise SystemExit(f"{url} returned HTTP {response.status}")
            body = response.read(MAX_DOWNLOAD + 1)
    except SystemExit:
        raise
    except Exception as error:
        raise SystemExit(f"could not read {url} ({error})") from error
    if len(body) > MAX_DOWNLOAD:
        raise SystemExit(f"{url} is larger than {MAX_DOWNLOAD} bytes; refusing it")
    return body


def fetch_marketplace() -> dict:
    return json.loads(_get(MARKETPLACE_URL))


def fetch_release(target: str, server_marketplace: dict) -> tuple[bytes, bytes, dict]:
    """The stop guard for ``target``, the plugin zip and the server's marketplace.json, as write_bundle takes them.
    The zip comes from the fixed ZIP_URL, never from a URL inside marketplace.json."""
    return _get(HOOK_URL.format(sha=target)), _get(ZIP_URL), server_marketplace


def _token() -> str:
    token = os.environ.get("GH_TOKEN") or os.environ.get("KMAK95_GITHUB_TOKEN") or ""
    if not token:
        raise SystemExit(
            "Add secret KMAK95_GITHUB_TOKEN: a PAT for kmak95 that can push branches and open pull requests "
            "on OverdriveAI/overdrive-skills. Bump commits are authored as kmak95. The token is not printed."
        )
    return token


def _run(args: list[str], *, redact: bool = False) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, text=True, capture_output=True)
    if result.returncode != 0:
        detail = f"{result.stdout}\n{result.stderr}"
        if redact:
            detail = re.sub(r"AUTHORIZATION: basic \S+", "AUTHORIZATION: basic [redacted]", detail)
            detail = re.sub(r"x-access-token:[^\s'\"]+", "x-access-token:[redacted]", detail)
        raise SystemExit(f"command failed ({result.returncode}): {' '.join(args[:3])}\n{detail}")
    return result


def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
    author = {
        "GIT_AUTHOR_NAME": AUTHOR_NAME,
        "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": AUTHOR_NAME,
        "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
    }
    result = subprocess.run(["git", *args], text=True, capture_output=True, env={**os.environ, **author})
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args[:2])} failed\n{result.stderr}")
    return result


def _push(branch: str, token: str) -> None:
    # This ref is only the bot's pin bump. Force so a closed attempt of the same hash can be replaced.
    if not branch.startswith("pin/stop-guard-"):
        raise SystemExit("refusing to push anything except a pin/stop-guard branch")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    _run(
        ["git", "-c", f"http.extraheader=AUTHORIZATION: basic {basic}", "push", "--force", "origin", f"HEAD:{branch}"],
        redact=True,
    )


def _gh(token: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GH_TOKEN": token}
    result = subprocess.run(["gh", *args], text=True, capture_output=True, env=env)
    if result.returncode != 0:
        raise SystemExit(f"gh {' '.join(args[:3])} failed\n{result.stderr}")
    return result


def sync() -> int:
    old = read_pin()
    old_zip = json.loads((ROOT / PIN_REL).read_text(encoding="utf-8"))["plugin"]["zip_sha256"]
    live = str(os.environ.get("PIN_LIVE", "")).strip().lower() in {"1", "true", "yes"}
    fetched = "" if live else live_release(_get(LIVE_URL).decode("utf-8"))
    new = choose_target(os.environ.get("PIN_LIVE", ""), os.environ.get("PIN_TARGET_SHA", ""), fetched)
    server_marketplace = fetch_marketplace()
    new_zip = marketplace_zip_sha(server_marketplace)
    if new == old and new_zip == old_zip:
        print(f"the bundle matches the live hook {new} and plugin zip {new_zip}")
        return 0
    release = fetch_release(new, server_marketplace)
    branch = f"pin/stop-guard-{new[:12]}-{new_zip[:12]}"
    token = _token()
    existing = _gh(token, ["pr", "list", "--repo", REPO, "--head", branch, "--state", "open", "--json", "number"])
    open_prs = json.loads(existing.stdout or "[]")
    os.chdir(ROOT)
    _git(["checkout", "-B", branch])
    pin = write_bundle(ROOT, new, *release)
    _git(["add", "-A", "--", BUNDLE_REL])
    _git([
        "commit", "-m",
        f"Bump the bundled stop guard to {new[:12]}\n\n"
        f"Replace the bundled plugin and PIN.json with stop guard {new} and plugin {pin['plugin']['version']}.",
    ])
    _push(branch, token)
    if open_prs:
        number = str(open_prs[0]["number"])
    else:
        body = (
            f"Bumps the bundled stop guard in `{BUNDLE_REL}` from `{old}` to `{new}` "
            f"(plugin `{pin['plugin']['version']}`, zip sha256 `{pin['plugin']['zip_sha256']}`).\n\n"
            "This changes code the skill installs, so it is not auto-merged. The workflow checked that the diff "
            "touches only the bundled plugin tree and PIN.json, that every bundled file hashes to PIN.json, and "
            "that the stop guard is the target release. Review and merge by hand. If an older bump PR is "
            "still open, close it and merge only the newest, so the pin never moves backward.\n"
        )
        created = _gh(token, [
            "pr", "create", "--repo", REPO, "--base", "main", "--head", branch,
            "--title", f"Bump the bundled stop guard to {new[:12]}", "--body", body,
        ])
        number = created.stdout.strip().rstrip("/").split("/")[-1]
    changed: list[str] = []
    for _ in range(5):
        changed = _gh(token, ["pr", "diff", number, "--repo", REPO, "--name-only"]).stdout.splitlines()
        if changed:
            break
        time.sleep(2)
    reason = bundle_bump_ok(changed, ROOT, new)
    if reason:
        raise SystemExit(f"#{number} is not a clean bundle bump: {reason}. Do not merge it.")
    print(f"opened #{number}: bundle {old} -> {new}; checked, left for review (bundle bumps never auto-merge)")
    return 0


def bundle_from_files(sha: str, hook: str, plugin_zip: str, marketplace: str) -> int:
    """Rewrite the bundle from local copies of the three release files, with the same checks as a bump."""
    pin = write_bundle(
        ROOT, sha, Path(hook).read_bytes(), Path(plugin_zip).read_bytes(),
        json.loads(Path(marketplace).read_text(encoding="utf-8")),
    )
    print(json.dumps({key: value for key, value in pin.items() if key != "files"}, sort_keys=True))
    return 0


def check() -> int:
    installer = _installer()
    try:
        pin, _ = installer.verify(ROOT / BUNDLE_REL)
    except installer.Refused as error:
        raise SystemExit(f"bundle check failed: {error}") from error
    print(f"bundle ok: stop guard {pin['stop_guard_sha256']}, {len(pin['files'])} files")
    return 0


def fake_release(guard: bytes) -> tuple[bytes, dict]:
    """A minimal plugin zip and server marketplace.json carrying ``guard``, for tests."""
    version = "1.0.0+" + _sha(guard)[:12]
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": PLUGIN_NAME, "version": version}).encode(),
        ZIP_HOOK: guard,
        "hooks/hooks.json": b"{}\n",
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    plugin_zip = out.getvalue()
    marketplace = {
        "name": PLUGIN_NAME,
        "plugins": [{"name": PLUGIN_NAME, "version": version,
                     "source": {"source": "archive", "url": ZIP_URL, "sha256": _sha(plugin_zip)}}],
    }
    return plugin_zip, marketplace


def self_test() -> int:
    old_hook, new_hook = b"# guard one\n", b"# guard two\n"
    old, new = _sha(old_hook), _sha(new_hook)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / BUNDLE_REL).mkdir(parents=True)
        shutil.copy(ROOT / BUNDLE_REL / "install.py", root / BUNDLE_REL / "install.py")
        write_bundle(root, old, old_hook, *fake_release(old_hook))
        assert read_pin(root) == old
        plugin_zip, marketplace = fake_release(new_hook)
        write_bundle(root, new, new_hook, plugin_zip, marketplace)
        assert read_pin(root) == new
        hook_path = root / TREE_REL / "plugins" / PLUGIN_NAME / ZIP_HOOK
        assert _sha(hook_path.read_bytes()) == new
        changed = [PIN_REL, TREE_REL + "/plugins/" + PLUGIN_NAME + "/" + ZIP_HOOK]
        assert bundle_bump_ok(changed, root, new) == ""
        assert "outside the bundle" in bundle_bump_ok(changed + ["README.md"], root, new)
        assert "outside the bundle" in bundle_bump_ok(changed + [BUNDLE_REL + "/install.py"], root, new)
        assert "did not change" in bundle_bump_ok(changed[1:], root, new)
        hook_path.write_bytes(new_hook + b"#")
        assert "does not match" in bundle_bump_ok(changed, root, new)
        for bad in (
            lambda: write_bundle(root, new, old_hook, plugin_zip, marketplace),
            lambda: write_bundle(root, new, new_hook, plugin_zip + b"x", marketplace),
            lambda: write_bundle(root, new, new_hook, *fake_release(old_hook)),
        ):
            try:
                bad()
            except SystemExit:
                continue
            raise SystemExit("write_bundle accepted a mismatched release")
    assert live_release(json.dumps({"release": new, "url": "/hooks/v/" + new + "/stop-guard-hook.py"})) == new
    try:
        live_release(json.dumps({"url": "/run-me"}))
    except SystemExit:
        pass
    else:
        raise SystemExit("url-only current.json should fail")
    assert choose_target("true", new, old) == new
    assert choose_target("false", new, old) == old
    try:
        choose_target("true", "nope", old)
    except SystemExit:
        pass
    else:
        raise SystemExit("a live dispatch without a sha256 should fail")
    print("pin_hook self-test passed")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="pin_hook.py")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("sync", help="bump the bundle to the live release and open a PR for review")
    commands.add_parser("check", help="verify the bundle against PIN.json")
    commands.add_parser("self-test")
    local = commands.add_parser("bundle", help="rewrite the bundle from local copies of the release files")
    local.add_argument("--sha", required=True)
    local.add_argument("--hook", required=True)
    local.add_argument("--zip", required=True)
    local.add_argument("--marketplace", required=True)
    args = parser.parse_args(argv[1:])
    if args.command in (None, "sync"):
        return sync()
    if args.command == "check":
        return check()
    if args.command == "self-test":
        return self_test()
    return bundle_from_files(args.sha, args.hook, args.zip, args.marketplace)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
