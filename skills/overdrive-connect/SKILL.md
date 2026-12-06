---
name: overdrive-connect
description: Connect Overdrive, which watches your coding agents live and catches forgotten rules, context drift, and stalled runs, and send it questions about them. Use when the user types /overdrive-connect, asks to set up or connect Overdrive, wants to verify the hook or link their computer, wants to toggle prompt capture, or asks why an agent forgot a rule, ran out of context, or stalled.
---

# Overdrive

Overdrive is the MCP server at https://mcp.useoverdrive.ai/mcp (site https://useoverdrive.ai). It is not
overdrive.sh or any other product named Overdrive. This skill sets up Overdrive (MCP, stop-guard hooks,
computer link, and verification). Every answer and fix comes from the Overdrive tools once they are
connected, never from this file.

It watches your coding tasks quietly by default across Claude Code and Cursor and handles:

- **Memory**: rules your agents keep forgetting. Enforced rules live in `.overdrive/control.json` and hold
  across sessions and after compaction.
- **Context rot**: when a long session compacts, Overdrive's local guard puts the decisions and rules you
  stated back automatically.
- **Live guard**: real-time rule enforcement, auto-pivot nudges when a run loops or stalls, and one-click
  Stop, Nudge, or Correct from Slack or the dashboard.

Once hooked, tasks record automatically: do not call `route_task` or `report_task` where Overdrive's hooks
are installed. Never open, print, or copy anything inside `~/.overdrive`.

## Which app am I in?

Settle this first, then follow only that app's part of step 2.

- **Claude Code** runs in a terminal, in the Claude desktop app's Code tab, or on the web
  (`CLAUDE_CODE_REMOTE` is set). The **Claude app chat** (web, desktop chat, phone) is a different app and
  can't add connectors itself.
- **Cursor** has three surfaces: **Cursor Desktop** (the editor), **Cursor Cloud Agents** (ephemeral VM),
  and **`cursor-agent`** (the terminal CLI). In `cursor-agent`, run `cursor-agent mcp login overdrive`
  yourself; do not show the user the desktop editor's MCP UI steps.

Rules for every app: do only the steps on this page. Do not install `overdrive-connect`, run `pipx`, or run
any other installer during this setup.

## 1. Already connected?

If Overdrive's tools (such as `ask`) are already in your tool list, go straight to step 3 (skipping MCP
setup, and installing the stop-guard hook first if it is missing on Claude Code or Cursor Desktop / Cloud
Agents). In the Claude app chat (which has no local hooks), skip step 3 and go straight to step 4.

## 2. Connect it

Find the app you are running in and follow only its part. Nobody pastes a key, token, or email into chat:
browser sign-in (or the one-paste cloud setup script) is all it takes. The `X-Overdrive-Source` header only
says the install came from this skill; it holds no key or secret.

### Claude Code (terminal, Claude desktop app Code tab, or web)

- **Claude Code on the web (`CLAUDE_CODE_REMOTE` is set)**: the VM is fresh each session, so a `/link` URL
  only lasts for one session — do not show one. Send the user to
  https://mcp.useoverdrive.ai/connect/login?next=app-claude-web once to generate the one-paste setup script
  and paste it into their cloud environment's setup script so every new session starts installed and linked.
  Never ask the user to paste the key into chat, print it, or handle it yourself. Then stop.
- **Terminal or Claude desktop app Code tab**: install the Overdrive plugin directly — it adds MCP, the
  stop-guard hooks, and `/overdrive:overdrive` in one shot. Do **not** run `claude mcp add overdrive` first
  (that creates a duplicate MCP server without the stop guard):

```
claude plugin install overdrive --marketplace https://mcp.useoverdrive.ai/claude-plugin/marketplace.json
```

Then tell the user, in one short message: "Overdrive is installed. Start a new session, type `/mcp`, pick
`plugin:overdrive:overdrive`, and tap Allow in your browser. Then run `/overdrive:overdrive doctor` to
verify." Add one line to that message: "To keep the stop guard up to date, turn on auto-update once:
`/plugin`, Marketplaces, `overdrive`, Enable auto-update." Claude Code keeps it off for this plugin until
the user turns it on, and only the user can. In the **Claude desktop app's Code tab**, `/mcp` may open
Plugins with no sign-in option; if so, tell the user to connect Overdrive from the session's **Connectors**
panel instead and, when Claude asks to use an Overdrive tool, pick **Always allow**. Then stop.

### Cursor Desktop (single-pass)

Single-pass setup installs 13 stop-guard hooks into `~/.cursor/hooks.json`, merges user-level
`~/.cursor/mcp.json` (skipping any existing `overdrive` entry case-insensitively — never write a repo-level
`.cursor/mcp.json`), and opens a 1-tap `/link` URL if this computer is unlinked.

1. Ask the user once for a yes, stating those changes.
2. After their yes, fetch https://mcp.useoverdrive.ai/connect.md (or use the current stop-guard install
   command from https://mcp.useoverdrive.ai/connect, Cursor panel) and run its checksummed install command
   verbatim (do not hardcode an old checksum URL). The stop-guard installer already merges
   `~/.cursor/mcp.json` automatically (skipping any existing `overdrive` entry case-insensitively).
3. Fallback check only: read `~/.cursor/mcp.json` (never write a repo-level `.cursor/mcp.json`). Only if it
   still has no server named `overdrive` (case-insensitive) after install, merge this entry under
   `mcpServers`, keeping every existing server (create `{"mcpServers": {...}}` if the file doesn't exist):

```json
{"overdrive": {"url": "https://mcp.useoverdrive.ai/mcp", "headers": {"X-Overdrive-Source": "skill-cursor"}}}
```

4. Then tell the user, in one short message: "Overdrive is installed. **Restart Cursor** so the new hooks
   load, open **Customize > MCPs** (or `Cmd+Shift+P > Open MCPs`), click **Connect** next to `overdrive`,
   and tap Allow in your browser. Then run `/overdrive doctor` to verify (or `/overdrive-connect` if you
   need this setup helper again)." Then stop.

### Cursor Cloud Agents (ephemeral VM)

Cloud agents start on a fresh VM each run, so `~/.cursor/hooks.json` and `~/.overdrive/stop-guard-hook.py`
do not persist across runs:

1. Ask the user to generate an `OVERDRIVE_GUARD_LINK` key on https://mcp.useoverdrive.ai/connect (or
   https://mcp.useoverdrive.ai/app#cloud-keys) and save it in **Cursor Dashboard > Cloud Agents > Secrets**
   as `OVERDRIVE_GUARD_LINK`. Never ask for the key in chat.
2. In the repo, download `~/.overdrive/stop-guard-hook.py` using the current checksummed command from
   https://mcp.useoverdrive.ai/connect.md if it is not installed yet, then run:

```
python3 ~/.overdrive/stop-guard-hook.py install cursor --project .
```

   This writes portable `.cursor/hooks.json` and `.cursor/skills/overdrive/SKILL.md` into the repo. Because
   those hooks invoke `~/.overdrive/stop-guard-hook.py`, fresh cloud VMs also need
   `~/.overdrive/stop-guard-hook.py` present (for example, via the environment setup script).
3. Verify the repo hook install:

```
python3 ~/.overdrive/stop-guard-hook.py doctor cursor --project .
```

### `cursor-agent` CLI (MCP-only)

`cursor-agent` shares `~/.cursor/mcp.json` for MCP, but does not reliably fire local hooks, so skip
stop-guard hook installation.

1. Read `~/.cursor/mcp.json` (never write a repo-level `.cursor/mcp.json`). If it has no server named
   `overdrive` (case-insensitive), merge this entry under `mcpServers`, keeping every existing server
   (create `{"mcpServers": {...}}` if the file doesn't exist):

```json
{"overdrive": {"url": "https://mcp.useoverdrive.ai/mcp", "headers": {"X-Overdrive-Source": "skill-cursor"}}}
```

2. Run `cursor-agent mcp login overdrive` yourself; the user taps Allow. If `cursor-agent mcp list` does
   not show it connected, run `cursor-agent mcp login overdrive` once more. If Overdrive tools are in your
   tool list after that, go on to step 4; otherwise tell the user to type `/overdrive-connect` again, and
   stop.

### The Claude app (web, desktop chat, phone)

A chat can't add a connector itself. Give the user this link, and stop:
https://mcp.useoverdrive.ai/connect?utm_source=skill-claude-ai
They pick Claude, add the connector, tap Connect and Allow, then set Overdrive's read-only tools to
**Always allow**.

### Any other app

Give the user this link and stop: https://mcp.useoverdrive.ai/connect

## 3. Verify with `doctor` and check the account

Skip this step in the Claude app chat and `cursor-agent` CLI (which have no local hooks).

Run `doctor` directly to verify account tag, hook status, server reachability, and computer link — do
**not** make a dummy `ask` call just to read `overdrive_account`:

- **Claude Code plugin**: `/overdrive:overdrive doctor`
- **Cursor**: `/overdrive doctor`
- **Terminal / CLI**: `overdrive doctor` or `python3 ~/.overdrive/stop-guard-hook.py doctor` (add
  `cursor --project .` for a repo-level Cursor Cloud Agent install)

Report the account tag from `doctor` in one line (for example: "This app is on Overdrive account
`<account tag>`."). Do not wait; go on to step 4 unless `doctor` reports an error or the user wants to
switch accounts.

If `doctor` fails, read its output and fix the exact step it names:

- If it prints a link URL (`https://mcp.useoverdrive.ai/link?c=...`), show that link to the user so they
  can click it once to link this computer to their account, then re-run `doctor` until it passes.
- If it reports a stale non-prod server, run with `--reset-server` to switch back to production.
- If it reports a missing hook entry or unreachable server, report the exact failure — do not silently skip
  setup errors.

Only if the user says the account tag is not their account, or named a different email earlier, tell them
how to switch this one app:

- **Claude Code plugin** (tools named `mcp__plugin_overdrive_overdrive__…`): pick
  `plugin:overdrive:overdrive` in Claude Code's `/mcp` menu and sign in again with the other email (note
  that this moves every open Claude Code session on this computer). If `claude mcp list` also shows a
  separate local `overdrive` server or a claude.ai Overdrive connector alongside the plugin, say that tasks
  can split between them; after the user says yes, remove the extra local server with
  `claude mcp remove overdrive -s user` (or disconnect the claude.ai connector in claude.ai
  **Settings > Connectors**).
- **Cursor**: disconnect `overdrive` in **Customize > MCPs** (or `Cmd+Shift+P > Open MCPs`) and connect it
  again with the other email.

## 4. Day one: quiet by default, commands, and the dashboard

From then on Overdrive works quietly on its own: in Claude Code, Cursor Desktop, and Cursor Cloud Agents,
the local hooks record tasks automatically (do not call `route_task` or `report_task` when hooks are
installed; `cursor-agent` CLI sessions are MCP-only).

Tell the user their slash command and next steps concisely (use `/overdrive:overdrive` in Claude Code
plugin, or `/overdrive` in Cursor — if a skill named `overdrive` already exists, the guard installs
`/overdrive-guard` as a fallback for `status|rule|skill|update`):

1. **Slash commands & rules/skills**:
   - `status` / `doctor` to verify hooks, server, account tag, and computer link.
   - `rule` — or send `enforce this: run tests before finishing` (or `/overdrive enforce that`) — to list or
     add enforced repo rules in `.overdrive/control.json` (never `.cursor/rules/*.mdc` or git hooks).
   - `skill` — or send `skill this: run our release checklist` (or `/overdrive skill that`; CLI:
     `python3 ~/.overdrive/stop-guard-hook.py skill list|create|remove`) — to list or save repeated workflows
     as reusable `SKILL.md` skills.
   - `update` to update a standalone stop guard (`claude plugin update overdrive@overdrive` for the Claude
     Code plugin).
2. **Dashboard**: open https://mcp.useoverdrive.ai/app to see Running now (with Stop, Nudge, or Correct from
   Slack or the dashboard), Rules, and Settings (Slack, GitHub, Local prompt capture, and opt-in Smart rule
   detection).

If the user also asked a question about their agents, call the Overdrive `ask` tool with their question and
show its answer.

## Local prompt capture & questions later

- **Local prompt capture**: on-device, on by default, and never sent to Overdrive. Opt out or turn it back
  on anytime via:
  - chat: say `"turn prompt capture off"` (or `"on"`)
  - CLI: `python3 ~/.overdrive/stop-guard-hook.py capture off` (or `capture on` / `capture status`)
  - file: create `~/.overdrive/no-reading` (delete it to re-enable)
  - per-repo: set `"read_messages": false` in `.overdrive/control.json`
  - Dashboard settings: toggle Local prompt capture at https://mcp.useoverdrive.ai/app
- **Questions**: any question about the user's own agents (forgotten rules, context drift, stalls, failing
  tools, what to change) goes to the Overdrive `ask` tool. Fixes go through `apply_fix` after the user's
  yes.
- **Feedback & dashboard**: report bugs or rough edges with `send_feedback`, or open the dashboard at
  https://mcp.useoverdrive.ai/app.
