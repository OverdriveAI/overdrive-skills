# Overdrive for Claude Code

Connects Claude Code to Overdrive and adds what Overdrive needs to keep your agents on track, in one install:

- the Overdrive MCP server (type /mcp and pick plugin:overdrive:overdrive to sign in);
- the stop guard, which stops an agent that loops or runs away, decided on your machine;
- the stop guard also records each coding task (start, end and counts), so your agent makes no check-in calls;
- the task hook, which reads test counts from each test run on this machine;
- one rule at session start: the hooks record tasks, and questions about your agents go to Overdrive.

Install: `claude plugin install overdrive --marketplace https://mcp.useoverdrive.ai/claude-plugin/marketplace.json`, then type /mcp and pick plugin:overdrive:overdrive to sign in.

Command: in Claude Code, the plugin command is `/overdrive:overdrive` (for example `/overdrive:overdrive status`, `/overdrive:overdrive doctor`, or `/overdrive:overdrive enforce that`).

Updates: a new version comes out at most once a day (sooner only for an urgent fix). To get it without doing anything, turn on auto-update once: in Claude Code, /plugin, Marketplaces, overdrive, Enable auto-update. Otherwise run `claude plugin update overdrive@overdrive`.

It is on for every Claude Code session on this computer, signed in as one account: signing in again as another account moves all of them. For one project only, install with `--scope project` in that project's folder.

Duplicate connector: if `/mcp` shows a separate `claude.ai Overdrive` next to `plugin:overdrive:overdrive`, update its URL to `https://mcp.useoverdrive.ai/mcp` (or disconnect it) at https://claude.ai/settings/connectors so Claude Code deduplicates them automatically, or toggle `claude.ai Overdrive` off in `/mcp`.

The hooks send counts only, never code, prompts or file contents. Remove it with `claude plugin uninstall overdrive@overdrive`.
