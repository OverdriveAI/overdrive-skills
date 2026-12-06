# overdrive-skills

Agent skills for [Overdrive](https://useoverdrive.ai): connect your coding agent and keep it on track in Claude Code and Cursor.

## Skills

- `skills/overdrive-connect/SKILL.md` (`/overdrive-connect`): guided single-pass setup and verification for Claude Code (plugin + hooks + MCP), Claude Code on the web, Cursor Desktop (13 stop-guard hooks + user-level MCP), Cursor Cloud Agents, and `cursor-agent` CLI. Named `overdrive-connect` so it never collides with the stop-guard's `/overdrive` command skill (or its `/overdrive-guard` fallback).

## Quick start

- **Claude Code** (adds MCP, stop-guard hooks, and `/overdrive:overdrive` in one command):
  ```bash
  claude plugin install overdrive --marketplace https://mcp.useoverdrive.ai/claude-plugin/marketplace.json
  ```
- **Cursor**: follow the single-pass setup at [mcp.useoverdrive.ai/connect](https://mcp.useoverdrive.ai/connect), or install the setup helper skill at `~/.cursor/skills/overdrive-connect/SKILL.md` and run `/overdrive-connect`.
