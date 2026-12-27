"""What happens when DJI Studio puts a plain Windows dialog in front of everything. Nothing here touches a window."""
from types import SimpleNamespace

import pytest

from dji360 import gui


@pytest.fixture
def studio(monkeypatch):
    def make(title, has_later_button=True):
        st, pressed = gui.Studio.__new__(gui.Studio), []
        up = [True]

        def press(hwnd, msg, a, b):
            pressed.append((hwnd, msg))
            up[0] = False

        def text(hwnd, buf, n):
            buf.value = title

        monkeypatch.setattr(gui, "_user32", SimpleNamespace(
            GetWindowTextW=text, GetDlgItem=lambda box, i: 77 if has_later_button and i == 101 else 0, PostMessageW=press))
        monkeypatch.setattr(st, "message_box", lambda: 5 if up[0] else None, raising=False)
        monkeypatch.setattr(gui.time, "sleep", lambda s: None)
        return st, pressed
    return make


def test_the_update_prompt_is_put_off(studio):
    st, pressed = studio("软件更新")
    st._clear_message_box()
    assert pressed == [(77, 0x00F5)]


@pytest.mark.parametrize("title, later", [("保存失败", True), ("软件更新", False)])
def test_any_other_dialog_is_left_for_the_user(studio, title, later):
    st, pressed = studio(title, later)
    with pytest.raises(gui.StudioError, match=title):
        st._clear_message_box()
    assert pressed == []


def test_invalid_ratio_is_rejected_before_copying(monkeypatch):
    monkeypatch.setattr(gui, "duplicate_project", lambda *args: pytest.fail("copied a project"))
    with pytest.raises(ValueError, match="aspect ratio"):
        gui.new_project(None, "test", 1, "0:1")


@pytest.mark.parametrize("present", [True, False])
def test_offline_bin_and_missing_timeline_are_diagnosed_without_clicks(monkeypatch, tmp_path, present):
    source = tmp_path / "local.OSV"
    if present:
        source.touch()
    doc = {"data": {"nodes": [{"__type__": "Asset", "type": 1, "locator": source.as_posix()},
                              {"__type__": "Asset", "type": 17, "locator": "LOG_Avata360_DLogM"}]}}
    monkeypatch.setattr(gui.draft, "load", lambda pid: (None, doc))
    st = SimpleNamespace(dialogs=lambda: [1], rel=lambda d: (0, 0, 500, 500),
                         ocr=lambda box: [(t, box) for t in ("链接媒体", "媒体名称", "源地址", "取消")],
                         click=lambda *_: pytest.fail("must not decide for user"))
    with pytest.raises(gui.StudioError, match="unused offline" if present else "Check the timeline sources"):
        gui._check_export_dialogs(st, 17)


def test_ambiguous_duplicate_is_never_emptied(monkeypatch):
    monkeypatch.setattr(gui, "_no_dialog", lambda st: None)
    monkeypatch.setattr(gui, "project_tabs", lambda st: [])
    before = [SimpleNamespace(id=1)]
    projects = iter([before, [*before, SimpleNamespace(id=2), SimpleNamespace(id=3)]])
    monkeypatch.setattr(gui.draft, "list_projects", lambda: next(projects))
    monkeypatch.setattr(gui, "_card_menu", lambda *args: None)
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)
    monkeypatch.setattr(gui.draft, "make_blank", lambda *args: pytest.fail("emptied a project"))
    with pytest.raises(gui.StudioError, match="several new projects"):
        gui.new_project(None, "test", 1)


def test_home_button_tracks_first_tab_not_width_of_autosave_label(monkeypatch):
    clicks = []
    st = SimpleNamespace(s=1, dialogs=lambda: [], tabs=lambda: ["tab"], rel=lambda tab: (472, 10, 922, 75),
                         click=lambda x, y: clicks.append((x, y)), until=lambda act, *args: act())
    gui.go_home(st)
    assert clicks == [(430, 42)]


@pytest.fixture
def recovered(monkeypatch, tmp_path):
    state = tmp_path / "project_json.json"
    state.write_text('{"isNormalClosed":false,"openedProject":[13]}')
    monkeypatch.setattr(gui.draft, "OPEN_JSON", state)
    projects = [SimpleNamespace(id=12, name="dji360 标定测试"), SimpleNamespace(id=13, name="MCP060Test")]
    monkeypatch.setattr(gui.draft, "list_projects", lambda: projects)
    labels = ["dji360标定测试", "MCP060Test"]
    st = SimpleNamespace(s=1, dialogs=lambda: [], tabs=lambda: list(range(len(labels))),
                         rel=lambda i: (472 + 460*i, 10, 922 + 460*i, 75),
                         ocr=lambda box, zoom=1: [(labels[(box[0]-472)//460], box)])
    return st, state, labels, projects


def test_restored_tab_can_be_absent_from_the_saved_ids(recovered):
    st, state, labels, _ = recovered
    assert gui.project_tabs(st) == [12, 13]
    labels.pop()
    state.write_text('{"isNormalClosed":false}')
    assert gui.project_tabs(st) == [12]
    with pytest.raises(RuntimeError, match="Cannot verify"):
        gui.draft.open_project_ids(strict=True)


def test_mismatch_requires_unique_full_names(recovered):
    st, state, labels, projects = recovered
    labels[0] = "dji360标定"
    with pytest.raises(gui.StudioError, match="Cannot verify"):
        gui.project_tabs(st)
    labels[0] = "dji360标定测试"
    projects.append(SimpleNamespace(id=14, name=labels[0]))
    with pytest.raises(gui.StudioError, match="Cannot verify"):
        gui.project_tabs(st)
    state.write_text("{}")
    with pytest.raises(RuntimeError, match="Cannot verify"):
        gui.project_tabs(st)


def test_inactive_tab_ocr_gets_another_scale_after_a_miss(recovered):
    st, _, labels, projects = recovered
    projects[0].name = "宇治吉野天野 航拍素材"
    labels[0] = "宇治吉野...航拍素材"
    read = st.ocr
    st.ocr = lambda box, zoom: [("宇氵台吉野...航拍素材", box)] if zoom == 1 else read(box, zoom)
    assert gui.project_tabs(st) == [12, 13]


def test_recovered_long_tab_needs_an_explicit_ellipsis_and_unique_ends(recovered):
    st, state, labels, projects = recovered
    projects[0].name = "宇治吉野天野 航拍素材"
    projects.append(SimpleNamespace(id=14, name=projects[0].name + "-副本"))
    for label in ("宇治吉野…航拍素材", "宇治吉野...航拍素材", "宇治吉野-.航拍素材"):
        labels[0] = label
        assert gui.project_tabs(st) == [12, 13]
    for partial in ("宇治吉野航拍素材", "宇治吉野-航拍素材", "宇治吉野...", "宇治...素材", "宇治吉野...航拍素"):
        labels[0] = partial
        with pytest.raises(gui.StudioError, match="Cannot verify"):
            gui.project_tabs(st)
    projects.append(SimpleNamespace(id=15, name="宇治吉野另一次航拍素材"))
    labels[0] = "宇治吉野...航拍素材"
    with pytest.raises(gui.StudioError, match="2 matches"):
        gui.project_tabs(st)


def test_close_checks_visible_order_after_recovery(recovered, monkeypatch):
    st, state, labels, _ = recovered
    clicks = []

    def close(x, y, **kwargs):
        clicks.append((x, y))
        labels.pop()
        state.write_text('{"isNormalClosed":false,"openedProject":[]}')

    st.click = close
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)
    gui.close_project(st, 13)
    assert clicks == [(1345, 42)] and gui.project_tabs(st) == [12]
