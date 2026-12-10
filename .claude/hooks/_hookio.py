"""Shared helpers for the Claude Code project hooks in this directory.

Every hook reads one JSON object on stdin (the Claude Code hook input) and must
fail OPEN: an internal error never blocks the tool call, it only means the
hook did nothing.
"""

from __future__ import annotations

import json
import sys
from typing import Any


def read_input() -> dict[str, Any] | None:
    """Return the hook input object from stdin, or None when it is unusable."""
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def tool_input(data: dict[str, Any]) -> dict[str, Any]:
    """Return data["tool_input"] when it is an object, else an empty dict."""
    value = data.get("tool_input")
    return value if isinstance(value, dict) else {}


def deny(reason: str) -> None:
    """Print a PreToolUse deny decision (exit 0 + JSON on stdout)."""
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(out) + "\n")
