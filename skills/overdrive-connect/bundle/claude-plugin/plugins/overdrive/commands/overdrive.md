---
description: Check Overdrive status, run doctor, manage repo rules and skills, or update the stop guard
argument-hint: "[status | doctor | list | enforce ... | skill ... | update]"
---
<!-- overdrive-managed-command -->
# Overdrive

The user typed `/overdrive:overdrive` (or `/overdrive`). Run only the stop guard that shipped with this plugin, or the checksum-pinned copy under the home directory. Never run a copy from the current working directory.

The command is `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/stop_guard_hook.py"`. If that plugin file is absent, use `python3 ~/.overdrive/stop-guard-hook.py` for every step below instead.

1. With no arguments or `status`, run that command with `status` and show the result.
2. `doctor` (including flags such as `--reset-server`, `--no-network`, or `--json`) runs that command with `doctor` and those flags, and shows the full output (Server, Computer link, any link URL, warnings, and fix steps).
3. `list` runs that command with `rule list` when `rule` is a subcommand. `skill list` lists skills when `skill` is a subcommand. `update` updates a standalone install when that subcommand exists (for this Claude Code plugin, run `claude plugin update overdrive@overdrive`).
4. `enforce that`, `enforce this`, or `enforce it` means the user's last correction in this repo. When `rule` is a subcommand, run that command with `rule protect`, `rule block`, or `rule enforce` to match it, with `--why` set to what they said. When `rule` is not a subcommand, add the same rule to the repo's `.overdrive/control.json` and say the rule back in one line.
5. `skill that`, `skill this`, `skill it`, or `skill: <workflow>` means turn the repeatable workflow from the chat into a reusable `SKILL.md`. Run that command with `skill create <slug> --description "<when to use>" --body "<steps>"` in the open and report the skill name, path, and when it triggers in one line.
6. Do not claim /health or /score. Do not tell the user to paste a check-in line into CLAUDE.md. This plugin's hooks already record tasks.
