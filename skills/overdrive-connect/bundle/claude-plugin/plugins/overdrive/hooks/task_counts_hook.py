#!/usr/bin/env python3
"""Fill in what report_task needs so nobody has to remember it. Standard library only, Python 3.9+.

A Claude Code hook with two jobs:

- PostToolUse on Bash: when the command runs tests (pytest, python -m unittest,
  npm/pnpm/yarn/bun test, jest, vitest, cargo test, go test -v), it reads the
  runner's summary line ("12 passed, 1 failed", "Tests: 1 failed, 12 passed",
  "test result: ok. 12 passed; 0 failed") on this machine and keeps two
  numbers for this session: tests run and tests passed, from the latest test
  run. Nothing else from the command or its output is kept.
- PreToolUse on Overdrive's route_task and report_task. It never changes, refuses or approves a call (Claude
  Code's auto mode refuses a call a hook rewrote, and a refused call shows the user a red "hook error"). route_task
  only starts the bookkeeping below. Quiet by default (2026-11-30): on report_task it says nothing, unless the done
  checks are on ("done_checks": true in the repo's .overdrive/control.json, or a file ~/.overdrive/done-checks;
  the same switch as the stop guard's). With them on, when the agent left fields out, it lets the call run as it is
  and adds a note for the agent (additionalContext), once per route_id: after this call returns, call report_task
  once more with route_id, agent, session_id and only the fields below that it filled in. Overdrive adds those to
  the task already reported. A client that ignores the note just records the first report. Nothing is sent by
  the hook: the counts reach Overdrive only inside the agent's own report_task calls. The fill: session_id, tests_run and tests_passed from the counts above, and the model label from the
  end of the local transcript, and instructions_tokens (the size of the CLAUDE.md
  files this session loads, divided by 4; sizes only, the files are never read), and cache_counts: prompt cache
  token counts for this task (requests, tokens sent fresh, read from the cache and written to it, and mid-session
  rebuilds by cause), from the usage blocks of this session's own log and its subagents' logs; the rest of each
  line is parsed and dropped, never kept or sent. Each request is counted once per session. And tool_failures:
  for each tool call in this task that came back as an error, the tool's name and a fixed failure class
  (auth_expired, timeout, rate_limit and so on) read from the first part of the error, plus how many calls that
  tool got and how many failed calls were called again; the error text itself is dropped. And work_model: when a
  subagent on another model (a fixer on Sonnet) made most of this task's requests, that model's label, so the task
  is judged on the model that did the work. And context: how many times this task's context was compacted, how
  full it got (the biggest request's input tokens, and the percent of the window when the window is known), and
  whether the rules or DECISIONS.md were read again after the last compaction, from the compaction markers and
  usage blocks of this session's own log (the base names of files read are looked at, never their contents). Each
  only when the agent left it out. route_task starts a new task, so it clears the counts for this
  session and notes the time, so cache_counts covers only this task.

- PostToolUse on Overdrive's route_task: reads the Overdrive account the result names (the server sends it
  masked, such as ad•••a@example.com) and keeps the last few on this machine. When a task lands in a
  different account than the task before it on this computer, it tells the agent and the user, once per session.
  This catches an app with two Overdrive connections signed into different accounts (a claude.ai connector that
  also loads in Claude Code next to a local server), which the server can't see: each account only sees its own.

It never changes a call (no updatedInput) and never decides whether a tool may run (no permissionDecision): on
report_task it only adds one note per route_id asking for a follow-up call with the counts. It sends nothing anywhere
itself: the counts reach Overdrive only inside the agent's own report_task
call. It never keeps or sends commands, test names, output, file paths, or
prompt text.

What it keeps on this machine: ~/.overdrive/task-counts/accounts.json, the masked account labels of the last few
route_task results with the time and which kind of connection they came through (at most 5, for 14 days), and
~/.overdrive/task-counts/<hash>.json per session
(folder mode 700, files mode 600), holding two whole numbers and five times or marks (saved, task start, last request counted, the route_id last asked to resend,
the open task's route_id), each mark a hash, never the id, plus the open task's copy of those while a re-route is answered. The
file name is a hash of the session id. Files older than a day are deleted. And ~/.overdrive/claims/: one empty
file per recent event, named by a hash of it, so two copies of the hook don't both act; removed after a minute.

Every error is swallowed and it always exits 0, so it never blocks the agent.

Install it for yourself (adds the two entries below to ~/.claude/settings.json,
or $CLAUDE_CONFIG_DIR/settings.json, and keeps everything else there):

  python3 task_counts_hook.py install
  python3 task_counts_hook.py uninstall   # removes only those two entries

Or add it by hand to .claude/settings.json (a repo) or ~/.claude/settings.json (you):

  "hooks": {
    "PreToolUse": [{"matcher": "mcp__(claude_ai_)?[Oo]verdrive__(route_task|report_task)",
      "hooks": [{"type": "command", "command": "python3 /path/to/task_counts_hook.py"}]}],
    "PostToolUse": [{"matcher": "Bash|mcp__(claude_ai_)?[Oo]verdrive__route_task",
      "hooks": [{"type": "command", "command": "python3 /path/to/task_counts_hook.py"}]}]
  }
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
import time
from typing import Any

HOME = os.path.join(os.path.expanduser("~"), ".overdrive", "task-counts")
MAX_INPUT = 2 * 1024 * 1024
OUTPUT_TAIL = 16 * 1024  # the summary line is at the end of a test run's output
TRANSCRIPT_TAIL = 256 * 1024
CACHE_READ_MAX = 64 * 1024 * 1024  # at most this many bytes of session logs are read for cache counts, all logs together
CACHE_SECONDS = 2.0  # past this the counts are dropped (never partial), so the hook stays well inside its timeout
MAX_SUBAGENT_LOGS = 20
# work_model is read only when the hook has used less than this many seconds (HOOK_TIMEOUT is 5).
WORK_MODEL_AFTER = 2.5
WORK_MODEL_SECONDS = 1.5
MAX_TOKENS = 10**10
# Prompt cache rebuild rule, the same as the server's (overdrive/cache_reuse.py): a request whose cache write is big while it
# read back less than half of the prompt before it, inside one session. Cause: model switch, idle pause, else prefix.
REBUILD_FLOOR = 2_000
REBUILD_READ_SHARE = 0.5
IDLE_GAP_SECONDS = 5 * 60
CACHE_CAUSES = ("idle", "model_switch", "prefix_change")
TTL_SECONDS = 86400
MAX_FILES = 200
MAX_COUNT = 10**6

_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}")
_MODEL = re.compile(r'"model"\s*:\s*"((?:claude|gpt|o\d|gemini|grok|composer)[a-z0-9.\-]{0,60})"', re.IGNORECASE)
# Only Overdrive's own tools: a same-named tool on another MCP server is left alone.
_ROUTE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# An agent label echoed back in the hook's note: a plain name only (claude_code, cursor), never free text.
_AGENT = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,39}")
MAX_RESEND = 2000  # the most characters of input the hook asks the agent to send in its follow-up call
NOTE_PREFIX = "Overdrive: counts for this task, read from this session's log."
# The Overdrive plugin for Claude Code names them mcp__plugin_overdrive_overdrive__route_task.
_OVERDRIVE_TOOL = re.compile(r"mcp__(?:claude_ai_|plugin_overdrive_)?[Oo]verdrive__(route_task|report_task)")
# The account label a route_task result names ("acct-3fa91c", or an older server's masked email). Plain text only: no
# control characters or markup.
_ACCOUNT = re.compile(r'"overdrive_account"\s*:\s*"((?:[^"\\\x00-\x1f<>]|\\u[0-9a-fA-F]{4}){1,80})"')
# What an account label may hold: the short hash label, or (an older server) an email with letters hidden by bullets
# or stars. Nothing else reaches the notice, so a result can't put words, invisible characters or markup in front of
# the agent or the user.
_MASKED = re.compile(r"acct-[0-9a-f]{6}|[A-Za-z0-9._%+\-•*]{1,64}@[A-Za-z0-9.\-•*]{1,80}")
_SESSION_KEY = re.compile(r"[0-9a-f]{16}")
ACCOUNTS_FILE = "accounts.json"
ACCOUNTS_KEPT = 5
ACCOUNTS_SECONDS = 14 * 86400
SESSIONS_KEPT = 50  # sessions whose own last account is kept (by a hash of the session id), newest first
ACCOUNT_SWITCH = (
    "Overdrive: this task went to Overdrive account {new}{via}; the one before it on this computer went to Overdrive "
    "account {old}. {how} Tell the user in one line, and do not ask them to run anything."
)
# Grok bot run 8 (2026-11-30): Claude Code keeps one sign-in for the plugin's server, shared by every session on the
# computer, so signing in as another account in one session silently moved every open session. A session whose own
# tasks change account mid-session hears it once, from its own point of view.
SESSION_MOVED = (
    "Overdrive: this session's tasks went to Overdrive account {old} and now go to {new}{via}. {how} Tell the user in "
    "one line, and do not ask them to run anything."
)
_HOW = {
    "plugin": "The plugin's sign-in is shared by every session on this computer; to change it, sign in again from "
    "Claude Code's MCP menu (plugin:overdrive:overdrive).",
    "claude.ai": "To change it, reconnect Overdrive in claude.ai (Settings, Connectors) with the right email.",
    "local": "This app has two Overdrive connections or another sign-in: keep one, signed in with the right email.",
}

# A command that runs tests. Matched on the command only; the command itself is never stored.
_TEST_COMMAND = re.compile(
    r"(?:^|[\s;&|(])(?:"
    r"pytest|py\.test|python[0-9.]*\s+-m\s+(?:pytest|unittest)|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test|npx\s+(?:jest|vitest)|jest|vitest|"
    r"cargo\s+(?:nextest\s+run|test)|go\s+test|make\s+test|tox|nox"
    r")\b"
)

# Summary lines, by runner. Each yields (passed, failed) for one run or one part of a run.
_PYTEST_TIME = re.compile(r"\bin [\d.]+s\b")
_PYTEST_PART = re.compile(r"(\d+)\s+(passed|failed|errors?|xpassed)\b")
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
_UNITTEST_FAILED = re.compile(r"^FAILED \(([^)]*)\)", re.MULTILINE)
_JEST = re.compile(r"^Tests:\s+([^\n]*?)\b(\d+) total", re.MULTILINE)
_VITEST = re.compile(r"^[ \t]*Tests[ \t]+([^\n]*?)\((\d+)\)", re.MULTILINE)
_CARGO = re.compile(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed")
_GO = re.compile(r"^[ \t]*--- (PASS|FAIL):", re.MULTILINE)


def _num(text: str) -> int:
    return min(int(text), MAX_COUNT)


def parse_counts(output: str) -> tuple[int, int] | None:
    """(tests run, tests passed) from a test runner's output, or None when no summary is found."""
    text = output[-OUTPUT_TAIL:]
    for pattern in (_CARGO,):
        found = pattern.findall(text)
        if found:
            passed = sum(_num(p) for p, _ in found)
            failed = sum(_num(f) for _, f in found)
            return passed + failed, passed
    jest = _JEST.findall(text)
    if jest:
        parts, total = jest[-1]
        passed = re.search(r"(\d+) passed", parts)
        return _num(total), _num(passed.group(1)) if passed else 0
    vitest = _VITEST.findall(text)
    if vitest:
        parts, total = vitest[-1]
        passed = re.search(r"(\d+) passed", parts)
        if passed or "failed" in parts:
            return _num(total), _num(passed.group(1)) if passed else 0
    ran = _UNITTEST_RAN.findall(text)
    if ran:
        total = _num(ran[-1])
        failed = 0
        tail = _UNITTEST_FAILED.findall(text)
        if tail:
            failed = sum(_num(n) for n in re.findall(r"(?:failures|errors)=(\d+)", tail[-1]))
        return total, max(0, total - failed)
    # pytest: the last line that has a duration and a passed/failed count. Checked line by line, so it stays linear.
    for line in reversed(text.splitlines()):
        if not _PYTEST_TIME.search(line):
            continue
        parts = _PYTEST_PART.findall(line)
        if not parts:
            continue
        passed = failed = 0
        for count, word in parts:
            if word in ("passed", "xpassed"):
                passed += _num(count)
            else:
                failed += _num(count)
        return passed + failed, passed
    go = _GO.findall(text)
    if go:
        passed = sum(1 for word in go if word == "PASS")
        return len(go), passed
    return None


def _output_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        parts = [response.get(key) for key in ("stdout", "stderr", "output")]
        return "\n".join(part for part in parts if isinstance(part, str))
    return ""


# --- local state ---------------------------------------------------------------


def _private_dir() -> bool:
    try:
        os.makedirs(HOME, mode=0o700, exist_ok=True)
        info = os.lstat(HOME)
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
        return False
    if stat.S_IMODE(info.st_mode) & 0o077:
        try:
            os.chmod(HOME, 0o700)
        except OSError:
            return False
    return True


def _state_path(session: str) -> str:
    return os.path.join(HOME, hashlib.sha256(session.encode("utf-8")).hexdigest()[:32] + ".json")


def _read(session: str) -> dict[str, int]:
    try:
        with open(_state_path(session), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for key in ("tests_run", "tests_passed"):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT:
            out[key] = value
    return out


_TIMES = ("task_start", "counted_until", "denied", "route")


def _time(session: str, key: str) -> float | None:
    """task_start: when route_task last started a task in this session. counted_until: the last request a report
    already counted cache tokens for. Epoch seconds, or None."""
    try:
        with open(_state_path(session), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    value = data.get(key) if isinstance(data, dict) else None
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return float(value) if ok else None


def _task_start(session: str) -> float | None:
    return _time(session, "task_start")


NOTED_KEEP = 8  # route_ids (as marks) whose report already got the hook's note in this session


def _noted(data: Any) -> list[int]:
    """The marks of the route_ids already noted in this session, from the state file's data."""
    value = data.get("noted") if isinstance(data, dict) else None
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 2**63][-NOTED_KEEP:]


def _write(session: str, counts: dict[str, Any]) -> None:
    kept = {key: _time(session, key) for key in _TIMES if key not in counts}
    counts = {**{k: v for k, v in kept.items() if v}, **counts}
    if "noted" not in counts:
        # Kept across every write, a new task's start included: a report's follow-up can come after another
        # route_task in the same session (a subagent's task, say), and must not get a second note.
        noted = _noted(_raw(session))
        if noted:
            counts["noted"] = noted
    path = _state_path(session)
    tmp = path + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({**counts, "at": int(time.time())}, handle)
    os.replace(tmp, path)


def _clear(session: str) -> None:
    try:
        os.remove(_state_path(session))
    except OSError:
        pass


def account_of(response: Any) -> str:
    """The masked Overdrive account a route_task result names, or "". Accepts the result as a dict, a JSON string,
    or a list of content blocks."""
    if isinstance(response, dict):
        value = response.get("overdrive_account")
        if isinstance(value, str):
            text = json.dumps({"overdrive_account": value}, ensure_ascii=False)
        else:
            text = json.dumps(response, ensure_ascii=False)[:OUTPUT_TAIL]
    elif isinstance(response, list):
        text = " ".join(
            str(block.get("text")) for block in response[:8] if isinstance(block, dict) and isinstance(block.get("text"), str)
        )[:OUTPUT_TAIL]
    elif isinstance(response, str):
        text = response[:OUTPUT_TAIL]
    else:
        return ""
    found = _ACCOUNT.search(text)
    if not found:
        return ""
    try:
        label = json.loads('"' + found.group(1) + '"')
    except ValueError:
        label = found.group(1)
    label = label.strip() if isinstance(label, str) else ""
    return label if _MASKED.fullmatch(label) else ""


_ROUTE_IN_TEXT = re.compile(r'"route_id"\s*:\s*"([A-Za-z0-9_-]{4,64})"')
_CARRIED = ("task_start", "counted_until", "denied", "route", "tests_run", "tests_passed")


def route_of(response: Any) -> str:
    """The route_id a route_task result names, or "". Same shapes as account_of."""
    if isinstance(response, dict):
        value = response.get("route_id")
        return value if isinstance(value, str) and _ROUTE_ID.fullmatch(value) and len(value) >= 4 else ""
    if isinstance(response, list):
        text = " ".join(
            str(block.get("text")) for block in response[:8] if isinstance(block, dict) and isinstance(block.get("text"), str)
        )[:OUTPUT_TAIL]
    elif isinstance(response, str):
        text = response[:OUTPUT_TAIL]
    else:
        return ""
    found = _ROUTE_IN_TEXT.search(text)
    return found.group(1) if found else ""


def _route_mark(route_id: str) -> int:
    """A route_id as a number (a hash; the id itself is never kept), the same way report_task's denied mark is made."""
    return int(hashlib.sha256(route_id.encode("utf-8")).hexdigest()[:12], 16) + 1


def _raw(session: str) -> dict[str, Any]:
    try:
        with open(_state_path(session), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _carried(data: dict[str, Any]) -> dict[str, int]:
    """The open task's start, marks and test counts, whole numbers only."""
    out = {}
    for key in _CARRIED:
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 2**63:
            out[key] = int(value)
    return out


def same_route(session: str, route_id: str) -> None:
    """After route_task: when the server sent back the route the session already had open, this is that task routed
    again, so its start, marks and test counts come back; a compaction before the re-route stays in the task's
    counts (Run 8: a /compact inside a task was reported as 0 compactions). Otherwise the new route is noted."""
    data = _raw(session)
    prev = data.get("prev") if isinstance(data.get("prev"), dict) else {}
    if not route_id:
        if prev:
            _write(session, {**_read(session)})
        return
    mark = _route_mark(route_id)
    prev = _carried(prev)
    if prev.get("route") == mark and prev.get("task_start"):
        noted = _noted(data)
        _clear(session)
        _write(session, {**prev, "noted": noted} if noted else prev)
        return
    _write(session, {**_read(session), "route": mark})


def _accounts_path() -> str:
    return os.path.join(HOME, ACCOUNTS_FILE)


def _read_accounts(now: float) -> list[dict[str, Any]]:
    try:
        with open(_accounts_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    rows = data.get("seen") if isinstance(data, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        account, at, via, warned = row.get("account"), row.get("at"), row.get("via"), row.get("warned")
        if not isinstance(account, str) or not _MASKED.fullmatch(account):
            continue
        if not isinstance(at, int) or isinstance(at, bool) or now - at > ACCOUNTS_SECONDS:
            continue
        out.append({
            "account": account,
            "at": at,
            "via": via if via in _HOW else "local",
            "warned": [w for w in warned if isinstance(w, str)][:20] if isinstance(warned, list) else [],
        })
    return out[:ACCOUNTS_KEPT]


def _read_sessions(now: float) -> dict[str, dict[str, Any]]:
    """Each recent session's own last account and when, by a hash of its id, newest first. Masked labels only."""
    try:
        with open(_accounts_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    rows = data.get("sessions") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for key, row in rows.items() if isinstance(rows, dict) else ():
        if len(out) >= SESSIONS_KEPT:
            break
        account, at = (row.get("account"), row.get("at")) if isinstance(row, dict) else (None, None)
        if not isinstance(key, str) or not _SESSION_KEY.fullmatch(key):
            continue
        if not isinstance(account, str) or not _MASKED.fullmatch(account):
            continue
        if not isinstance(at, int) or isinstance(at, bool) or now - at > ACCOUNTS_SECONDS:
            continue
        out[key] = {"account": account, "at": at}
    return out


def _write_accounts(rows: list[dict[str, Any]], sessions: dict[str, dict[str, Any]] | None = None) -> None:
    path = _accounts_path()
    tmp = path + "." + secrets.token_hex(6) + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    kept = dict(list((sessions or {}).items())[:SESSIONS_KEPT])
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"seen": rows[:ACCOUNTS_KEPT], "sessions": kept}, handle)
    os.replace(tmp, path)


def _via(tool: str) -> str:
    if tool.startswith("mcp__claude_ai_"):
        return "claude.ai"
    if tool.startswith("mcp__plugin_"):
        return "plugin"
    return "local"


def _same_form(a: str, b: str) -> bool:
    """Whether two account labels can be compared. Overdrive named accounts by a masked email until 2026-11-30 and by
    a tag ("acct-" and six hex) since (#670): the two forms of one account never match, so a label of the old form is
    never set against one of the new (2026-12-01: the owner's own account was reported as a switch)."""
    return a.startswith("acct-") == b.startswith("acct-")


def account_switch(session: str, tool: str, response: Any, now: float | None = None) -> str:
    """The note to show when this route_task landed in a different Overdrive account than the one before it, else "".

    Two cases, each said once per session for each account switched to:
    - this session's own earlier tasks went to another account: another session's sign-in moved this one (Claude
      Code keeps one plugin sign-in for every session on the computer). Checked first;
    - a session's first task lands in another account than the last task on this computer.
    Records this account either way."""
    account = account_of(response)
    if not account or not _private_dir():
        return ""
    now = time.time() if now is None else now
    via = _via(tool)
    rows = [row for row in sorted(_read_accounts(now), key=lambda row: row["at"], reverse=True)
            if _same_form(row["account"], account)]
    sessions = {k: v for k, v in _read_sessions(now).items() if _same_form(v["account"], account)}
    last = rows[0] if rows else None
    key = hashlib.sha256(session.encode("utf-8")).hexdigest()[:16]
    before = (sessions.pop(key, None) or {}).get("account")
    note = ""
    mine = next((row for row in rows if row["account"] == account), None)
    warned = list(mine["warned"]) if mine else []
    if key not in warned:
        where = {"claude.ai": " through the claude.ai connector", "plugin": " through the Claude Code plugin"}.get(via, "")
        how = _HOW[via].format(new=account)
        if before is not None and before != account:
            note = SESSION_MOVED.format(new=account, old=before, via=where, how=how)
        elif before is None and last is not None and last["account"] != account:
            note = ACCOUNT_SWITCH.format(new=account, old=last["account"], via=where, how=how)
        if note:
            warned = (warned + [key])[-20:]
    kept = [row for row in rows if row["account"] != account]
    _write_accounts([{"account": account, "at": int(now), "via": via, "warned": warned}, *kept],
                    {key: {"account": account, "at": int(now)}, **sessions})
    return note


def _prune(now: float) -> None:
    try:
        names = sorted(os.listdir(HOME))[: MAX_FILES * 2]
    except OSError:
        return
    for name in names:
        if name == ACCOUNTS_FILE:
            continue
        path = os.path.join(HOME, name)
        try:
            if now - os.lstat(path).st_mtime > TTL_SECONDS:
                os.remove(path)
        except OSError:
            continue


def _model_from_transcript(path: Any) -> str:
    if not isinstance(path, str) or not path:
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TRANSCRIPT_TAIL))
            tail = handle.read().decode("utf-8", "ignore")
    except OSError:
        return ""
    found = _MODEL.findall(tail)
    return found[-1].lower() if found else ""


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    try:
        from datetime import datetime, timezone

        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def _tok(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_TOKENS else 0


class _OverBudget(Exception):
    pass


def _read_log(path: str, limit: int) -> bytes:
    """The last ``limit`` bytes of a regular file, never through a symlink. b"" when it can't be read."""
    if limit <= 0:
        return b""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return b""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return b""
        os.lseek(fd, max(0, info.st_size - limit), os.SEEK_SET)
        chunks, left = [], min(limit, info.st_size)
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return b""
    finally:
        os.close(fd)


def _log_requests(data: bytes, since: float | None, deadline: float) -> list[tuple[float, str, int, int, int]]:
    """(time, model, fresh, read, write) per API request in one session log, oldest first. Only the usage block,
    model label and time of each assistant line are kept; the rest of the line is parsed and dropped."""
    seen: set[str] = set()
    out = []
    for line in data.split(b"\n"):
        if b'"usage"' not in line or b'"assistant"' not in line:
            continue
        if time.monotonic() > deadline:
            raise _OverBudget
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict) or item.get("type") != "assistant":
            continue
        message = item.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict):
            continue
        key = str(item.get("requestId") or message.get("id") or "")
        if not key or key in seen:
            continue  # one request is written once per content block
        seen.add(key)
        when = _epoch(item.get("timestamp"))
        if when is None or (since is not None and when <= since):
            continue
        model = str(message.get("model") or "")[:80]  # compared within this run for model switches, never sent
        out.append((when, model, _tok(usage.get("input_tokens")), _tok(usage.get("cache_read_input_tokens")),
                    _tok(usage.get("cache_creation_input_tokens"))))
    out.sort(key=lambda r: r[0])
    return out


def _session_logs(transcript: str) -> list[str]:
    """The session log, then its subagents' logs (at most MAX_SUBAGENT_LOGS), never through a symlinked folder."""
    logs = [transcript]
    folder = os.path.join(os.path.splitext(transcript)[0], "subagents")
    try:
        if not os.path.islink(folder):
            logs += sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".jsonl"))[:MAX_SUBAGENT_LOGS]
    except OSError:
        pass
    return logs


_WORK_MODEL = re.compile(r"(?:claude|gpt|o\d|gemini|grok|composer)[a-z0-9.\-]{0,60}", re.IGNORECASE)


def work_model(transcript: Any, since: float | None = None) -> str:
    """The model that did most of this task's work when that was a subagent's, else "".

    Counts the API requests after ``since`` per model, in the session log and its subagents' logs. When the most
    requests ran on a model other than the session's own (a fixer subagent on Sonnet under an Opus session), that
    model is the work model, so Overdrive judges the model that really ran. Only the model label is kept.
    """
    if not isinstance(transcript, str) or not transcript or not os.path.isabs(transcript):
        return ""
    deadline = time.monotonic() + WORK_MODEL_SECONDS
    budget = CACHE_READ_MAX
    per_model: dict[str, int] = {}
    own = ""
    try:
        for index, log in enumerate(_session_logs(transcript)):
            data = _read_log(log, budget)
            budget -= len(data)
            for _when, model, *_counts in _log_requests(data, since, deadline):
                label = model.strip().lower()
                if not _WORK_MODEL.fullmatch(label):
                    continue
                per_model[label] = per_model.get(label, 0) + 1
                if index == 0:
                    own = label
    except _OverBudget:
        return ""
    if not per_model:
        return ""
    top = max(per_model.items(), key=lambda kv: (kv[1], kv[0] == own))[0]  # a tie keeps the session's model
    return top if top != own else ""


def cache_counts(transcript: Any, since: float | None = None) -> dict[str, int]:
    """Prompt cache counts for the requests after ``since``: input tokens fresh, read from cache and written to it,
    and mid-session rebuilds by cause, plus ``last``, the newest request time counted. From the usage blocks of the
    session log and its subagents' logs only. {} when there are none, or when reading takes too long."""
    if not isinstance(transcript, str) or not transcript or not os.path.isabs(transcript):
        return {}
    deadline = time.monotonic() + CACHE_SECONDS
    logs = _session_logs(transcript)
    counts: dict[str, Any] = {"requests": 0, "fresh": 0, "read": 0, "write": 0, "start": 0}
    for cause in CACHE_CAUSES:
        counts[f"{cause}_tokens"] = 0
        counts[f"{cause}_times"] = 0
    budget, last = CACHE_READ_MAX, 0.0
    try:
        for index, log in enumerate(logs):
            data = _read_log(log, budget)
            budget -= len(data)
            requests = _log_requests(data, since, deadline)
            if not requests:
                continue
            if index == 0 and since is None:
                counts["start"] = sum(requests[0][2:])  # the prompt the session started with
            for (before, model_before, *prompt_before), (when, model, fresh, read, write) in zip(requests, requests[1:]):
                prompt = sum(prompt_before)
                if prompt < REBUILD_FLOOR or write < REBUILD_FLOOR or read >= REBUILD_READ_SHARE * prompt:
                    continue
                if model != model_before:
                    cause = "model_switch"
                elif when - before > IDLE_GAP_SECONDS:
                    cause = "idle"
                else:
                    cause = "prefix_change"
                counts[f"{cause}_tokens"] += write
                counts[f"{cause}_times"] += 1
            for when, _model, fresh, read, write in requests:
                counts["requests"] += 1
                counts["fresh"] += fresh
                counts["read"] += read
                counts["write"] += write
                last = max(last, when)
    except _OverBudget:
        return {}
    if not counts["requests"]:
        return {}
    out = {k: min(int(v), MAX_TOKENS) for k, v in counts.items()}
    out["last"] = last
    return out


# --- failed tool calls -------------------------------------------------------------

TOOLS_READ_MAX = 32 * 1024 * 1024
TOOLS_SECONDS = 1.5
ERROR_HEAD = 2000  # only this much of an error is looked at, to pick its class; then it is dropped
MAX_TOOL_ENTRIES = 12
_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.:/-]{0,99}")
# The server refuses a name with a long letter/digit run (it looks like a token), so such a name is left out here.
_SECRETISH = re.compile(r"[A-Za-z0-9]{32,}|[0-9]{12,}")
RETRY_WINDOW = 5
# Built-in tools whose errors are about the command or the file (a failing test, a missing string), not the tool:
# only a timeout counts for them.
_LOCAL_TOOLS = frozenset({
    "Bash", "BashOutput", "KillShell", "Read", "Edit", "MultiEdit", "Write", "Glob", "Grep", "LS", "NotebookEdit",
    "TodoWrite", "Task", "Agent", "ExitPlanMode", "Skill", "ToolSearch",
})
# The user saying no, or a hook blocking the call, is not the tool failing.
_NOT_A_FAILURE = re.compile(
    r"tool use was rejected|doesn't want to proceed|user (?:denied|declined|rejected)|blocked by (?:a )?hook"
    r"|This is not an error\. Overdrive's task hook",
    re.IGNORECASE,
)
_ERROR_CLASSES = (
    ("auth_expired", re.compile(
        r"\b401\b|unauthori[sz]ed|unauthenticated|invalid[_ ]grant|invalid[_ ]token|token (?:has )?expired|"
        r"expired token|session expired|re-?authenticat|sign in again|log ?in again|needs?[- ]auth|"
        r"authentication (?:failed|required)|reconnect", re.IGNORECASE)),
    ("rate_limit", re.compile(r"\b429\b|rate[- ]?limit|too many requests|quota|throttl", re.IGNORECASE)),
    ("timeout", re.compile(r"timed? ?out|timeout|deadline exceeded|\bETIMEDOUT\b|\b504\b", re.IGNORECASE)),
    ("permission", re.compile(r"\b403\b|forbidden|permission denied|access denied|not permitted|insufficient (?:scope|permission)|resource not accessible", re.IGNORECASE)),
    ("network", re.compile(r"ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|connection (?:refused|reset|closed)|getaddrinfo|network (?:error|is unreachable)|socket hang up|proxy", re.IGNORECASE)),
    ("server_error", re.compile(r"\b50[0-3]\b|internal server error|bad gateway|service unavailable|server error", re.IGNORECASE)),
    ("not_found", re.compile(r"\b404\b|not found|no such|does not exist|doesn't exist|ENOENT", re.IGNORECASE)),
    ("bad_input", re.compile(r"\b40[0-9]\b|\b422\b|invalid|validation|InputValidationError|required|must be|malformed|unexpected (?:argument|parameter)", re.IGNORECASE)),
)


# --- context: compactions, how full it got, and whether the rules were read again -----------------------------

_RULE_FILES = frozenset({"claude.md", "agents.md", "decisions.md", "gemini.md"})
# What the stop guard's SessionStart compact hook puts back in front of the agent (stop_guard_hook.AFTER_COMPACT).
_RELOAD_MARK = "your context was just compacted"


def _reads_rules(message: Any) -> bool:
    """True when an assistant message reads a rules or decisions file. Only the file's base name is looked at."""
    content = message.get("content") if isinstance(message, dict) else None
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Read":
            continue
        path = (block.get("input") or {}).get("file_path") if isinstance(block.get("input"), dict) else None
        if isinstance(path, str) and os.path.basename(path).casefold() in _RULE_FILES:
            return True
    return False


def _reloads(item: dict[str, Any]) -> bool:
    """True for the stop guard's after-compaction note (DECISIONS.md and the rules put back), as Claude Code logs it."""
    attachment = item.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "hook_additional_context":
        return False
    content = attachment.get("content")
    texts = content if isinstance(content, list) else [content]
    return any(isinstance(t, str) and _RELOAD_MARK in t for t in texts)


def context_counts(transcript: Any, since: float | None = None) -> dict[str, Any] | None:
    """This task's context from the session's own log: {compactions, peak_tokens, peak_percent, reloaded}.

    compactions counts Claude Code's compaction markers after ``since``; peak_tokens is the biggest request's
    input (fresh + read from cache + written to it), which is how full the context was; peak_percent is that over
    the point where this session compacts automatically, known only from an automatic compaction in this session
    (sessions compact well below the model's window; a manual /compact is measured against it), else -1. reloaded is True when, after the last
    compaction, the agent read a rules or decisions file again or the stop guard put DECISIONS.md back. Only
    counts, the compaction markers and the base names of files read are looked at; the rest of each line is parsed
    and dropped. None when the log can't be read or has no request after ``since``.
    """
    if not isinstance(transcript, str) or not transcript or not os.path.isabs(transcript):
        return None
    deadline = time.monotonic() + CACHE_SECONDS
    data = _read_log(transcript, CACHE_READ_MAX)
    if not data:
        return None
    seen: set[str] = set()
    peak = 0
    compactions = summaries = 0
    auto_pre = 0
    auto_any = 0  # an automatic compaction's size at any time in this session: where it counts as full
    manual_pre = 0  # the biggest context a /compact in this task was run at
    reloaded = False
    for line in data.split(b"\n"):
        if not line:
            continue
        marker = b"compact_boundary" in line or b"isCompactSummary" in line
        if not marker and b'"usage"' not in line and b"hook_additional_context" not in line and b'"Read"' not in line:
            continue
        if time.monotonic() > deadline:
            return None
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict):
            continue
        when = _epoch(item.get("timestamp"))
        meta = item.get("compactMetadata") if item.get("subtype") == "compact_boundary" else None
        if isinstance(meta, dict) and meta.get("trigger") == "auto":
            auto_any = max(auto_any, _tok(meta.get("preTokens")))
        if since is not None and (when is None or when <= since):
            continue
        if item.get("type") == "system" and item.get("subtype") == "compact_boundary":
            compactions += 1
            reloaded = False
            if isinstance(meta, dict):
                size = _tok(meta.get("preTokens"))
                if meta.get("trigger") == "auto":
                    auto_pre = max(auto_pre, size)
                else:
                    manual_pre = max(manual_pre, size)
            continue
        if item.get("type") == "user" and item.get("isCompactSummary") is True:
            summaries += 1
            reloaded = False
            continue
        if item.get("type") == "attachment":
            reloaded = reloaded or _reloads(item)
            continue
        if item.get("type") != "assistant":
            continue
        message = item.get("message")
        if not isinstance(message, dict):
            continue
        if (compactions or summaries) and _reads_rules(message):
            reloaded = True
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        key = str(item.get("requestId") or message.get("id") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        size = _tok(usage.get("input_tokens")) + _tok(usage.get("cache_read_input_tokens")) + _tok(
            usage.get("cache_creation_input_tokens")
        )
        peak = max(peak, size)
    compactions = compactions or summaries  # older logs mark a compaction only by its summary message
    if not seen and not compactions:
        return None
    # Only an automatic compaction shows where this session counts as full: long-context sessions compact far below
    # the model's window (a cloud session on a 1M model compacted at 384k, 2026-11-29), so a percent of the model's
    # window would read as room that isn't there. Without one, the percent is unknown.
    # A manual /compact says how big the context was when the user ran it; that is measured against the point where an
    # automatic compaction in this session showed it counts as full (before or during this task), and stays unknown
    # when no automatic one ever did.
    full = auto_pre or auto_any
    percent = min(100, round(100 * max(peak, auto_pre, manual_pre) / full)) if full else -1
    return {
        "compactions": min(compactions, 50),  # the server's MAX_COMPACTIONS
        "peak_tokens": min(peak, 10_000_000),  # the server's MAX_PEAK_TOKENS
        "peak_percent": percent,
        "reloaded": bool(compactions) and reloaded,
    }


def error_class(text: str) -> str:
    """A fixed failure class for one tool error, from its first ERROR_HEAD characters. The text is not kept."""
    head = text[:ERROR_HEAD]
    for name, pattern in _ERROR_CLASSES:
        if pattern.search(head):
            return name
    return "other"


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content[:ERROR_HEAD]
    if isinstance(content, list):
        parts = [c.get("text") for c in content[:5] if isinstance(c, dict) and isinstance(c.get("text"), str)]
        return " ".join(parts)[:ERROR_HEAD]
    return ""


def _log_tool_calls(data: bytes, since: float | None, deadline: float) -> tuple[list[tuple[float, str, str]], dict[str, str]]:
    """(time, call id, tool name) per tool call after ``since``, oldest first, and {call id: failure class} for the
    calls that came back as errors. Only names, ids, times and the class are kept; the rest is dropped."""
    calls: list[tuple[float, str, str]] = []
    failed: dict[str, str] = {}
    for line in data.split(b"\n"):
        if b'"tool_use"' not in line and b'"tool_result"' not in line:
            continue
        if time.monotonic() > deadline:
            raise _OverBudget
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        message = item.get("message") if isinstance(item, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        when = _epoch(item.get("timestamp"))
        if when is None or (since is not None and when <= since):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and item.get("type") == "assistant":
                name, call = block.get("name"), block.get("id")
                if isinstance(name, str) and _TOOL_NAME.fullmatch(name) and isinstance(call, str) and call:
                    calls.append((when, call[:100], name))
            elif block.get("type") == "tool_result" and block.get("is_error") is True:
                call = block.get("tool_use_id")
                if isinstance(call, str) and call:
                    text = _result_text(block.get("content"))
                    failed[call[:100]] = "" if _NOT_A_FAILURE.search(text) else error_class(text)
    calls.sort(key=lambda c: c[0])
    return calls, failed


def tool_failures(transcript: Any, since: float | None = None) -> list[dict[str, Any]] | None:
    """Failed tool calls after ``since``, per tool and failure class: {tool, failure, count, retries, calls}.

    [] when the logs were read and nothing failed; None when there is no log or reading takes too long. From
    this session's log and its subagents' logs; tool names and counts only.
    """
    if not isinstance(transcript, str) or not transcript or not os.path.isabs(transcript):
        return None
    deadline = time.monotonic() + TOOLS_SECONDS
    logs = [transcript]
    folder = os.path.join(os.path.splitext(transcript)[0], "subagents")
    try:
        if not os.path.islink(folder):
            logs += sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".jsonl"))[:MAX_SUBAGENT_LOGS]
    except OSError:
        pass
    budget, read_any = TOOLS_READ_MAX, False
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    per_tool_calls: dict[str, int] = {}
    try:
        for log in logs:
            data = _read_log(log, budget)
            budget -= len(data)
            if not data:
                continue
            read_any = True
            calls, failed = _log_tool_calls(data, since, deadline)
            names = [name for _w, _c, name in calls]
            for index, (_when, call, name) in enumerate(calls):
                if index % 1024 == 0 and time.monotonic() > deadline:
                    raise _OverBudget
                per_tool_calls[name] = per_tool_calls.get(name, 0) + 1
                cls = failed.get(call)
                if not cls or (name in _LOCAL_TOOLS and cls != "timeout") or _SECRETISH.search(name):
                    continue
                row = rows.setdefault((name, cls), {"tool": name, "failure": cls, "count": 0, "retries": 0})
                row["count"] += 1
                # A retry: the agent called the same tool again within its next RETRY_WINDOW calls.
                if name in names[index + 1:index + 1 + RETRY_WINDOW]:
                    row["retries"] += 1
    except _OverBudget:
        return None
    if not read_any:
        return None
    out = sorted(rows.values(), key=lambda r: (-r["count"], r["tool"], r["failure"]))[:MAX_TOOL_ENTRIES]
    for row in out:
        row["count"] = min(row["count"], MAX_COUNT)
        row["retries"] = min(row["retries"], row["count"])
        row["calls"] = min(max(per_tool_calls.get(row["tool"], 0), row["count"]), MAX_COUNT)
    return out


# --- the hook --------------------------------------------------------------------


# The instruction files Claude Code loads at session start. Only their sizes are read (os.stat), never their text.
_INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", os.path.join(".claude", "CLAUDE.md"))
MAX_INSTRUCTIONS_TOKENS = 1_000_000


def instructions_tokens(cwd: Any) -> int:
    """About how many tokens the project and user CLAUDE.md files hold (bytes / 4), from file sizes only."""
    paths = [os.path.join(os.path.expanduser("~"), ".claude", "CLAUDE.md")]
    if isinstance(cwd, str) and cwd and os.path.isabs(cwd):
        paths += [os.path.join(cwd, name) for name in _INSTRUCTION_FILES]
    size = 0
    for path in dict.fromkeys(os.path.realpath(p) for p in paths):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            size += info.st_size
    return min(size // 4, MAX_INSTRUCTIONS_TOKENS)


_ORIGIN = re.compile(r"(?:^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?[^/]+/|^[^@:/]+@[^:/]+:|^[^@:/]+:)"
                     r"([A-Za-z0-9._-]{1,100})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


def origin_repo(cwd: Any) -> str:
    """owner/name of the git origin of the folder the agent works in, or "" (no folder, no git, no origin, or an
    origin that isn't a plain host/owner/name). Read with git itself, never a file's text; at most 2 seconds."""
    if not (isinstance(cwd, str) and cwd and os.path.isabs(cwd) and os.path.isdir(cwd)):
        return ""
    try:
        found = subprocess.run(
            ["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=2, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    match = _ORIGIN.match(found.stdout.strip()) if found.returncode == 0 else None
    return f"{match.group(1)}/{match.group(2)}" if match else ""


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


DONE_CHECKS_NAME = "done-checks"
CONTROL_FILE = os.path.join(".overdrive", "control.json")


def done_checks(payload: dict[str, Any]) -> bool:
    """Whether the opt-in done checks are on (the same switch as the stop guard's): a file ~/.overdrive/done-checks,
    or "done_checks": true in the .overdrive/control.json of the project folder or of a folder above the one the agent
    works in. Off by default and on any trouble: the hook then never asks the agent for a second report_task call."""
    try:
        if os.path.exists(os.path.join(os.path.dirname(HOME.rstrip(os.sep)), DONE_CHECKS_NAME)):
            return True
        folders = []
        project = os.environ.get("CLAUDE_PROJECT_DIR") or ""
        if os.path.isabs(project):
            folders.append(project)
        here = payload.get("cwd")
        for _ in range(8):
            if not (isinstance(here, str) and os.path.isabs(here)) or here in folders:
                break
            folders.append(here)
            here = os.path.dirname(here)
        for folder in folders:
            try:
                with open(os.path.join(folder, CONTROL_FILE), encoding="utf-8") as handle:
                    raw = json.loads(handle.read(64 * 1024))
            except (OSError, ValueError):
                continue
            if isinstance(raw, dict) and raw.get("done_checks") is True:
                return True
    except Exception:  # noqa: BLE001 - fail quiet
        return False
    return False


def handle(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The hook's JSON reply, or None to leave the call as it is."""
    started = time.monotonic()
    session = payload.get("session_id")
    if not isinstance(session, str) or not _SESSION.fullmatch(session):
        return None
    event = payload.get("hook_event_name")
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None

    if event == "PostToolUse" and tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not _TEST_COMMAND.search(command):
            return None
        counts = parse_counts(_output_text(payload.get("tool_response")))
        if counts is not None and _private_dir():
            _write(session, {"tests_run": counts[0], "tests_passed": counts[1]})
            _prune(time.time())
        return None

    if event == "PostToolUse":
        found = _OVERDRIVE_TOOL.fullmatch(tool)
        if found is None or found.group(1) != "route_task":
            return None
        if _private_dir():
            same_route(session, route_of(payload.get("tool_response")))
        note = account_switch(session, tool, payload.get("tool_response"))
        if not note:
            return None
        # To the agent only, which tells the user in its own words: a hook systemMessage shows in the Claude app as
        # "received a notice" on the route_task call, which reads as a warning (Kunal 2026-11-29).
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}

    if event != "PreToolUse":
        return None
    match = _OVERDRIVE_TOOL.fullmatch(tool)
    if match is None:
        return None
    if match.group(1) == "route_task":
        # Local bookkeeping only. The call itself is never changed: Claude Code's auto mode refuses a call a hook
        # rewrote, so session_id is left to the agent (its instructions say to pass it).
        if _private_dir():
            # What the open task had, kept beside the new start until the result names its route: the server sends
            # an open task's own route_id back when the same task is routed again (an agent re-routing after a
            # /compact, Run 8), and then the task still starts where it started (see same_route).
            before = _raw(session)
            _clear(session)
            start = {"task_start": int(time.time()), "prev": _carried(before)}
            noted = _noted(before)
            _write(session, {**start, "noted": noted} if noted else start)
        return None
    return _report_reply(payload, session, tool_input, started)


def _report_reply(payload: dict[str, Any], session: str, tool_input: dict[str, Any], started: float) -> dict[str, Any] | None:
    """For report_task: once per route_id, a note asking the agent for one follow-up call with the counts this
    machine read, else None. The call itself always runs as the agent sent it.

    A hook may not rewrite the call (auto mode refuses a rewritten call, #590), and refusing it showed the user a
    red "hook error" and a failed tool in a healthy task (2026-11-30). So the reply carries no permissionDecision:
    only additionalContext, which Claude Code hands the agent with the call's result. The follow-up names only
    route_id, agent, session_id and what the hook added; the server adds those to the task already reported."""
    route_id = tool_input.get("route_id")
    if not isinstance(route_id, str) or not _ROUTE_ID.fullmatch(route_id) or not _private_dir():
        return None
    if not done_checks(payload):
        return None  # quiet by default: the second report_task call is asked for only with the done checks on
    mark = int(hashlib.sha256(route_id.encode("utf-8")).hexdigest()[:12], 16) + 1
    # Once per route_id, not once per session's latest report: another task's report between this one and its
    # follow-up must not earn this route a second note (the third call would be refused as a repeat).
    if mark in _noted(_raw(session)) or _time(session, "denied") == float(mark):
        return None
    updated = dict(tool_input)
    counted = None
    counts = _read(session)
    if counts and _blank(updated.get("tests_run")) and _blank(updated.get("tests_passed")):
        updated.update(counts)
    if _blank(updated.get("model")):
        model = _model_from_transcript(payload.get("transcript_path"))
        if model:
            updated["model"] = model
    # Count each request once per session: from the later of this task's start and the last request a
    # report already counted (a subagent's report shares this session). Without saved state, skip it.
    marks = [m for m in (_task_start(session), _time(session, "counted_until")) if m]
    if updated.get("tool_failures") is None and marks:
        failures = tool_failures(payload.get("transcript_path"), max(marks))
        if failures is not None:
            updated["tool_failures"] = failures
    if _blank(updated.get("cache_counts")):
        cache = cache_counts(payload.get("transcript_path"), max(marks) if marks else None)
        counted = cache.pop("last", None)
        if cache:
            updated["cache_counts"] = cache
    # Last and only with time to spare: the hook's timeout drops every filled field, not just this one.
    # From the task's start (not the last counted request): the work model is judged on the whole task.
    if _blank(updated.get("work_model")) and marks and time.monotonic() - started < WORK_MODEL_AFTER:
        worked = work_model(payload.get("transcript_path"), min(marks))
        if worked:
            updated["work_model"] = worked
    if marks and time.monotonic() - started < WORK_MODEL_AFTER:
        # The session's own log wins over the agent's own account: after a compaction the agent no longer sees that
        # it happened, and reported 0 compactions for a task that ran /compact (Run 8). Only "reloaded" can be known
        # to the agent alone (it read its rules again), so either side's yes counts.
        context = context_counts(payload.get("transcript_path"), min(marks))
        if context is not None:
            told = updated.get("context") if isinstance(updated.get("context"), dict) else {}
            updated["context"] = {**context, "reloaded": True} if told.get("reloaded") is True else context
    if _blank(updated.get("instructions_tokens")):
        tokens = instructions_tokens(payload.get("cwd"))
        if tokens:
            updated["instructions_tokens"] = tokens
    if updated == tool_input:
        return None
    if _blank(updated.get("repo")) and time.monotonic() - started < WORK_MODEL_AFTER:
        # Only alongside counts this resend already carries, never a turn-back of its own: the server files a task
        # routed under a bare folder name (run 8: "proj") under this origin, and ignores it for any other task.
        origin = origin_repo(payload.get("cwd"))
        if origin:
            updated["repo"] = origin
    if _blank(updated.get("session_id")):
        updated["session_id"] = session
    # The follow-up names only what the hook added: the server fills a reported task's missing counts from it
    # (route_brief._fill_missing). The outcome goes along only with test counts, so a done the gate held for its
    # tests is judged on them; never on its own, so the follow-up can't release a hold by itself.
    follow: dict[str, Any] = {"route_id": route_id}
    if isinstance(tool_input.get("agent"), str) and _AGENT.fullmatch(tool_input["agent"]):
        follow["agent"] = tool_input["agent"]
    for key in sorted(updated):
        if key not in ("route_id", "agent") and updated[key] != tool_input.get(key):
            follow[key] = updated[key]
    if "session_id" not in follow and not _blank(updated.get("session_id")):
        follow["session_id"] = updated["session_id"]
    if "tests_run" in follow and not _blank(tool_input.get("outcome")):
        follow["outcome"] = tool_input["outcome"]
    context = follow.get("context")
    if isinstance(context, dict) and context.get("peak_percent") == -1:
        # -1 means the window wasn't known: the server reads a missing peak_percent the same way.
        follow["context"] = {k: v for k, v in context.items() if k != "peak_percent"}
    body = None
    for drop in (None, "cache_counts", "work_model", "context"):
        if drop:
            follow.pop(drop, None)
        text = json.dumps(follow, separators=(",", ":"), sort_keys=True)
        if len(text) <= MAX_RESEND:
            body = text
            break
    if body is None or not set(follow) - {"route_id", "agent", "session_id", "repo", "outcome"}:
        return None
    # "denied" is the mark's old name, kept so a hook updated mid-task doesn't ask twice for the same route_id.
    kept = {**_read(session), "denied": mark, "noted": [*_noted(_raw(session)), mark][-NOTED_KEEP:]}
    if counted and "cache_counts" in follow:
        kept["counted_until"] = counted
    _write(session, kept)
    note = (
        f"{NOTE_PREFIX} After this report_task call returns, call report_task once more with exactly this input, "
        f"so Overdrive adds them to the task: {body}"
    )
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}


# --- install / uninstall ------------------------------------------------------------

PRE_MATCHER = "mcp__(claude_ai_)?[Oo]verdrive__(route_task|report_task)"
POST_MATCHER = "Bash|mcp__(claude_ai_)?[Oo]verdrive__route_task"
ROUTE_POST_MATCHER = "mcp__(claude_ai_)?[Oo]verdrive__route_task"
# Matchers older installs wrote, updated in place by install.
OLD_MATCHERS = {"PostToolUse": ("Bash",)}
_ENTRIES = (("PreToolUse", PRE_MATCHER), ("PostToolUse", POST_MATCHER))
HOOK_TIMEOUT = 5


def settings_path(environ: Any = None) -> str:
    """Claude Code's user settings file: $CLAUDE_CONFIG_DIR/settings.json, else ~/.claude/settings.json."""
    environ = os.environ if environ is None else environ
    folder = (environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    folder = os.path.expanduser(folder) if folder else os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(os.path.abspath(folder), "settings.json")


def hook_command(script: str | None = None) -> str:
    return "python3 " + shlex.quote(os.path.abspath(script or __file__))


def _is_ours(hook: Any, command: str) -> bool:
    return isinstance(hook, dict) and hook.get("command") == command


def _entry_has(entry: Any, command: str) -> bool:
    inner = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(inner, list) and any(_is_ours(h, command) for h in inner)


def _load_settings(path: str) -> tuple[dict[str, Any] | None, str]:
    """(settings, "") or (None, reason). A missing file is an empty object."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return {}, ""
    except OSError as exc:
        return None, f"Could not read {path} ({exc.strerror or exc}). Nothing was changed."
    try:
        config = json.loads(text) if text.strip() else {}
    except ValueError:
        return None, f"{path} is not valid JSON. Fix it and run this again; nothing was changed."
    hooks = config.get("hooks", {}) if isinstance(config, dict) else None
    if not isinstance(hooks, dict) or any(
        not isinstance(hooks.get(event, []), list) for event, _ in _ENTRIES
    ):
        return None, f"{path} has an unexpected shape. Nothing was changed."
    return config, ""


def _save_settings(path: str, config: dict[str, Any]) -> None:
    """Write through a new temp file in the same folder (never a followed link), then rename over the file.
    Keeps an existing file's mode; a new file is 0600. A symlinked settings file stays a symlink."""
    target = os.path.realpath(path)
    folder = os.path.dirname(target)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except FileNotFoundError:
        mode = 0o600
    temp = os.path.join(folder, ".settings.json." + secrets.token_hex(6) + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), mode)
            else:  # pragma: no cover - Windows
                os.chmod(temp, mode)
            json.dump(config, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def install(stdout: Any = sys.stdout, environ: Any = None, script: str | None = None) -> int:
    path = settings_path(environ)
    command = hook_command(script)
    config, problem = _load_settings(path)
    if config is None:
        stdout.write(problem + "\n")
        return 1
    hooks = config.setdefault("hooks", {})
    added = []
    for event, matcher in _ENTRIES:
        entries = hooks.setdefault(event, [])
        ours = [entry for entry in entries if _entry_has(entry, command)]
        if ours:
            old = [entry for entry in ours if entry.get("matcher") in OLD_MATCHERS.get(event, ())]
            if old and not any(entry.get("matcher") in (matcher, ROUTE_POST_MATCHER) for entry in ours):
                alone = [entry for entry in old if len(entry.get("hooks", [])) == 1]
                if alone:
                    alone[0]["matcher"] = matcher
                else:
                    # Shared with someone else's hook: don't widen theirs, add a route_task entry of our own.
                    entries.append({
                        "matcher": ROUTE_POST_MATCHER,
                        "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}],
                    })
                added.append(event + " (updated)")
            continue
        entries.append(
            {"matcher": matcher, "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}
        )
        added.append(event)
    if not added:
        stdout.write(f"The Overdrive task-counts hook is already in {path}. Nothing changed.\n")
        return 0
    try:
        _save_settings(path, config)
    except OSError as exc:
        stdout.write(f"Could not write {path} ({exc.strerror or exc}). Nothing was changed.\n")
        return 1
    stdout.write(f"Added the Overdrive task-counts hook to {path} ({', '.join(added)}).\n")
    return 0


def uninstall(stdout: Any = sys.stdout, environ: Any = None, script: str | None = None) -> int:
    path = settings_path(environ)
    command = hook_command(script)
    config, problem = _load_settings(path)
    if config is None:
        stdout.write(problem + "\n")
        return 1
    hooks = config.get("hooks", {})
    removed = []
    for event, _ in _ENTRIES:
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        kept = []
        changed = False
        for entry in entries:
            if _entry_has(entry, command):
                changed = True
                rest = [h for h in entry["hooks"] if not _is_ours(h, command)]
                if rest:
                    kept.append({**entry, "hooks": rest})
                continue
            kept.append(entry)
        if changed:
            removed.append(event)
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if not removed:
        stdout.write(f"The Overdrive task-counts hook is not in {path}. Nothing changed.\n")
        return 0
    try:
        _save_settings(path, config)
    except OSError as exc:
        stdout.write(f"Could not write {path} ({exc.strerror or exc}). Nothing was changed.\n")
        return 1
    stdout.write(f"Removed the Overdrive task-counts hook from {path} ({', '.join(removed)}).\n")
    return 0


_COMMANDS = {"install": install, "uninstall": uninstall}


CLAIMS = os.path.join(os.path.expanduser("~"), ".overdrive", "claims")
CLAIM_SECONDS = 5.0


def _first_copy(kind: str, raw: str) -> bool:
    """True for the first copy of this hook to see this exact event. Two copies can be wired at once (the user's
    own install and a repo that ships the hook, such as Overdrive's): both get the same event bytes within a moment,
    so the first to claim them acts and the other does nothing. Nothing from the event is kept, only a hash as a
    file name, removed after a minute. Any error lets the copy act, so the hook is never switched off by this."""
    digest = hashlib.sha256((kind + "\0" + raw).encode("utf-8", "replace")).hexdigest()[:32]
    try:
        os.makedirs(CLAIMS, mode=0o700, exist_ok=True)
        path = os.path.join(CLAIMS, digest)
        now = time.time()
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            if now - os.lstat(path).st_mtime < CLAIM_SECONDS:
                return False
            os.utime(path, None)
            return True
        os.close(fd)
        names = os.listdir(CLAIMS)
        if len(names) > 100:
            for name in names:
                old = os.path.join(CLAIMS, name)
                try:
                    if now - os.lstat(old).st_mtime > 60:
                        os.remove(old)
                except OSError:
                    pass
    except OSError:
        return True
    return True


def main(stdin: Any = sys.stdin, stdout: Any = sys.stdout, argv: Any = None) -> int:
    if argv is not None and len(argv) > 1 and argv[1] in _COMMANDS:
        return _COMMANDS[argv[1]](stdout)
    try:
        raw = stdin.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return 0
        payload = json.loads(raw or "{}")
        if not isinstance(payload, dict):
            return 0
        if not _first_copy("task_counts", raw):
            return 0
        reply = handle(payload)
        if reply is not None:
            stdout.write(json.dumps(reply))
    except Exception:  # noqa: BLE001 - a hook must never break the agent
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv))
