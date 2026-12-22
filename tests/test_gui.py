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
