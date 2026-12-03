"""The standalone ``foreman.exe``: the command line, and Claude Code's tool hook."""

import sys

from foreman.tools import frozen


def run() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == frozen.HOOK_FLAG:
        # Claude Code is asking Foreman's policy about a tool use. Anything wrong blocks it.
        from foreman.providers.claude_code.hook import main as hook

        return hook(sys.argv[2:])
    frozen.restore_dll_search()
    from foreman.cli.main import main

    return main()


sys.exit(run())
