"""Claude Code's ``PreToolUse`` hook: ask Foreman's policy before every tool use.

Run by Claude Code as ``python -I -m foreman.providers.claude_code.hook POLICY``.
It fails closed: any problem exits with code 2, which blocks the tool, and the
hook is registered with ``onFailure: block`` in case it cannot start at all.
"""

import json
import sys
from pathlib import Path

from foreman.security.tool_policy import ToolPolicy, decide

_BLOCK = 2


def main(argv: list[str]) -> int:
    try:
        policy = ToolPolicy.model_validate_json(Path(argv[0]).read_bytes())
        # Read bytes: the console code page would corrupt non-ASCII paths.
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        decision = decide(policy, request["tool_name"], request["tool_input"])
        reply = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if decision.allow else "deny",
                "permissionDecisionReason": decision.reason,
            }
        }
        sys.stdout.write(json.dumps(reply))
    except BaseException as error:
        sys.stderr.write(f"Foreman could not check this tool use ({type(error).__name__})")
        return _BLOCK
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
