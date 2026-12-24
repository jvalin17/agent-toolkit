#!/usr/bin/env python3
"""Write the settings tables of docs/configuration.md from hooks/toolkit_settings.py.

    python3 scripts/settings_guide.py

Only the part between the two marks is replaced. A test fails when it is out of date.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

from toolkit_settings import GROUPS, SETTINGS, Setting  # noqa: E402

GUIDE = ROOT / "docs" / "configuration.md"
START = "<!-- settings: made by scripts/settings_guide.py from hooks/toolkit_settings.py -->"
END = "<!-- /settings -->"


def _row(one: Setting) -> str:
    default = f"not set: {one.unset}" if one.default is None else f"`{json.dumps(one.default)}`"
    if one.group == "Protection" and one.default is True:
        default = f"**{default}**"  # leave these on
    choices = f" One of: {', '.join(f'`{choice}`' for choice in one.choices)}." if one.choices else ""
    return f"| `{one.key}` | {default} | {one.what}{choices} |"


def tables() -> str:
    parts = []
    for group, about in GROUPS.items():
        rows = "\n".join(_row(one) for one in SETTINGS if one.group == group)
        parts.append(f"### {group}\n\n{about}\n\n| Setting | Default | What it does |\n|---------|---------|--------------|\n{rows}\n")
    return "\n".join(parts)


def guide_text() -> str:
    text = GUIDE.read_text(encoding="utf-8")
    before, rest = text.split(START, 1)
    return f"{before}{START}\n\n{tables()}\n{END}{rest.split(END, 1)[1]}"


if __name__ == "__main__":
    GUIDE.write_text(guide_text(), encoding="utf-8")
    print(f"written: {GUIDE.relative_to(ROOT)}")
