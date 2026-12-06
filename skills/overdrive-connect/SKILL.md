---
name: overdrive-connect
description: Overdrive keeps your Claude Code and Cursor agents on the rules you set, restores context after compaction, and nudges runs that loop or stall. Use when the user types /overdrive-connect, asks to set up or connect Overdrive, wants to verify the hook or link their computer, wants to toggle prompt capture, or asks why an agent forgot a rule, ran out of context, or stalled.
---

# Overdrive

[Overdrive](https://useoverdrive.ai) watches your Claude Code and Cursor agents as they work, so they keep following your rules and don't lose the plot. `/overdrive-connect` connects it, installs the stop guard, and checks that it all works.

- **Memory**: Rules your agents keep forgetting become enforced rules that hold across sessions and after compaction.
- **Context rot**: When a long session compacts, the decisions and rules you stated are put back automatically.
- **Live guard**: Rules are enforced as the agent works, looping or stalled runs get a nudge, and you can Stop, Nudge, or Correct a run in one click from Slack or the dashboard.

## How it works

1. Run `/overdrive-connect` in your agent.
2. Sign in with your browser. Nobody pastes keys into chat.
3. Your agent installs the stop guard, links your computer, and confirms it's working.

## For the agent

Before doing anything, read `setup.md` in this skill folder and follow only the section for the app you are running in.

- Never open, print, or copy anything inside `~/.overdrive`.
- Once hooked, tasks record automatically: do not call `route_task` or `report_task`.
