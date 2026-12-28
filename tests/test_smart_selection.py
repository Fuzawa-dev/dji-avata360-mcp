"""Selection is deterministic and inspects only the final, non-overlapping source windows."""
import json
from pathlib import Path
from random import Random

import pytest

from dji360 import highlights as H, peaks, quality


def event(kind, start, end, score):
    return {"type": kind, "in": start, "out": end, "score": score}


@pytest.fixture
def flights(monkeypatch):
    data = {}
    monkeypatch.setattr(H.telemetry, "source_stamps", lambda file: (Path(file).name, None))
    monkeypatch.setattr(H, "_analyse", lambda file, _: data[file])
    monkeypatch.setattr(H.flightview, "keyframes", lambda *args: ([{"t": 0}], []))
    monkeypatch.setattr(peaks, "detect", lambda *args: pytest.fail("unexpected peak search"))
    monkeypatch.setattr(quality, "assess", lambda *args, **kw: pytest.fail("unexpected quality check"))
    return data


def test_classic_default_and_distinct_edit_preferences(flights):
    flights["A.OSV"] = H.Flight("A.OSV", 30000, [
        event("dive", 3, 7, .40), event("cruise", 10, 14, .77), event("climb", 18, 22, .84)
    ], [])
    default = H.suggest(list(flights), 4, 4)
    assert default == H.suggest(list(flights), 4, 4, selection="classic", match_peaks=False, quality_filter="off")
    assert default["checked"] == 0 and default["filtered"] == []
    assert default["selections"] == [{"type": "climb", "clip": 1, "at": 0, "score": .84}]
    for style, expected in [("action", "dive"), ("scenic", "cruise"), ("balanced", "climb")]:
        pick, = H.suggest(list(flights), 4, 4, selection=style)["selections"]
        assert pick["type"] == expected
        if style != "balanced":
            assert f"{style}_priority" in pick["reasons"]


def test_balanced_prefers_new_flights_and_movement(flights):
    flights["A.OSV"] = H.Flight("A.OSV", 25000, [event("turn", 1, 5, .98), event("turn", 15, 19, .93)], [])
    flights["B.OSV"] = H.Flight("B.OSV", 12000, [event("climb", 4, 8, .30)], [])
    classic = H.suggest(list(flights), 8, 4)
    assert [c["file"] for c in classic["clips"]] == ["A.OSV", "A.OSV"]
    edit = H.suggest(list(flights), 8, 4, selection="balanced")
    assert [c["file"] for c in edit["clips"]] == ["A.OSV", "B.OSV"]
    assert {"source_variety", "motion_variety"} <= set(edit["selections"][1]["reasons"])


def test_final_window_checked_after_peak_alignment_and_replaced_on_rejection(flights, monkeypatch):
    flights["A.OSV"] = H.Flight("A.OSV", 15000, [event("turn", 4, 9, .97)], [])
    flights["B.OSV"] = H.Flight("B.OSV", 12000, [event("turn", 2, 8, .70)], [])
    progress, checks = [], []

    def detect(file, a, b, kind):
        assert kind == "turn"
        t = 8.25 if file == "A.OSV" else 6.5
        assert a <= t < b
        return {"time": t, "strength": .72}

    def assess(file, start, stop, *, mode):
        checks.append((file, start, stop, mode))
        if file == "A.OSV":
            return {"status": "reject", "reasons": ["black"], "score": 0}
        return {"status": "pass", "reasons": [], "score": .9}

    monkeypatch.setattr(peaks, "detect", detect)
    monkeypatch.setattr(quality, "assess", assess)
    edit = H.suggest(list(flights), 4, 4, selection="action", quality_filter="strict",
                     match_peaks=True, progress=progress.append)
    assert checks == [("A.OSV", 6.25, 10.25, "strict"), ("B.OSV", 4.5, 8.5, "strict")]
    assert edit["checked"] == 2
    assert edit["filtered"] == [{"file": "A.OSV", "in": 6.25, "out": 10.25, "reasons": ["black"], "score": 0}]
    clip, = edit["clips"]
    pick, = edit["selections"]
    assert clip["file"] == "B.OSV" and (clip["in"], clip["out"]) == (4.5, 8.5)
    assert (pick["peak"], pick["strength"], pick["quality"]["score"]) == (6.5, .72, .9)
    assert {"peak_aligned", "replacement"} <= set(pick["reasons"])
    assert progress and all(isinstance(text, str) and ".OSV" not in text for text in progress)


def test_peak_near_gps_gap_does_not_cross_it(flights, monkeypatch):
    flights["A.OSV"] = H.Flight("A.OSV", 20000, [event("turn", 6, 10, .97)], [10, 10.3])

    def detect(file, start, end, kind):
        assert (start, end) == (6, 9)
        return {"time": 8.7, "strength": .9}

    monkeypatch.setattr(peaks, "detect", detect)
    edit = H.suggest(["A.OSV"], 4, 4, match_peaks=True)
    clip, = edit["clips"]
    pick, = edit["selections"]
    assert clip["out"] == 9 and clip["in"] == 5
    assert {"peak_near_edge", "gps_avoided"} <= set(pick["reasons"])
    assert pick["peak"] == 8.7


def test_unsafe_windows_never_fill_a_short_cut_even_without_events(flights):
    flights["A.OSV"] = H.Flight("A.OSV", 10000, [], [5, 5.2])
    edit = H.suggest(["A.OSV", "./A.OSV"], 20, 4, selection="scenic")
    assert edit["duration"] == 7.8
    assert [(c["in"], c["out"]) for c in edit["clips"]] == [(0, 4), (6.2, 10)]
    assert edit["skipped"][0]["reason"] == "duplicate path"
    assert all("fallback" in pick["reasons"] for pick in edit["selections"])
    assert any("No source range" in note for note in edit["notes"])


@pytest.mark.parametrize("throws", [False, True])
def test_failed_detectors_or_invalid_results_are_non_destructive(flights, monkeypatch, throws):
    flights["A.OSV"] = H.Flight("A.OSV", 10000, [], [])

    def unavailable(*args, **kwargs):
        if throws:
            raise OSError("offline")
        return {"time": float("nan"), "strength": .5, "status": "reject", "score": float("nan"), "reasons": []}

    monkeypatch.setattr(peaks, "detect", unavailable)
    monkeypatch.setattr(quality, "assess", unavailable)
    edit = H.suggest(list(flights), 4, 4, quality_filter="balanced", match_peaks=True)
    json.dumps(edit, allow_nan=False)
    pick, = edit["selections"]
    assert edit["checked"] == 1 and edit["filtered"] == []
    assert edit["duration"] == 4 and "peak" not in pick and "strength" not in pick
    assert pick["quality"]["status"] == "unknown"
    assert "quality_unknown" in pick["reasons"]


def test_rejection_budget_stops_without_reusing_or_keeping_bad_ranges(flights, monkeypatch):
    flights["A.OSV"] = H.Flight("A.OSV", 500000, [], [])
    monkeypatch.setattr(quality, "assess", lambda *args, **kwargs:
                        {"status": "reject", "score": .05, "reasons": ["frozen"]})
    edit = H.suggest(list(flights), 4, 4, quality_filter="strict")
    assert edit["clips"] == edit["selections"] == []
    assert edit["duration"] == 0
    spans = sorted((c["in"], c["out"]) for c in edit["filtered"])
    assert 1 < len(spans) == edit["checked"] <= 13
    assert all(end <= start for (_, end), (start, _) in zip(spans, spans[1:]))
    assert any("bounded" in note for note in edit["notes"])


def test_short_flights_can_supply_whole_cut_without_overrunning_screened_ranges(flights, monkeypatch):
    for i in range(10):
        name = f"short{i}.OSV"
        flights[name] = H.Flight(name, 3000, [], [])
    monkeypatch.setattr(quality, "assess", lambda *args, **kwargs: {"status": "pass", "score": 1, "reasons": []})
    edit = H.suggest(list(flights), 30, 20, quality_filter="balanced")
    assert edit["duration"] == 30 and edit["checked"] == 10
    assert H.suggest(["short0.OSV"], 3, 2, selection="action")["duration"] == 3


@pytest.mark.parametrize("kwargs", [{"selection": "invalid"}, {"quality_filter": "invalid"},
                                    {"match_peaks": 1}, {"progress": "invalid"}])
def test_bad_inputs_fail_before_file_access(monkeypatch, kwargs):
    monkeypatch.setattr(H.telemetry, "source_stamps", lambda *_: pytest.fail("should not read footage"))
    with pytest.raises(ValueError):
        H.suggest(["A.OSV"], **kwargs)


def test_mixed_accepted_and_rejected_ranges_remain_in_safe_gaps(monkeypatch):
    rng = Random(88)
    monkeypatch.setattr(peaks, "detect", lambda file, a, b, kind: {"time": a + .73 * (b - a), "strength": .5})
    monkeypatch.setattr(quality, "assess", lambda *args, **kw:
                        {"status": "reject", "score": 0, "reasons": ["black"]} if rng.random() < .25 else
                        {"status": "pass", "score": 1, "reasons": []})
    for _ in range(150):
        flights = []
        for i in range(rng.randint(1, 6)):
            ms = rng.randint(1000, 39000)
            jumps = [rng.randint(0, ms) / 1000 for _ in range(rng.randint(0, 3))]
            flights.append(H.Flight(str(i), ms, [event("turn", 0, ms / 1000, rng.random())], jumps))
        target = rng.randint(1000, 90000)
        takes, filtered, checked = H._plan(flights, target, rng.randint(2000, 20000), "balanced",
                                           "strict", True, None, [])
        assert len(takes) + len(filtered) == checked
        assert sum(c.end - c.start for c in takes) <= target
        assert all(c.start / 1000 <= c.details["peak"] < c.end / 1000 for c in takes)
        windows = [(c.source, c.start, c.end) for c in takes]
        windows += [(int(c["file"]), round(c["in"] * 1000), round(c["out"] * 1000)) for c in filtered]
        windows.sort()
        assert all(i != j or b <= c for (i, _, b), (j, c, _) in zip(windows, windows[1:]))
        for i, a, b in windows:
            assert 0 <= a <= b - 1000 and b <= flights[i].duration
            assert all(b <= round(t * 1000) - 1000 or a >= round(t * 1000) + 1000 for t in flights[i].jumps)
