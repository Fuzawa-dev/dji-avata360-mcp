import asyncio
from importlib.metadata import version

from dji360 import server

TOOLS = {"list_footage", "panorama_sheet", "find_moments", "track_subject", "preview_views", "preview_path",
         "render_draft", "dji_list_projects", "dji_read_project", "dji_write_timeline", "dji_screenshot",
         "dji_new_project", "dji_open_project", "dji_close_project", "dji_export", "dji_export_status"}


def tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_every_tool_is_there():
    assert set(tools()) == TOOLS


def test_follow_takes_styles_and_clips_take_transitions():
    schema = str(tools()["dji_write_timeline"].input_schema)
    for word in ("flyby", "reveal", "orbit", "whip", "planet", "bank"):
        assert word in schema


def test_the_server_reports_its_version():
    assert server.mcp.version == version("dji-avata360-mcp")
