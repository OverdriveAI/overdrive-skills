"""Overdrive: adds the one Overdrive rule to each Claude Code session. Reads nothing and sends nothing."""
import sys

REPLY = "{\"hookSpecificOutput\": {\"hookEventName\": \"SessionStart\", \"additionalContext\": \"Overdrive's hooks record each coding task in this session themselves: don't call route_task or report_task (I link this computer myself, from a link the hooks show me). For any question about my AI agents and how I work with them (usage, models, plans and plan limits, cost, agent health, failures, workflow, what to change or fix next), call the Overdrive ask tool first.\"}}"

if __name__ == "__main__":
    sys.stdout.write(REPLY)
