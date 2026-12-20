"""Print every route with its gate, read from the live app: METHOD path | permission, JWT,
X-Location-Id header, rate limit policy. Needs no database or .env.

    .venv/bin/python -W ignore .claude/skills/docs/routes.py
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / ".claude" / "hooks")]

from stop_gate import BOOT_ENV  # noqa: E402

os.environ.update(BOOT_ENV)

from app.main import app  # noqa: E402


def calls(dependant):
    for child in dependant.dependencies:
        yield child.call
        yield from calls(child)


def closure(call) -> dict:
    cells = getattr(call, "__closure__", None) or ()
    return dict(zip(call.__code__.co_freevars, (c.cell_contents for c in cells)))


def gate(route) -> str:
    found = []
    for call in calls(route.dependant):
        name = getattr(call, "__qualname__", "")
        if name.startswith("require_permission."):
            found.append(closure(call)["permission_code"])
        elif name.startswith("rate_limit."):
            found.append(f"rate limit {closure(call)['policy_name']}")
        elif name == "get_current_user":
            found.append("JWT")
        elif name == "get_current_location":
            found.append("X-Location-Id")
    return ", ".join(dict.fromkeys(found)) or "public"


for route in app.routes:
    if hasattr(route, "dependant"):
        for method in sorted(route.methods):
            print(f"{method} {route.path} | {gate(route)}")
