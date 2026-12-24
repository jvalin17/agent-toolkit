"""The commands a package install puts on the PATH: atk, agent-toolkit-setup, agent-toolkit-mcp."""

from __future__ import annotations

import sys
from typing import Optional, Sequence

from . import _runtime
from ._version import __version__


def atk(argv: Optional[Sequence[str]] = None) -> int:
    """`atk doctor | status | commit | push | git`, and `atk --version`."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments == ["--version"]:
        print(f"agent-toolkit {__version__}")
        return 0
    return _runtime.load_module("scripts", "atk").main(arguments)


def setup(argv: Optional[Sequence[str]] = None) -> int:
    """`agent-toolkit-setup`: show or change a project's gates.json."""
    return _runtime.load_module("scripts", "setup_modes").main(list(sys.argv[1:] if argv is None else argv)) or 0


def mcp() -> int:
    """`agent-toolkit-mcp`: the MCP server over stdin and stdout."""
    _runtime.load_module("toolkit_mcp", "toolkit_mcp.server").run()
    return 0
