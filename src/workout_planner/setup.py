"""Connects the server to Claude, so new users never edit a settings file by hand."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from workout_planner.errors import PlannerError

SERVER_NAME = "workout-planner"


def server_command() -> list[str]:
    # The current interpreter is the one with this package installed, on every OS.
    return [sys.executable, "-m", "workout_planner.server"]


def claude_desktop_config_path(
    environ: Mapping[str, str], platform: str = sys.platform, home: Path | None = None
) -> Path | None:
    """Claude Desktop's settings file, or None where Claude Desktop isn't available."""
    home = home or Path.home()
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if platform == "win32":
        appdata = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
        return appdata / "Claude" / "claude_desktop_config.json"
    return None


def add_to_claude_desktop(path: Path | None, command: list[str], now: datetime | None = None) -> str:
    """Add or update only this server's entry, after saving a copy of the file."""
    if path is None or not path.parent.is_dir():
        return "not_installed"
    data: dict = {}
    if path.exists():
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as error:
            raise PlannerError(
                f"{path} isn't valid JSON ({error}). It wasn't changed; fix it, then run setup again."
            ) from error
    servers = data.setdefault("mcpServers", {}) if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise PlannerError(f"{path} has an unexpected layout. It wasn't changed.")

    entry = {"command": command[0], "args": command[1:]}
    if servers.get(SERVER_NAME) == entry:
        return "unchanged"
    status = "updated" if SERVER_NAME in servers else "added"
    if path.exists():
        stamp = f"{now or datetime.now():%Y%m%d-%H%M%S}"
        shutil.copy2(path, path.with_name(f"{path.name}.backup-{stamp}"))
    servers[SERVER_NAME] = entry
    partial = path.with_name(f".{path.name}.{os.getpid()}.partial")
    partial.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)
    return status


def add_to_claude_code(
    command: list[str],
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str:
    """Register with Claude Code for all projects, leaving an existing entry alone."""
    claude = which("claude")
    if not claude:
        return "not_installed"
    existing = run([claude, "mcp", "get", SERVER_NAME], capture_output=True, text=True)
    if existing.returncode == 0:
        return "already_set_up"
    added = run(
        [claude, "mcp", "add", "--scope", "user", SERVER_NAME, "--", *command],
        capture_output=True,
        text=True,
    )
    if added.returncode != 0:
        raise PlannerError(f"Claude Code didn't accept the server: {(added.stderr or added.stdout).strip()}")
    return "added"
