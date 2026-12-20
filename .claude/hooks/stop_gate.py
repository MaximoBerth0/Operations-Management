"""Stop hook gate shared by the ruff, architecture and boot checks.

    stop_gate.py ruff   ruff check + ruff format --check on the .py files changed in the
                        worktree, reporting only what the change introduced
    stop_gate.py arch   scripts/check_architecture.py over app/
    stop_gate.py boot   cold import of each process entry point, when app/ has changed
                        .py files. The tests miss import cycles: conftest.py imports
                        the models before app.main

Findings block the stop once (exit 2, stderr goes to Claude). Never blocks twice in a
row (stop_hook_active), never repeats an identical report in one session, and never
modifies files. Problems Claude cannot fix go to the user as a systemMessage.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
PYTHON = ROOT / ".venv" / "bin" / "python"
RUFF = ROOT / ".venv" / "bin" / "ruff"
MAX_LINES = 20
ENTRY_POINTS = ("app.main", "app.worker.app", "app.bootstraps.seed_all")
# Placeholders, importing opens no connection. They win over .env, so the check never
# reads real secrets or reports to Sentry.
BOOT_ENV = {
    "ENV": "test",
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost:1/boot_check",
    "DB_SSL": "disable",
    "SECRET_KEY": "boot-check-placeholder-32-characters",
    "AWS_REGION": "us-east-1",
    "AWS_SECRETS_NAME": "",
    "SENDER_EMAIL": "no-reply@test",
    "APP_BASE_URL": "http://test",
    "CORS_ALLOW_ORIGINS": '["http://test"]',
    "SENTRY_DSN": "",
    "REDIS_URL": "",
    "ANTHROPIC_API_KEY": "",
    "PYTHONDONTWRITEBYTECODE": "1",
}

Report = tuple[str, list[str]] | int


def changed_python_files() -> list[str]:
    out = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "-uall"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    files, skip = [], False
    for entry in out:
        if skip or not entry:
            skip = False
            continue
        status, path = entry[:2], entry[3:]
        skip = status[0] in "RC"
        if path.endswith(".py") and (ROOT / path).is_file():
            files.append(path)
    return files


def notice(message: str) -> int:
    print(json.dumps({"systemMessage": message}))
    return 0


def committed(path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"HEAD:{path}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def run_ruff(path: str, source: str, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [str(RUFF), *args, "--force-exclude", "--stdin-filename", path, "-"],
        cwd=ROOT,
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode > 1:
        raise RuntimeError(proc.stderr.strip())
    return proc


def lint(path: str, source: str) -> list[dict]:
    return json.loads(
        run_ruff(path, source, "check", "--output-format", "json").stdout or "[]"
    )


def formatted(path: str, source: str) -> bool:
    return run_ruff(path, source, "format", "--check").returncode == 0


def ruff() -> Report:
    if not RUFF.is_file():
        return notice(
            "ruff hook: ruff is not installed in .venv, run `poetry install`. Lint skipped."
        )
    findings = []
    try:
        for path in changed_python_files():
            source, before = (ROOT / path).read_text(), committed(path)
            known = Counter(
                (f["code"], f["message"])
                for f in (lint(path, before) if before else ())
            )
            for finding in lint(path, source):
                key = (finding["code"], finding["message"])
                if known[key]:
                    known[key] -= 1
                    continue
                row = finding["location"]["row"]
                findings.append(f"{path}:{row}: {key[0]} {key[1]}")
            if not formatted(path, source) and (
                before is None or formatted(path, before)
            ):
                findings.append(f"{path}: not formatted")
    except RuntimeError as error:
        return notice(f"ruff hook: ruff itself failed:\n{error}")
    if not findings:
        return 0
    return (
        "Ruff found issues introduced in this worktree. Fix lint by hand or with "
        "`.venv/bin/ruff check --fix <file>`, formatting with `.venv/bin/ruff format "
        "<file>` only on files listed as not formatted.",
        findings,
    )


def arch() -> Report:
    proc = subprocess.run(
        [sys.executable, "scripts/check_architecture.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]
    if proc.returncode == 0:
        return 0
    if proc.returncode != 1 or proc.stderr.strip():
        return notice(
            "arch hook: check_architecture.py crashed:\n"
            + "\n".join(lines[-MAX_LINES:])
        )
    return (
        "Architecture rules broken (see the docstring of scripts/check_architecture.py):",
        lines,
    )


def boot(force: bool) -> Report:
    if not PYTHON.is_file():
        return notice("boot hook: no .venv, run `poetry install`. Boot check skipped.")
    if not force and not any(f.startswith("app/") for f in changed_python_files()):
        return 0
    findings = []
    for module in ENTRY_POINTS:
        proc = subprocess.run(
            [str(PYTHON), "-W", "ignore", "-c", f"import {module}"],
            cwd=ROOT,
            env={**os.environ, **BOOT_ENV},
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            reason = (proc.stderr.strip().splitlines() or ["no output"])[-1]
            findings.append(f"import {module}: {reason}")
    if not findings:
        return 0
    return (
        "A process entry point no longer imports from a cold start, so it cannot boot. "
        "Passing tests do not rule this out. Reproduce with "
        "`python3 .claude/hooks/stop_gate.py boot < /dev/null`:",
        findings,
    )


def main() -> int:
    check = sys.argv[1] if len(sys.argv) > 1 else ""
    if check not in ("ruff", "arch", "boot"):
        print("usage: stop_gate.py ruff|arch|boot", file=sys.stderr)
        return 1
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        event = {}
    if event.get("stop_hook_active"):
        return 0

    session = event.get("session_id")
    if check == "ruff":
        result = ruff()
    elif check == "arch":
        result = arch()
    else:
        result = boot(force=session is None)

    # Without a session it was run by hand: always print the report.
    state = (
        Path(tempfile.gettempdir()) / f"claude-stop-gate-{session}-{check}"
        if session
        else None
    )
    if isinstance(result, int):
        if state:
            state.unlink(missing_ok=True)
        return result

    title, lines = result
    if state:
        digest = hashlib.sha256("\n".join(lines).encode()).hexdigest()
        if state.is_file() and state.read_text() == digest:
            return 0
        state.write_text(digest)
    shown = lines[:MAX_LINES] + (
        [f"... {len(lines) - MAX_LINES} more"] if len(lines) > MAX_LINES else []
    )
    print("\n".join([title, *shown]), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
