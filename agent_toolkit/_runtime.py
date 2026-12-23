"""Find the toolkit's files and load its modules. Not part of the public surface."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

def find_root(package_dir: Path) -> Path:
    """The folder that holds hooks/, skills/ and the rest.

    An installed package carries its own copy in `_bundle`. In a git checkout
    the package folder sits in the repository, which is the toolkit.
    """
    bundle = package_dir / "_bundle"
    if (bundle / "hooks").is_dir():
        return bundle
    checkout = package_dir.parent
    if (checkout / "hooks").is_dir() and (checkout / "skills").is_dir():
        return checkout
    raise RuntimeError(f"agent-toolkit files not found beside {package_dir}: the install is incomplete")


def load_module(folder: str, name: str):
    """Import one of the toolkit's own modules, which find each other by folder."""
    root = find_root(Path(__file__).resolve().parent)
    for path in (str(root), str(root / folder)):
        if path not in sys.path:
            sys.path.insert(0, path)
    return importlib.import_module(name)


def tools() -> dict:
    """The tool table the MCP server serves: name → function, description, input schema."""
    return load_module("toolkit_mcp", "toolkit_mcp.server").TOOLS
