"""Exercise selection, motion and the two public adapters without live media or services."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest

from dji360 import camera, media, planning, server, workbench_engine as wb
from dji360.curves import MotionCurve
from dji360.specs import Clip


SETTINGS = dict(target_seconds=8, shot_seconds=8, transition="auto", camera_style="freestyle",
                intensity=0.9, auto_roll=True, selection="action", quality_filter="strict",
                preset="dive", match_peaks=True)


def nose():
    return [dict(t=t, yaw=11 * t, pitch=-12, fov=70, distortion=0.6) for t in (0, 2, 4, 6, 8)]


@pytest.fixture
def flight(tmp_path, monkeypatch):
    """Only replace recording analysis. Use the real motion planner, schemas and project store."""
    path = tmp_path / "footage" / "test.OSV"
    path.parent.mkdir()
    path.write_bytes(b"synthetic")
    calls = []

    def probe(file):
        assert Path(file) == path
        return media.OsvInfo(path.as_posix(), 30, 60, 3840, 2, None, None, None, None, 1)

    def suggest(files, target, shot, aspect, transition, **kwargs):
        assert list(map(Path, files)) == [path]
        calls.append((target, shot, aspect, transition, kwargs))
        pick = dict(clip=1, at=0, type="turn", score=0.75)
        result = dict(aspect=aspect, target_seconds=target, duration=8,
                      clips=[{"file": path.as_posix(), "in": 10, "out": 18, "keyframes": nose(), "smooth": True}],
                      selections=[pick], notes=["source note"], skipped=[], checked=0, filtered=[])
        if kwargs.get("match_peaks"):
            pick.update(peak=13.1, strength=0.8, reasons=["action_priority", "peak_near_edge"])
        if kwargs.get("quality_filter") == "strict":
            pick["quality"] = dict(status="pass", samples=3, score=0.9, reasons=[], source="lrf")
            result.update(checked=2, filtered=[{"file": str(path), "in": 0, "out": 8,
                                               "score": 0.1, "reasons": ["dark"]}],
                          skipped=[dict(file=str(path.parent / "bad.OSV"), reason="broken")])
        return result

    monkeypatch.setattr(media, "require_osv", probe)
    monkeypatch.setattr(wb.gui, "studio", lambda *a, **kw: pytest.fail("unexpected Studio access"))
    monkeypatch.setattr(planning.highlights, "suggest", suggest)
    monkeypatch.setattr(camera, "_action", lambda _: "turn")
    monkeypatch.setattr(camera.flightview, "keyframes", lambda *args: (nose(), []))
    monkeypatch.setattr(camera.peaks, "detect", lambda *args: {"time": 13.1, "strength": 0.8})
    return path, calls


@pytest.mark.parametrize("transition,enabled,split", [("auto", True, True), ("auto", False, False),
                                                    ("cut", True, False), ("whip", True, False)])
def test_selection_options_and_automatic_roll_are_independent(flight, transition, enabled, split):
    path, calls = flight
    progress = []
    options = {**SETTINGS, "transition": transition, "auto_roll": enabled}
    plan = planning.suggest([str(path)], aspect="9:16", progress=progress.append, **options)
    assert calls == [(8, 8, "9:16", "cut" if transition == "auto" else transition,
                      dict(selection="action", quality_filter="strict", match_peaks=True, progress=progress.append))]
    assert progress and plan["notes"][0] == "source note"
    assert plan["style"] == "freestyle"
    for key, value in options.items():
        if key != "camera_style":
            assert plan[key] == value
    assert len(plan["moves"]) == len(plan["clips"]) == len(plan["selections"]) == (2 if split else 1)
    assert plan["checked"] == 2 and len(plan["filtered"]) == 1
    assert plan["selections"][0]["quality"]["status"] == "pass"
    if split:
        assert plan["moves"][0]["roll_at"] == plan["moves"][1]["at"] == 3.1
        assert plan["clips"][0]["out"] == plan["clips"][1]["in"] == 13.1
    else:
        assert all("roll_at" not in m for m in plan["moves"])
        apex = min(plan["clips"][0]["keyframes"], key=lambda k: k["pitch"])
        assert apex["t"] == 3.1 and apex["pitch"] < -40


@pytest.mark.parametrize("peak,owner,reason", [(14.0, 0, "peak_aligned"), (16.9, 1, "peak_near_edge")])
def test_split_has_exactly_one_peak_in_source_and_timeline_time(flight, monkeypatch, peak, owner, reason):
    path, _ = flight
    original = planning.highlights.suggest

    def select(*args, **kwargs):
        rough = original(*args, **kwargs)
        rough["selections"][0].update(peak=peak, reasons=["action_priority", reason])
        return rough

    monkeypatch.setattr(planning.highlights, "suggest", select)
    plan = planning.suggest([str(path)], aspect="9:16", **SETTINGS)
    for rows in (plan["selections"], plan["moves"]):
        assert [r["clip"] for r in rows] == [1, 2] and [r["at"] for r in rows] == [0, 4]
        assert (rows[owner]["peak"], rows[owner]["strength"]) == (peak, 0.8)
        assert rows[owner]["peak_at"] == pytest.approx(peak - 10)
        assert {"peak", "strength", "peak_at"}.isdisjoint(rows[1 - owner])
    assert plan["selections"][owner]["reasons"] == ["action_priority", reason]
    assert plan["selections"][1 - owner]["reasons"] == ["action_priority"]
    assert [r["score"] for r in plan["selections"]] == [0.75, 0.75]


def test_empty_selection_keeps_diagnostics_and_never_plans_motion(monkeypatch):
    rejected = [{"file": "demo.OSV", "in": 1, "out": 9, "reasons": ["dark"], "score": 0.1}]
    empty = dict(clips=[], selections=[], notes=["no usable image"], checked=1, filtered=rejected,
                 skipped=[], duration=0, aspect="9:16")
    monkeypatch.setattr(planning.highlights, "suggest", lambda *a, **kw: deepcopy(empty))
    monkeypatch.setattr(camera, "plan", lambda *a, **kw: pytest.fail("empty timeline has no motion"))
    result = planning.suggest(["demo.OSV"], aspect="9:16", **SETTINGS)
    assert all(result[k] == v for k, v in empty.items())
    assert result["moves"] == [] and result["quality_filter"] == "strict"
    with pytest.raises(ValueError, match="intensity"):
        planning.suggest(["demo.OSV"], aspect="9:16", **{**SETTINGS, "intensity": float("nan")})


def test_workbench_returns_the_rejections_even_when_no_cut_survives(flight, monkeypatch):
    path, _ = flight
    engine = wb.Engine(path.parent.parent)
    key, = engine._scan()
    filtered = [{"file": str(path), "in": 1, "out": 9, "score": 0.08, "reasons": ["dark"]}]
    monkeypatch.setattr(planning.highlights, "suggest", lambda *a, **kw: dict(
        clips=[], selections=[], checked=1, filtered=filtered, skipped=[], notes=["all rejected"]))
    result = engine.run("suggest", dict(files=[key], aspect="9:16", **SETTINGS), lambda _: None)
    assert result["clips"] == result["moves"] == result["review"]["shots"] == []
    assert result["duration"] == 0 and result["notes"] == ["all rejected"]
    assert result["review"]["filtered"] == [{**filtered[0], "file": key}]
    assert result["review"]["checked"] == 1 and not engine.saved.exists()


def test_mcp_schema_and_legacy_defaults(flight):
    path, calls = flight
    tools = {t.name: t.input_schema for t in asyncio.run(server.mcp.list_tools())}
    for name, required in (("suggest_edit", "files"), ("auto_camera", "clips")):
        assert tools[name]["required"] == [required]
        fields = tools[name]["properties"]
        assert fields["preset"]["default"] == "auto"
        assert set(fields["preset"]["enum"]) == {"auto", "carve", "dive", "reveal", "rush"}
        assert fields["match_peaks"]["default"] is False and fields["auto_roll"]["default"] is True
        assert fields["curve"]["default"] == MotionCurve().model_dump()
    params = tools["suggest_edit"]["properties"]
    assert params["selection"]["default"] == "classic" and params["quality_filter"]["default"] == "off"
    assert params["transition"]["default"] == "cut" and params["camera_style"]["default"] == "steady"
    legacy = json.loads(server.suggest_edit([str(path)]))
    assert calls == [(30, 5, "16:9", "cut",
                      dict(selection="classic", quality_filter="off", match_peaks=False, progress=None))]
    assert legacy["checked"] == 0 and legacy["filtered"] == []
    assert legacy["style"] == "steady" and legacy["clips"][0]["keyframes"] == nose()
    clip = Clip.model_validate(legacy["clips"][0])
    motion = json.loads(server.auto_camera([clip]))
    assert motion == camera.plan([clip], "16:9", "fpv", 0.8, True)


def test_mcp_suggest_and_reframe_use_the_same_new_options(flight):
    path, _ = flight
    settings = {**SETTINGS, "auto_roll": False}
    selected = json.loads(server.suggest_edit([str(path)], aspect="9:16", **settings))
    clip = Clip(file=str(path), in_=10, out=18)
    revised = json.loads(server.auto_camera([clip], "9:16", "freestyle", 0.9, False,
                                            preset="dive", match_peaks=True))
    assert selected["moves"] == revised["moves"] == [
        dict(clip=1, type="turn", at=0, peak=13.1, strength=0.8, peak_at=3.1)]
    assert selected["clips"][0]["keyframes"] == revised["clips"][0]["keyframes"]
    assert selected["selections"][0]["quality"]["source"] == "lrf"
    assert selected["selection"] == "action" and selected["quality_filter"] == "strict"
    assert selected["curve"] == revised["curve"] == MotionCurve().model_dump()
    assert all(c["motion_curve"] == selected["curve"] for c in selected["clips"])


def test_workbench_freestyle_curve_round_trip_and_classic_reset(flight):
    path, _ = flight
    engine = wb.Engine(path.parent.parent)
    key, = engine._scan()
    curve = dict(x1=.12, y1=.58, x2=.46, y2=.98)
    settings = dict(SETTINGS, curve=curve)
    planned = engine.run("suggest", dict(files=[key], aspect="9:16", **settings), lambda _: None)
    assert len(planned["clips"]) == 2
    assert all(c["motion_curve"] == curve for c in planned["clips"])
    saved = engine.run("save", dict(name="arc", clips=planned["clips"], aspect="9:16", settings=settings),
                       lambda _: None)
    reopened = wb.Engine(path.parent.parent).load(saved["id"])
    assert reopened["settings"] == settings and reopened["clips"] == planned["clips"]
    options = {k: settings[k] for k in wb._Motion.model_fields}
    command = dict(clips=reopened["clips"], aspect="9:16", **options)
    replay = engine.run("camera", command, lambda _: None)
    assert replay["clips"] == planned["clips"]
    classic = engine.run("camera", dict(command, curve=None), lambda _: None)
    assert all(c["motion_curve"] is None for c in classic["clips"])
    assert [(c["in"], c["out"]) for c in classic["clips"]] == [(10, 13.1), (13.1, 18)]
    assert classic["clips"][0]["transition_seconds"] < planned["clips"][0]["transition_seconds"]
    assert classic["clips"][0]["keyframes"] != planned["clips"][0]["keyframes"]


@pytest.fixture
def reviewed(flight):
    path, _ = flight
    engine = wb.Engine(path.parent.parent)
    key, = engine._scan()
    plan = engine.run("suggest", dict(files=[key], aspect="9:16", **SETTINGS), lambda _: None)
    payload = dict(name="海岸动作", settings=SETTINGS, **{k: plan[k] for k in ("clips", "aspect", "review")})
    return engine, key, payload


def test_workbench_review_round_trip_uses_registered_ids_and_source_times(reviewed):
    engine, key, payload = reviewed
    report = payload["review"]
    assert report["sources"] == [key]
    assert report["checked"] == 2 and report["skipped"] == ["bad.OSV"]
    assert report["selection"] == "action" and report["quality_filter"] == "strict"
    assert report["filtered"] == [{"file": key, "in": 0, "out": 8, "reasons": ["dark"], "score": 0.1}]
    assert all(c["file"] == key for c in payload["clips"])
    assert len(report["shots"]) == len(payload["clips"]) == 2
    assert report["shots"][0]["peak"] == 13.1 and "peak" not in report["shots"][1]
    assert all("peak_at" not in r and r["quality"]["samples"] == 3 for r in report["shots"])
    saved = engine.run("save", payload, lambda _: None)
    fresh = wb.Engine(engine.root).load(saved["id"])
    assert fresh["review"] == report and fresh["settings"] == SETTINGS and fresh["clips"] == payload["clips"]
    stored, = engine.saved.glob("*.json")
    raw = json.loads(stored.read_text(encoding="utf-8"))
    assert str(engine.root) not in str(raw) and "test.OSV" not in str(raw)
    raw["review"]["shots"].pop()
    stored.write_text(json.dumps(raw), encoding="utf-8")
    repaired = wb.Engine(engine.root).load(saved["id"])
    assert "review" not in repaired and repaired["clips"] == payload["clips"]


@pytest.mark.parametrize("change", ["count", "peak", "strength", "range", "file", "status"])
def test_mismatched_review_is_rejected_before_saving(reviewed, change):
    engine, _, payload = reviewed
    review = payload["review"]
    if change == "count":
        review["shots"].pop()
    elif change == "peak":
        review["shots"][0]["peak"] = 16.5  # valid source time, wrong half of this split
    elif change == "strength":
        review["shots"][0]["strength"] = 1.1
    elif change == "range":
        review["filtered"][0].update({"in": 5, "out": 3})
    elif change == "file":
        review["filtered"][0]["file"] = "test.OSV"
    else:
        review["shots"][0]["quality"]["status"] = "other"
    with pytest.raises(ValueError):
        engine.run("save", payload, lambda _: None)
    assert not engine.saved.exists()
