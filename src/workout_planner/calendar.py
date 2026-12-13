"""The Mac Calendar, through a small Swift helper app (calendar_helper/main.swift).

The helper runs as its own app, started with `open`, so macOS asks for Calendar access for it
alone rather than for Claude. It's compiled on this Mac at setup; rebuilding only happens when its
source changes, because a rebuilt app has to be granted access again.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from workout_planner.errors import PlannerError

APP_NAME = "Workout Planner Calendar.app"


class CalendarError(PlannerError):
    pass


class Calendar(Protocol):
    def status(self) -> str: ...
    def request_access(self) -> str: ...
    def calendars(self) -> list[dict[str, Any]]: ...
    def events(self, calendar_ids: list[str], start: str, end: str) -> list[dict[str, Any]]: ...
    def apply(self, calendar_id: str | None, upserts: list[dict], deletes: list[str]) -> dict[str, Any]: ...


def _source(name: str) -> bytes:
    return (resources.files("workout_planner") / "calendar_helper" / name).read_bytes()


def _source_hash() -> str:
    return hashlib.sha256(_source("main.swift") + _source("Info.plist")).hexdigest()


def build_helper(app: Path) -> str:
    """Compile the helper into app, unless it's already built from the same source."""
    if sys.platform != "darwin":
        raise CalendarError("Calendar sync only works on macOS.")
    stamp = app / "Contents" / "Resources" / "source.sha256"
    if stamp.is_file() and stamp.read_text() == _source_hash():
        return "unchanged"
    if not shutil.which("swiftc"):
        raise CalendarError("Building the calendar helper needs Apple's Command Line Tools: run xcode-select --install.")
    with tempfile.TemporaryDirectory() as work:
        bundle = Path(work) / APP_NAME
        (bundle / "Contents" / "MacOS").mkdir(parents=True)
        (bundle / "Contents" / "Resources").mkdir()
        source = Path(work) / "main.swift"
        source.write_bytes(_source("main.swift"))
        (bundle / "Contents" / "Info.plist").write_bytes(_source("Info.plist"))
        compiled = subprocess.run(
            ["swiftc", "-O", "-target", "arm64-apple-macosx14.0" if _is_arm() else "x86_64-apple-macosx14.0",
             "-o", str(bundle / "Contents" / "MacOS" / "CalendarHelper"), str(source)],
            capture_output=True, text=True,
        )
        if compiled.returncode != 0:
            raise CalendarError(f"Couldn't build the calendar helper: {compiled.stderr.strip()[:500]}")
        (bundle / "Contents" / "Resources" / "source.sha256").write_text(_source_hash())
        signed = subprocess.run(["codesign", "--force", "--sign", "-", str(bundle)], capture_output=True, text=True)
        if signed.returncode != 0:
            raise CalendarError(f"Couldn't sign the calendar helper: {signed.stderr.strip()}")
        app.parent.mkdir(parents=True, exist_ok=True)
        if app.exists():
            shutil.rmtree(app)
        shutil.copytree(bundle, app, symlinks=True)
    return "built"


def _is_arm() -> bool:
    import platform

    return platform.machine() == "arm64"


class MacCalendar:
    def __init__(self, app: Path) -> None:
        self.app = app

    def _call(self, command: str, timeout: int = 60, **payload: Any) -> dict[str, Any]:
        if not (self.app / "Contents" / "MacOS" / "CalendarHelper").is_file():
            raise CalendarError("The calendar helper isn't built yet. Run: uv run workout-planner-admin calendar-access")
        with tempfile.TemporaryDirectory() as work:
            request, response = Path(work) / "request.json", Path(work) / "response.json"
            request.write_text(json.dumps({"command": command, **payload}))
            try:
                subprocess.run(
                    ["open", "-W", "-n", "-g", "-a", str(self.app), "--args", str(request), str(response)],
                    capture_output=True, timeout=timeout, check=False,
                )
            except subprocess.TimeoutExpired:
                raise CalendarError("The calendar helper didn't answer in time.") from None
            try:
                result = json.loads(response.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                raise CalendarError("The calendar helper didn't answer.") from None
        if not result.get("ok") and command != "request_access":
            raise CalendarError(result.get("error") or "The calendar helper failed.")
        return result

    def status(self) -> str:
        return self._call("status")["access"]

    def request_access(self) -> str:
        # Waits while the user answers macOS's permission prompt.
        return self._call("request_access", timeout=300)["access"]

    def calendars(self) -> list[dict[str, Any]]:
        return self._call("calendars")["calendars"]

    def events(self, calendar_ids: list[str], start: str, end: str) -> list[dict[str, Any]]:
        return self._call("events", calendar_ids=calendar_ids, **{"from": start, "to": end})["events"]

    def apply(self, calendar_id: str | None, upserts: list[dict], deletes: list[str]) -> dict[str, Any]:
        return self._call("apply", calendar_id=calendar_id, calendar_name="Workouts", upserts=upserts, deletes=deletes)
