#!/usr/bin/env python3
"""What Claude Code's hooks and Codex's `notify` run: `wshook.py claude|codex [event]`.

The same as `ws hook`, without loading the whole engine first: this runs
inside every agent session the owner has, so it starts small, and it exits 0
whatever happens (failures go to `logs/hook.log`). See `wsagent.py`.
"""
import os
import sys

if __name__ == "__main__":
    try:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import wsagent
        wsagent.hook_main(sys.argv[1:])
    except BaseException:       # noqa: BLE001 -- never fail the agent, not even on ^C
        pass
    sys.exit(0)
