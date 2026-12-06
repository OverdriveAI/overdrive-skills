# overdrive-skills

Agent skills for [Overdrive](https://useoverdrive.ai), a quiet-by-default local stop guard and live dashboard for AI coding agents.

## What Overdrive does

Overdrive runs local stop-guard hooks beside your coding agent to keep long and autonomous runs on track:

- **Enforces repo rules and checks**: holds finish until checks in `.overdrive/control.json` pass, and blocks rule violations with the rule and date cited. Add rules anytime with `enforce this: run tests before finishing` or `/overdrive enforce that`.
- **Restores decisions after compaction**: keeps decisions and rules you stated on-device and puts them back automatically when a long session compacts.
- **Nudges and stops looping runs**: detects stalled or looping agents, auto-pivots them to recover, and sends Slack alerts with one-click **Nudge to pivot**, **Stop it**, and **Let it run** controls (plus live Stop and Correct in the dashboard).
- **Records tasks automatically**: once hooks are installed, task counts record quietly in the background without calling `route_task` or `report_task`.

## Install

Install the skill with the Skills CLI:

```bash
npx skills add OverdriveAI/overdrive-skills
```

Then run `/overdrive-connect` in your coding agent chat. Your agent will configure Overdrive for the surface you are in, link your computer through browser sign-in, and verify the setup.

Other ways to connect:

- **Claude Code plugin** (installs MCP, stop-guard hooks, and `/overdrive:overdrive` in one command):
  ```bash
  claude plugin install overdrive --marketplace https://mcp.useoverdrive.ai/claude-plugin/marketplace.json
  ```
- **Manual or browser setup**: follow the steps at [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect) (or point an agent at [mcp.useoverdrive.ai/connect.md](https://mcp.useoverdrive.ai/connect.md)).

### Included skills

- `skills/overdrive-connect/` (`/overdrive-connect`): guided setup and verification for Overdrive. `SKILL.md` is the short listing page (pitch, benefits, how it works); `setup.md` holds the full agent instructions (app detection, per-app connect steps, hooks, verification) and is read by the agent before it does anything. Named `overdrive-connect` so it never collides with the stop-guard's `/overdrive` command skill (or its `/overdrive-guard` fallback when a skill named `overdrive` already exists).

## Supported agents and what setup configures

| Agent | What gets set up |
| --- | --- |
| **Cursor** | **Cursor Desktop**: local stop-guard hooks in `~/.cursor/hooks.json`, user-level MCP entry in `~/.cursor/mcp.json`, and a one-tap computer link.<br>**Cursor Cloud Agents**: `OVERDRIVE_GUARD_LINK` secret plus portable repo-level `.cursor/hooks.json` (`python3 ~/.overdrive/stop-guard-hook.py install cursor --project .`).<br>**`cursor-agent` CLI**: user-level MCP sign-in via `cursor-agent mcp login overdrive`. |
| **Claude Code** | **Terminal and Desktop Code tab**: the Overdrive plugin (MCP server, stop-guard hooks, and `/overdrive:overdrive` slash command) or user-scoped MCP.<br>**Claude Code on the web**: one-paste cloud environment setup script so every fresh session starts installed and linked.<br>**Claude app chat** (web, desktop chat, phone): custom connector setup via [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect). |
| **Codex** | Local stop-guard hooks in `~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json`, approved once with `/hooks` to refuse rule violations and restore decisions after `/compact`) plus MCP setup on [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect). |

### What `/overdrive-connect` does

1. **Connects MCP** (`https://mcp.useoverdrive.ai/mcp`) using browser OAuth sign-in. No API keys, tokens, or emails are pasted into chat.
2. **Installs and links the local stop guard** where the host supports hooks.
3. **Verifies the install end-to-end** with `doctor` (`python3 ~/.overdrive/stop-guard-hook.py doctor`, `/overdrive doctor`, or `/overdrive:overdrive doctor`) so missing hooks, stale servers, or unlinked computers are caught immediately.
4. **Sets up day-one commands**: use `/overdrive:overdrive` in Claude Code or `/overdrive` in Cursor (falling back to `/overdrive-guard` if `/overdrive` is already taken) for `status`, `rule`, `skill`, and `update`.

## Privacy and local-first defaults

- **No prompt text leaves your machine**: the stop guard sends counts and flags only (tool calls, duration, edits, commits, test pass/fail, rule hits), never prompts, replies, code, commands, or file contents.
- **On-device prompt capture**: local prompt capture runs on your computer only (stored under `~/.overdrive` to restore decisions after compaction and spot repeated corrections) and is never sent to Overdrive. Turn it off anytime via `~/.overdrive/no-reading`, `"read_messages": false` in `.overdrive/control.json`, `python3 ~/.overdrive/stop-guard-hook.py capture off`, or Dashboard Settings.
- **Opaque `rk_` repo keys by default**: once a computer is linked, Overdrive receives an opaque `rk_` repository key rather than your repo name. **Repo names** stays off unless you opt in under Dashboard Settings. Opt-in **Smart rule detection** is also off by default and runs with zero data retention.
- **One-step deletion**: remove all stored data anytime from Dashboard Settings (**Privacy & data -> Delete all** at [mcp.useoverdrive.ai/app#delete](https://mcp.useoverdrive.ai/app#delete)) or on [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect).

## Links

- Website: [useoverdrive.ai](https://useoverdrive.ai)
- Docs: [useoverdrive.ai/docs](https://useoverdrive.ai/docs)
- Connect: [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect)
- Dashboard: [mcp.useoverdrive.ai/app](https://mcp.useoverdrive.ai/app)
- Privacy: [useoverdrive.ai/privacy](https://useoverdrive.ai/privacy)
