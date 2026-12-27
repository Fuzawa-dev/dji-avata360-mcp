import asyncio
import json
from importlib.metadata import version
from types import SimpleNamespace

from dji360 import server

TOOLS = {"list_footage", "panorama_sheet", "find_moments", "track_subject", "preview_views", "preview_path", "preview_timeline",
         "suggest_edit", "auto_camera", "render_draft", "verify_export", "dji_list_projects", "dji_read_project",
         "dji_write_timeline", "dji_screenshot",
         "dji_new_project", "dji_open_project", "dji_close_project", "dji_export", "dji_export_status"}


def tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def test_every_tool_is_there():
    assert set(tools()) == TOOLS


def test_edit_and_export_checks_are_opt_in():
    registered = tools()
    edit = registered["suggest_edit"].input_schema
    assert edit["required"] == ["files"]
    assert edit["properties"]["transition"]["default"] == "cut"
    check = registered["verify_export"].input_schema
    assert check["required"] == ["file"] and check["properties"]["full_decode"]["default"] is False
    assert not json.loads(server.verify_export("missing-export.mp4"))["ok"]


def test_follow_takes_styles_and_clips_take_transitions():
    schema = str(tools()["dji_write_timeline"].input_schema)
    for word in ("flyby", "reveal", "orbit", "whip", "planet", "bank"):
        assert word in schema


def test_the_server_reports_its_version():
    assert server.mcp.version == version("dji-avata360-mcp")


def test_studio_done_does_not_hide_a_short_video(monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setattr(server.gui, "studio", nullcontext)
    monkeypatch.setattr(server.draft, "check_export_cut", lambda *args: None)
    monkeypatch.setattr(server.gui, "start_export", lambda *args: {"job": 24})
    monkeypatch.setattr(server.gui, "wait_export", lambda *args: {"status": "done", "output": "out.mp4"})
    monkeypatch.setattr(server.verify, "check", lambda path, duration: {"ok": False, "duration": 12})
    result = json.loads(server.dji_export(17, expected_duration=16, expected_clips=4))
    assert result["status"] == "verification_failed" and result["verification"]["duration"] == 12


def test_project_list_distinguishes_active_build_and_restored_tabs(monkeypatch):
    monkeypatch.setattr(server.install, "version_warning", lambda: None)
    monkeypatch.setattr(server.install, "version", lambda: "1.2.50.36840")
    monkeypatch.setattr(server.gui, "running_version", lambda: "1.2.46.36626")
    monkeypatch.setattr(server.draft, "studio_running", lambda: True)
    monkeypatch.setattr(server.draft, "verified_open_ids", lambda: [12])
    p = SimpleNamespace(as_dict=lambda: {"id": 12, "open_in_studio": False})
    monkeypatch.setattr(server.draft, "list_projects", lambda: [p])
    result = json.loads(server.dji_list_projects())
    assert result["projects"][0]["open_in_studio"] is True
    assert result["running_version"] == "1.2.46.36626"
    assert result["studio_version"] == "1.2.50.36840"
    assert result["running_version"] in result["warning"]
