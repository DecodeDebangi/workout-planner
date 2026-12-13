"""Exercises the tools the way Claude does: through a real MCP client."""

import asyncio

from mcp import Client

from workout_planner.server import create_server
from workout_planner.storage import Storage
from workout_planner.ui import EXERCISE_URI, WEEK_URI


def run(storage: Storage, action):
    async def go():
        async with Client(create_server(storage)) as client:
            return await action(client)

    return asyncio.run(go())


def test_tools_are_listed_with_descriptions(storage: Storage) -> None:
    tools = run(storage, lambda c: c.list_tools())
    names = {tool.name for tool in tools.tools}
    assert {"free_slots", "schedule_session", "set_rehab_item", "show_exercise", "show_week"} <= names
    assert all(tool.description for tool in tools.tools)
    show = next(tool for tool in tools.tools if tool.name == "show_exercise")
    assert show.meta["ui"]["resourceUri"] == EXERCISE_URI


def test_panels_are_served_with_the_bridge(storage: Storage) -> None:
    async def read(client):
        return [await client.read_resource(uri) for uri in (EXERCISE_URI, WEEK_URI)]

    for result in run(storage, read):
        html = result.contents[0].text
        assert "ui/initialize" in html and "/*BRIDGE*/" not in html
        assert result.contents[0].mime_type == "text/html;profile=mcp-app"


def test_errors_reach_claude_as_text(storage: Storage) -> None:
    result = run(storage, lambda c: c.call_tool("get_exercise", {"exercise_id": "nope"}))
    assert result.is_error and "search_exercises" in result.content[0].text


def test_show_exercise_returns_the_data(storage: Storage) -> None:
    result = run(storage, lambda c: c.call_tool("show_exercise", {"exercise_id": "Pushups"}))
    assert not result.is_error
    assert result.structured_content["name"] == "Pushups"
