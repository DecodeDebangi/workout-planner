"""Panels Claude Desktop shows inside the chat (MCP Apps): an exercise demo and the week.

Clients without MCP Apps still get the same data as the tool result, so nothing depends on them.
"""

from collections.abc import Callable
from importlib import resources
from typing import Any

from mcp.server.apps import Apps, ResourceCsp

from workout_planner.library import IMAGE_DOMAIN
from workout_planner.storage import Storage

EXERCISE_URI = "ui://workout-planner/exercise.html"
WEEK_URI = "ui://workout-planner/week.html"


def _html(name: str) -> str:
    shared = (resources.files("workout_planner") / "panels" / "bridge.js").read_text()
    page = (resources.files("workout_planner") / "panels" / name).read_text()
    return page.replace("/*BRIDGE*/", shared)


def add_ui(storage: Storage, readable_errors: Callable) -> Apps:
    apps = Apps()

    @apps.tool(resource_uri=EXERCISE_URI)
    @readable_errors
    def show_exercise(exercise_id: str) -> dict[str, Any]:
        """Show the user how to do an exercise: a looping start-to-end demo, the steps, and a video link if there is one."""
        return storage.get_exercise(exercise_id)

    @apps.tool(resource_uri=WEEK_URI)
    @readable_errors
    def show_week(date: str | None = None) -> dict[str, Any]:
        """Show the user the week containing date as a timeline: busy time, sessions and rehab coverage."""
        return storage.get_week(date)

    apps.add_html_resource(
        EXERCISE_URI,
        _html("exercise.html"),
        title="Exercise demo",
        csp=ResourceCsp(resource_domains=[IMAGE_DOMAIN]),
    )
    apps.add_html_resource(WEEK_URI, _html("week.html"), title="Week plan")
    return apps
