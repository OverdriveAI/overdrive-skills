"""Keep the stop-guard pin in the overdrive-connect skill equal to the live hook.

The live hash is the ``release`` field of https://mcp.useoverdrive.ai/hooks/current.json.
That document is data. This script never follows its ``url`` field and never runs a
command from it. A bump replaces the pinned sha256 in
``skills/overdrive-connect/setup.md`` and nothing else. The pull request auto-merges
only when the diff is that replacement.

``repository_dispatch`` with ``live`` true and a sha256 (a production promote, or the
train cut) pins that sha even if current.json has not flipped yet, so the pin can
land while the deploy is still building. Every other run reads current.json.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

LIVE_URL = "https://mcp.useoverdrive.ai/hooks/current.json"
SETUP_REL = "skills/overdrive-connect/setup.md"
REPO = "OverdriveAI/overdrive-skills"
AUTHOR_NAME = "kmak95"
AUTHOR_EMAIL = "makhija.kunal@gmail.com"
PIN_LINE = re.compile(r"^Pinned sha256: `([0-9a-f]{64})`$", re.M)
SHA = re.compile(r"^[0-9a-f]{64}$")


def read_pin(text: str) -> str:
    found = PIN_LINE.findall(text)
    if len(found) != 1:
        raise SystemExit("setup.md needs exactly one 'Pinned sha256: `<64 hex>`' line")
    return found[0]


def replace_pin(text: str, new: str) -> str:
    if not SHA.fullmatch(new):
        raise SystemExit("replacement sha256 is not 64 hex characters")
    old = read_pin(text)
    if old == new:
        return text
    if text.count(old) < 1:
        raise SystemExit("the pinned sha256 does not appear in setup.md")
    updated = text.replace(old, new)
    if read_pin(updated) != new or old in updated:
        raise SystemExit("replacing the pin left setup.md inconsistent")
    return updated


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


def diff_is_pin_only(diff: str, old: str, new: str) -> bool:
    """True when ``diff`` changes only ``old`` to ``new`` inside setup.md."""
    if not SHA.fullmatch(old) or not SHA.fullmatch(new) or old == new:
        return False
    files = [chunk for chunk in re.split(r"(?=^diff --git )", diff, flags=re.M) if chunk.startswith("diff --git ")]
    if len(files) != 1:
        return False
    header = files[0].splitlines()[0]
    if header != f"diff --git a/{SETUP_REL} b/{SETUP_REL}":
        return False
    removed: list[str] = []
    added: list[str] = []
    for line in files[0].splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+"):
            added.append(line[1:])
    if not removed or len(removed) != len(added):
        return False
    for before, after in zip(removed, added):
        if old not in before or before.replace(old, new) != after:
            return False
    return True


def _fetch_live() -> str:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise SystemExit("current.json redirected; not following it")

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(LIVE_URL, headers={"Accept": "application/json", "User-Agent": "overdrive-skills-pin"})
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise SystemExit(f"current.json returned HTTP {response.status}")
            body = response.read().decode("utf-8")
    except SystemExit:
        raise
    except Exception as error:
        raise SystemExit(f"could not read the live hook hash ({error})") from error
    return live_release(body)


def _token() -> str:
    token = os.environ.get("GH_TOKEN") or os.environ.get("KMAK95_GITHUB_TOKEN") or ""
    if not token:
        raise SystemExit(
            "Add secret KMAK95_GITHUB_TOKEN: a PAT for kmak95 that can push branches, "
            "open pull requests, and merge on OverdriveAI/overdrive-skills. "
            "Bump commits are authored as kmak95. The token is not printed."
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


def _merge(token: str, number: str) -> None:
    """Auto-merge a hash-only PR. If Allow auto-merge is off, merge that PR now."""
    env = {**os.environ, "GH_TOKEN": token}
    command = ["gh", "pr", "merge", number, "--repo", REPO, "--squash", "--auto", "--delete-branch"]
    auto = subprocess.run(command, text=True, capture_output=True, env=env)
    if auto.returncode == 0:
        print(f"auto-merge enabled for #{number}")
        return
    direct_cmd = ["gh", "pr", "merge", number, "--repo", REPO, "--squash", "--delete-branch"]
    direct = subprocess.run(direct_cmd, text=True, capture_output=True, env=env)
    if direct.returncode != 0:
        raise SystemExit(
            f"could not merge #{number}\nauto-merge:\n{auto.stderr}\ndirect merge:\n{direct.stderr}\n"
            "Turn on Allow auto-merge for OverdriveAI/overdrive-skills, and give KMAK95_GITHUB_TOKEN permission to merge."
        )
    print(f"merged #{number} because Allow auto-merge is off and the diff was only the pin")


def sync() -> int:
    root = Path(__file__).resolve().parents[1]
    setup = root / SETUP_REL
    text = setup.read_text(encoding="utf-8")
    old = read_pin(text)
    fetched = "" if str(os.environ.get("PIN_LIVE", "")).strip().lower() in {"1", "true", "yes"} else _fetch_live()
    new = choose_target(os.environ.get("PIN_LIVE", ""), os.environ.get("PIN_TARGET_SHA", ""), fetched)
    if new == old:
        print(f"pin matches the live hook {new}")
        return 0
    updated = replace_pin(text, new)
    branch = f"pin/stop-guard-{new[:12]}"
    token = _token()
    existing = _gh(
        token,
        ["pr", "list", "--repo", REPO, "--head", branch, "--state", "open", "--json", "number"],
    )
    open_prs = json.loads(existing.stdout or "[]")
    os.chdir(root)
    _git(["checkout", "-B", branch])
    setup.write_text(updated, encoding="utf-8")
    _git(["add", "--", SETUP_REL])
    _git(["commit", "-m", f"Bump stop-guard pin to {new[:12]}\n\nReplace only the pinned sha256 in {SETUP_REL}."])
    _push(branch, token)
    if open_prs:
        number = str(open_prs[0]["number"])
    else:
        body = (
            f"Bumps the stop-guard pin in `{SETUP_REL}` from `{old}` to `{new}`.\n\n"
            "The diff is only that hash. Auto-merge runs only after the workflow checks the diff "
            "and sees nothing else.\n"
        )
        created = _gh(
            token,
            [
                "pr", "create", "--repo", REPO, "--base", "main", "--head", branch,
                "--title", f"Bump stop-guard pin to {new[:12]}", "--body", body,
            ],
        )
        number = created.stdout.strip().rstrip("/").split("/")[-1]
    diff = ""
    for _ in range(5):
        diff = _gh(token, ["pr", "diff", number, "--repo", REPO]).stdout
        if diff.strip():
            break
        time.sleep(2)
    if not diff_is_pin_only(diff, old, new):
        raise SystemExit(f"refusing to merge #{number}: the diff is not limited to the pinned hash")
    _merge(token, number)
    print(f"bumped {old} -> {new} in #{number}")
    return 0


def self_test() -> int:
    old = "a" * 64
    new = "b" * 64
    text = (
        "Pinned sha256: `" + old + "`\n\n"
        "curl https://mcp.useoverdrive.ai/hooks/v/" + old + "/stop-guard-hook.py\n"
        "want='" + old + "'\n"
    )
    assert read_pin(text) == old
    updated = replace_pin(text, new)
    assert read_pin(updated) == new and old not in updated
    assert replace_pin(updated, new) == updated
    good = (
        f"diff --git a/{SETUP_REL} b/{SETUP_REL}\n"
        f"--- a/{SETUP_REL}\n+++ b/{SETUP_REL}\n"
        f"@@ -1,3 +1,3 @@\n"
        f"-Pinned sha256: `{old}`\n+Pinned sha256: `{new}`\n"
        f"-curl https://example/hooks/v/{old}/stop-guard-hook.py\n"
        f"+curl https://example/hooks/v/{new}/stop-guard-hook.py\n"
    )
    assert diff_is_pin_only(good, old, new)
    extra = good + "-also this line\n+also that line\n"
    assert not diff_is_pin_only(extra, old, new)
    other = f"diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n-{old}\n+{new}\n"
    assert not diff_is_pin_only(other, old, new)
    assert not diff_is_pin_only("", old, new)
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
    command = argv[1] if len(argv) > 1 else "sync"
    if command == "self-test":
        return self_test()
    if command == "sync":
        return sync()
    raise SystemExit("usage: pin_hook.py sync|self-test")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
