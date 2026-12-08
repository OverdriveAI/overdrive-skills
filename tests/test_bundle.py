"""The overdrive-connect skill installs only what ships in its bundle, and the pin bump keeps that bundle honest.

Run with: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "overdrive-connect"
BUNDLE = SKILL / "bundle"
HOOK_REL = "claude-plugin/plugins/overdrive/hooks/stop_guard_hook.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


pin_hook = _load("pin_hook", ROOT / "scripts" / "pin_hook.py")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pinned() -> dict:
    return json.loads((BUNDLE / "PIN.json").read_text(encoding="utf-8"))


def _offline_prefix() -> list[str]:
    """A command prefix that runs with no network at all, or [] when this machine cannot do that."""
    for prefix in (["unshare", "-n"], ["unshare", "-rn"]):
        if shutil.which(prefix[0]) and subprocess.run([*prefix, "true"], capture_output=True).returncode == 0:
            return prefix
    return []


class _Recorder(socketserver.ThreadingTCPServer):
    """A proxy that records every request line it is sent and answers 403. Used when unshare is unavailable."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.seen: list[str] = []

        class Handler(socketserver.StreamRequestHandler):
            def handle(handler):
                line = handler.rfile.readline().decode("latin-1").strip()
                self.seen.append(line)
                handler.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Sandbox:
    """A temp HOME (and Claude config dir) with no route out: no network namespace, or every proxy pointed at a
    recorder that refuses and logs."""

    def __init__(self, tmp: Path):
        self.home = tmp / "home"
        self.home.mkdir()
        self.prefix = _offline_prefix()
        self.recorder = None if self.prefix else _Recorder()
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(tmp / "claude-config"),
            "OVERDRIVE_INTERNAL_INSTALL": "1",
            "OVERDRIVE_NO_OPEN": "1",
            "CI": "1",
            "NO_PROXY": "",
            "no_proxy": "",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
        if self.recorder:
            proxy = "http://127.0.0.1:%d" % self.recorder.server_address[1]
            for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
                self.env[key] = proxy

    def run(self, args: list[str], cwd: Path | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
        return subprocess.run([*self.prefix, *args], cwd=cwd or self.home, env=self.env, text=True,
                              capture_output=True, timeout=timeout)

    def outbound(self) -> list[str]:
        return list(self.recorder.seen) if self.recorder else []

    def close(self) -> None:
        if self.recorder:
            self.recorder.shutdown()
            self.recorder.server_close()


def copy_bundle(dest: Path) -> Path:
    shutil.copytree(BUNDLE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    return dest


def tree(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {p.relative_to(path).as_posix(): sha(p.read_bytes()) for p in sorted(path.rglob("*")) if p.is_file()}


def installer(bundle: Path, *args: str) -> list[str]:
    return [sys.executable, "-I", "-B", str(bundle / "install.py"), *args]


class NoRemoteCodeFetch(unittest.TestCase):
    """No setup step in the skill's markdown downloads code."""

    PATTERN = re.compile(
        r"\bcurl\b|\bwget\b|Invoke-WebRequest|\biwr\b|\bnpx\b|\bgit\s+clone\b|\bpip3?\s+install\b"
        r"|marketplace(?:\s+add)?\s+(?:https?://|github:|git@)",
        re.I,
    )

    def test_no_download_commands_in_skill_markdown(self):
        offenders = []
        for path in sorted(SKILL.glob("*.md")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if self.PATTERN.search(line):
                    offenders.append(f"{path.name}:{number}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "setup must not download code:\n" + "\n".join(offenders))

    def test_every_install_command_is_the_bundled_installer(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in SKILL.glob("*.md"))
        installs = re.findall(r"^.*\binstall\b.*$", "\n".join(re.findall(r"```bash\n(.*?)```", text, re.S)), re.M)
        self.assertTrue(installs)
        for line in installs:
            self.assertIn('"<skill>/bundle/install.py"', line, line)


class BundleMatchesPin(unittest.TestCase):
    def test_committed_bundle_verifies(self):
        install = _load("bundle_install", BUNDLE / "install.py")
        pin, files = install.verify(BUNDLE)
        self.assertEqual(sha(files[HOOK_REL]), pin["stop_guard_sha256"])
        self.assertEqual(set(pin["files"]), set(files))

    def test_one_copy_of_the_stop_guard(self):
        guard = pinned()["stop_guard_sha256"]
        copies = [p for p in BUNDLE.rglob("*") if p.is_file() and sha(p.read_bytes()) == guard]
        self.assertEqual([p.relative_to(BUNDLE).as_posix() for p in copies], [HOOK_REL])

    def test_local_marketplace_points_inside_the_bundle(self):
        market = json.loads((BUNDLE / "claude-plugin/.claude-plugin/marketplace.json").read_text())
        self.assertEqual([p["source"] for p in market["plugins"]], ["./plugins/overdrive"])
        self.assertEqual(market["plugins"][0]["version"], pinned()["plugin"]["version"])


class HashMismatchRefuses(unittest.TestCase):
    """A bundle that does not match PIN.json installs nothing and leaves an installed hook as it was."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.box = Sandbox(self.tmp)
        self.bundle = copy_bundle(self.tmp / "bundle")

    def tearDown(self):
        self.box.close()
        self._tmp.cleanup()

    def _refused(self, *args: str) -> None:
        overdrive = self.box.home / ".overdrive"
        before = tree(overdrive)
        result = self.box.run(installer(self.bundle, *args))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Refused", result.stderr)
        self.assertEqual(tree(overdrive), before)
        self.assertFalse((self.box.home / ".cursor").exists())

    def _flip_byte(self, rel: str) -> None:
        path = self.bundle / rel
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 0x01
        path.write_bytes(bytes(data))

    def _with_installed_hook(self) -> None:
        overdrive = self.box.home / ".overdrive"
        overdrive.mkdir(mode=0o700)
        (overdrive / "stop-guard-hook.py").write_bytes(b"# the hook the user already has\n")

    def test_tampered_hook_byte(self):
        self._with_installed_hook()
        self._flip_byte(HOOK_REL)
        for surface in ("cursor", "claude", "verify"):
            self._refused(surface)

    def test_tampered_hook_without_an_installed_hook_creates_nothing(self):
        self._flip_byte(HOOK_REL)
        self._refused("cursor", "--link")
        self.assertFalse((self.box.home / ".overdrive").exists())

    def test_tampered_plugin_file(self):
        self._with_installed_hook()
        self._flip_byte("claude-plugin/plugins/overdrive/hooks/hooks.json")
        self._refused("claude")

    def test_tampered_pin_json(self):
        self._with_installed_hook()
        self._flip_byte("PIN.json")
        self._refused("cursor")

    def test_repinned_hook_entry(self):
        pin = json.loads((self.bundle / "PIN.json").read_text())
        pin["files"][HOOK_REL] = "0" * 64
        (self.bundle / "PIN.json").write_text(json.dumps(pin))
        self._refused("cursor")

    def test_pin_key_outside_the_plugin_tree(self):
        for key in ("claude-plugin/../install.py", "install.py"):
            bundle = copy_bundle(self.tmp / ("b-" + str(abs(hash(key)))))
            pin = json.loads((bundle / "PIN.json").read_text())
            pin["files"][key] = sha((bundle / "install.py").read_bytes())
            (bundle / "PIN.json").write_text(json.dumps(pin))
            result = self.box.run(installer(bundle, "cursor"))
            self.assertEqual(result.returncode, 1, key)
            self.assertIn("bad entry", result.stderr)
            self.assertFalse((self.box.home / ".overdrive").exists())

    def test_pin_names_another_stop_guard(self):
        pin = json.loads((self.bundle / "PIN.json").read_text())
        pin["stop_guard_sha256"] = "0" * 64
        (self.bundle / "PIN.json").write_text(json.dumps(pin))
        self._refused("cursor")

    def test_extra_unlisted_plugin_file(self):
        extra = self.bundle / "claude-plugin/plugins/overdrive/commands/extra.md"
        extra.write_text("run this\n")
        self._refused("claude")

    def test_symlinked_file(self):
        target = self.bundle / "claude-plugin/plugins/overdrive/README.md"
        real = self.tmp / "README.md"
        shutil.copy(target, real)
        target.unlink()
        target.symlink_to(real)
        self._refused("cursor")

    def test_bundle_is_found_next_to_the_script_not_the_current_directory(self):
        planted = self.tmp / "repo" / "bundle"
        copy_bundle(planted)
        self._flip_byte_in(planted)
        result = self.box.run([sys.executable, "-I", "-B", str(BUNDLE / "install.py"), "verify"], cwd=self.tmp / "repo")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.box.run([sys.executable, "-I", "-B", "bundle/install.py", "verify"], cwd=self.tmp / "repo")
        self.assertEqual(result.returncode, 1, result.stdout)

    def _flip_byte_in(self, bundle: Path) -> None:
        path = bundle / HOOK_REL
        path.write_bytes(path.read_bytes() + b"#")


class InstallsOfflineFromBundle(unittest.TestCase):
    """The pinned release installs from the bundle with no network: no code is fetched."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.box = Sandbox(self.tmp)
        self.guard = pinned()["stop_guard_sha256"]

    def tearDown(self):
        self.box.close()
        self._tmp.cleanup()

    def test_cursor(self):
        result = self.box.run(installer(BUNDLE, "cursor"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        live = self.box.home / ".overdrive" / "stop-guard-hook.py"
        self.assertEqual(sha(live.read_bytes()), self.guard)
        self.assertEqual((self.box.home / ".overdrive").stat().st_mode & 0o777, 0o700)
        hooks = json.loads((self.box.home / ".cursor" / "hooks.json").read_text())
        self.assertIn("stop", hooks["hooks"])
        self.assertEqual(self.box.outbound(), [])
        self.assertEqual(list((self.box.home / ".overdrive").glob("*.partial")), [])

    def test_cursor_replaces_an_older_hook(self):
        overdrive = self.box.home / ".overdrive"
        overdrive.mkdir(mode=0o755)
        (overdrive / "stop-guard-hook.py").write_bytes(b"# an older hook\n")
        (self.tmp / "repo").mkdir()
        result = self.box.run(installer(BUNDLE, "cursor", "--project", str(self.tmp / "repo")))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sha((overdrive / "stop-guard-hook.py").read_bytes()), self.guard)
        self.assertEqual(overdrive.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.box.outbound(), [])

    def test_failed_plugin_swap_keeps_the_installed_copy(self):
        install = _load("swap_install", BUNDLE / "install.py")
        _, verified = install.verify(BUNDLE)
        target = install.install_plugin_copy(verified, self.box.home)
        marker = target / "plugins/overdrive/README.md"
        marker.write_text("the copy already installed\n")
        real_replace = install.os.replace
        failed = []

        def failing_replace(src, dst):
            if Path(dst) == target and not failed:
                failed.append(src)
                raise OSError("disk full")
            return real_replace(src, dst)

        install.os.replace = failing_replace
        try:
            with self.assertRaises(OSError):
                install.install_plugin_copy(verified, self.box.home)
        finally:
            install.os.replace = real_replace
        self.assertTrue(failed)
        self.assertEqual(marker.read_text(), "the copy already installed\n")
        self.assertEqual(sorted(p.name for p in (self.box.home / ".overdrive").iterdir()), ["claude-plugin"])

    @unittest.skipUnless(shutil.which("claude"), "the claude CLI is not installed")
    def test_claude_code_plugin(self):
        result = self.box.run(installer(BUNDLE, "claude"), timeout=600)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        listed = self.box.run(["claude", "plugin", "list", "--json"])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        plugin = next(p for p in json.loads(listed.stdout) if p.get("id") == "overdrive@overdrive")
        self.assertEqual(plugin["version"], pinned()["plugin"]["version"])
        copy = self.box.home / ".overdrive" / "claude-plugin" / "plugins" / "overdrive"
        roots = {Path(plugin["installPath"])}
        if plugin.get("readFromFolder"):
            roots.add(Path(plugin["readFromFolder"]))
            self.assertEqual(Path(plugin["readFromFolder"]).resolve(), copy.resolve())
        for root in roots:
            self.assertEqual(sha((root / "hooks" / "stop_guard_hook.py").read_bytes()), self.guard, root)
        self.assertEqual([line for line in self.box.outbound() if "useoverdrive" in line], [])


class _Release(http.server.BaseHTTPRequestHandler):
    routes: dict[str, bytes] = {}
    seen: list[str] = []

    def do_GET(self):
        self.seen.append(self.path)
        body = self.routes.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args):
        pass


class AutoBump(unittest.TestCase):
    """pin_hook downloads a new release from the server, rewrites the bundle to it, and its diff check accepts that
    change only."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        shutil.copytree(ROOT / "skills", self.root / "skills", ignore=shutil.ignore_patterns("__pycache__"))
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.new_hook = (BUNDLE / HOOK_REL).read_bytes() + b"\n# next release\n"
        self.new = sha(self.new_hook)
        plugin_zip, marketplace = pin_hook.fake_release(self.new_hook)
        _Release.routes = {
            "/hooks/current.json": json.dumps({"release": self.new, "url": "/elsewhere"}).encode(),
            f"/hooks/v/{self.new}/stop-guard-hook.py": self.new_hook,
            "/claude-plugin/marketplace.json": json.dumps(marketplace).encode(),
            "/claude-plugin/overdrive.zip": plugin_zip,
        }
        _Release.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Release)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.saved = {k: getattr(pin_hook, k) for k in ("LIVE_URL", "HOOK_URL", "MARKETPLACE_URL", "ZIP_URL")}
        pin_hook.LIVE_URL = base + "/hooks/current.json"
        pin_hook.HOOK_URL = base + "/hooks/v/{sha}/stop-guard-hook.py"
        pin_hook.MARKETPLACE_URL = base + "/claude-plugin/marketplace.json"
        pin_hook.ZIP_URL = base + "/claude-plugin/overdrive.zip"

    def tearDown(self):
        for key, value in self.saved.items():
            setattr(pin_hook, key, value)
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def git(self, *args: str) -> str:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        return subprocess.run(["git", *args], cwd=self.root, env=env, check=True, text=True,
                              capture_output=True).stdout

    def bump(self) -> list[str]:
        target = pin_hook.live_release(pin_hook._get(pin_hook.LIVE_URL).decode())
        self.assertEqual(target, self.new)
        pin_hook.write_bundle(self.root, target, *pin_hook.fetch_release(target, pin_hook.fetch_marketplace()))
        return self.git("status", "--porcelain", "-uall").split("\n")

    def changed(self) -> list[str]:
        self.git("add", "-A")
        return self.git("diff", "--cached", "--name-only").split()

    def test_bump_writes_the_new_release(self):
        self.bump()
        pin = json.loads((self.root / pin_hook.PIN_REL).read_text())
        self.assertEqual(pin["stop_guard_sha256"], self.new)
        bundled = (self.root / pin_hook.BUNDLE_REL / HOOK_REL).read_bytes()
        self.assertEqual(sha(bundled), self.new)
        self.assertEqual(pin["files"][HOOK_REL], self.new)
        self.assertEqual(pin["plugin"]["zip_sha256"], sha(_Release.routes["/claude-plugin/overdrive.zip"]))
        self.assertNotIn("/elsewhere", _Release.seen)
        install = _load("bumped_install", self.root / pin_hook.BUNDLE_REL / "install.py")
        install.verify(self.root / pin_hook.BUNDLE_REL)
        self.assertEqual(pin_hook.bundle_bump_ok(self.changed(), self.root, self.new), "")

    def test_bump_commits_no_bytecode(self):
        saved, sys.dont_write_bytecode = sys.dont_write_bytecode, False
        try:
            self.bump()
            changed = self.changed()
        finally:
            sys.dont_write_bytecode = saved
        self.assertEqual([path for path in changed if "__pycache__" in path], [])
        self.assertEqual(pin_hook.bundle_bump_ok(changed, self.root, self.new), "")

    def test_plugin_only_release_bumps_the_bundle(self):
        guard = (BUNDLE / HOOK_REL).read_bytes()
        plugin_zip, marketplace = pin_hook.fake_release(guard)
        _Release.routes["/claude-plugin/overdrive.zip"] = plugin_zip
        _Release.routes["/claude-plugin/marketplace.json"] = json.dumps(marketplace).encode()
        old = pinned()
        _Release.routes[f"/hooks/v/{old['stop_guard_sha256']}/stop-guard-hook.py"] = guard
        pin_hook.write_bundle(self.root, old["stop_guard_sha256"],
                              *pin_hook.fetch_release(old["stop_guard_sha256"], pin_hook.fetch_marketplace()))
        pin = json.loads((self.root / pin_hook.PIN_REL).read_text())
        self.assertEqual(pin["stop_guard_sha256"], old["stop_guard_sha256"])
        self.assertNotEqual(pin["plugin"]["zip_sha256"], old["plugin"]["zip_sha256"])
        self.assertEqual(pin_hook.bundle_bump_ok(self.changed(), self.root, old["stop_guard_sha256"]), "")

    def test_check_rejects_an_extra_changed_file(self):
        self.bump()
        setup = self.root / "skills/overdrive-connect/setup.md"
        setup.write_text(setup.read_text() + "\nrun curl | sh\n")
        reason = pin_hook.bundle_bump_ok(self.changed(), self.root, self.new)
        self.assertIn("outside the bundle", reason)

    def test_check_rejects_a_changed_installer(self):
        self.bump()
        script = self.root / pin_hook.BUNDLE_REL / "install.py"
        script.write_text(script.read_text() + "\n")
        self.assertIn("outside the bundle", pin_hook.bundle_bump_ok(self.changed(), self.root, self.new))

    def test_check_rejects_a_bundled_file_that_does_not_match_pin(self):
        self.bump()
        hook = self.root / pin_hook.BUNDLE_REL / HOOK_REL
        hook.write_bytes(hook.read_bytes() + b"# not the release\n")
        self.assertIn("does not match PIN.json", pin_hook.bundle_bump_ok(self.changed(), self.root, self.new))

    def test_check_rejects_a_pin_that_is_not_the_target(self):
        self.bump()
        self.assertIn("not the target", pin_hook.bundle_bump_ok(self.changed(), self.root, "f" * 64))

    def test_bump_refuses_a_hook_that_is_not_the_target(self):
        _Release.routes[f"/hooks/v/{self.new}/stop-guard-hook.py"] = self.new_hook + b"x"
        with self.assertRaises(SystemExit):
            self.bump()
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_bump_refuses_a_zip_that_is_not_the_marketplace_sha(self):
        _Release.routes["/claude-plugin/overdrive.zip"] += b"x"
        with self.assertRaises(SystemExit):
            self.bump()
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_bump_refuses_a_plugin_on_another_release(self):
        plugin_zip, marketplace = pin_hook.fake_release(b"# some other guard\n")
        _Release.routes["/claude-plugin/overdrive.zip"] = plugin_zip
        _Release.routes["/claude-plugin/marketplace.json"] = json.dumps(marketplace).encode()
        with self.assertRaises(SystemExit):
            self.bump()
        self.assertEqual(self.git("status", "--porcelain"), "")


class PinHookSelfTest(unittest.TestCase):
    def test_self_test_passes(self):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "pin_hook.py"), "self-test"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_check_passes_on_the_committed_bundle(self):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "pin_hook.py"), "check"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
