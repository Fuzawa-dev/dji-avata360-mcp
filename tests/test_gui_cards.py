"""Offline home-card OCR regressions. No real window or project database is used."""
from types import SimpleNamespace

import pytest

from dji360 import gui


ORIGINAL = "Avata-1015-143522-b47240"
COPY = ORIGINAL + "-副本"
BOX = (646, 1045, 915, 1075)
ENLARGED = (645, 1045, 915, 1074)


def cards(monkeypatch, names, regular, enlarged=()):
    projects = [SimpleNamespace(id=i, name=name) for i, name in names.items()]
    monkeypatch.setattr(gui.draft, "list_projects", lambda: projects)
    st = SimpleNamespace(s=1, rect=lambda: (0, 0, 3840, 2160),
                         ocr=lambda box, zoom: regular if zoom == 1.0 else enlarged)
    return gui._cards(st)


def test_duplicate_and_original_have_distinct_visible_ends(monkeypatch):
    regular = [("Avata-I...7240-副本", BOX), ("Avata-101...22-b47240", (1200, 1045, 1490, 1075))]
    enlarged = [("Avata·1-7240-副本", ENLARGED)]
    assert cards(monkeypatch, {18: ORIGINAL, 19: COPY}, regular, enlarged) == [(19, 736, 895), (18, 1290, 895)]


@pytest.mark.parametrize("label", ["Avata-1…7240-副本", "Avata-I...7240-副本", "Avata-...7240-副本"])
def test_explicit_ellipsis_at_either_scale(monkeypatch, label):
    assert cards(monkeypatch, {19: COPY}, [], [(label, ENLARGED)]) == [(19, 735, 895)]


@pytest.mark.parametrize("label", [
    "Avata-101-22-b47240",  # deleting punctuation would clear the fuzzy threshold
    "Avata·1-7240-副本", "Avata-101...22-b47241", "Avata-102...22-b47240",
    "Avata-1015-143522-b472...", "...ata-1015-143522-b47240", "Av...22-b47240",
])
def test_no_single_dash_or_fuzzy_ellipsis_fallback(monkeypatch, label):
    assert cards(monkeypatch, {18: ORIGINAL, 19: COPY}, [(label, BOX)]) == []


@pytest.mark.parametrize("collision", [COPY, "Avata-1016-123456-aa7240-副本", "Avata-Iabcdef7240-副本"])
def test_nonunique_copy_is_not_actionable(monkeypatch, collision):
    assert cards(monkeypatch, {19: COPY, 20: collision}, [("Avata-I...7240-副本", BOX)],
                 [("Avata·1-7240-副本", ENLARGED)]) == []


def test_conflicting_scales_and_duplicate_positions_are_not_actionable(monkeypatch):
    assert cards(monkeypatch, {18: ORIGINAL, 19: COPY}, [("Avata-I...7240-副本", BOX)],
                 [("Avata-101...22-b47240", ENLARGED)]) == []
    assert cards(monkeypatch, {18: ORIGINAL}, [(ORIGINAL, BOX), (ORIGINAL, (1200, 1045, 1469, 1075))]) == []
    assert cards(monkeypatch, {18: ORIGINAL, 19: ORIGINAL}, [(ORIGINAL, BOX)]) == []


def test_full_name_matching_retains_ordinary_ocr_tolerance(monkeypatch):
    assert cards(monkeypatch, {1: "海岸(测试)-2026"}, [("海岸[测试]·2026", BOX)]) == [(1, 736, 895)]
    assert cards(monkeypatch, {1: "abcdefgh"}, [("abcdeXYZ", BOX)]) == []
    assert cards(monkeypatch, {1: "abcdefgh"}, [("abcdefXY", BOX)]) == [(1, 736, 895)]
