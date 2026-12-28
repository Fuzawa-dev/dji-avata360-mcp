"""Drive DJI Studio's window in the background.

Reads the screen with PrintWindow + Windows OCR + UI Automation and clicks by posting messages to
DJI Studio's own window. The mouse, keyboard focus and other windows are never touched.

Every step checks that DJI Studio reached the expected state and retries if not: Qt swallows the first
click after a popup closes, so a click alone proves nothing.
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as w
import difflib
import os
import re
import stat
import subprocess
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops

import uiautomation as uia
import psutil

from . import draft, install

_user32, _gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
_user32.GetWindowDC.restype = w.HDC
_user32.GetWindowDC.argtypes = [w.HWND]
_user32.ReleaseDC.argtypes = [w.HWND, w.HDC]
_user32.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
_user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_user32.ScreenToClient.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
_user32.FindWindowExW.restype = w.HWND
_user32.FindWindowExW.argtypes = [w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR]
_user32.GetWindow.restype = w.HWND
_user32.GetWindow.argtypes = [w.HWND, w.UINT]
_gdi32.CreateCompatibleDC.restype = w.HDC
_gdi32.CreateCompatibleDC.argtypes = [w.HDC]
_gdi32.CreateCompatibleBitmap.restype = w.HBITMAP
_gdi32.CreateCompatibleBitmap.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.SelectObject.restype = w.HGDIOBJ
_gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
_gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [w.HDC]
_gdi32.GetDIBits.argtypes = [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT]

BASE_DPI = 240  # offsets below were measured at 250 % scaling
LOCK = threading.RLock()


class StudioError(RuntimeError):
    pass


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                ("biClrImportant", w.DWORD)]


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).replace(" ", "")
    return s.replace("一", "-").replace("—", "-").replace("×", "x")


# ---------------------------------------------------------------- finding DJI Studio

def _find_hwnd() -> int | None:
    pids = {p.pid for p in draft.studio_processes()}
    found: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, _):
        pid = w.DWORD()
        _user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and _user32.IsWindowVisible(h):
            t = ctypes.create_unicode_buffer(128)
            _user32.GetWindowTextW(h, t, 128)
            if t.value == "DJI Studio":
                r = w.RECT()
                _user32.GetWindowRect(h, ctypes.byref(r))
                found.append(((r.right - r.left) * (r.bottom - r.top), h))
        return True

    _user32.EnumWindows(cb, 0)
    return max(found)[1] if found else None


def running_version() -> str | None:
    """Version of the editor window, which can differ from the newest installation."""
    hwnd = _find_hwnd()
    if not hwnd:
        return None
    pid = w.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        folder = Path(psutil.Process(pid.value).exe()).parent.name
    except (OSError, psutil.Error):
        return None
    return folder if re.fullmatch(r"\d+(\.\d+)+", folder) else None


class Studio:
    """One DJI Studio main window. Coordinates are pixels from the window's top-left.

    Since 1.2 dialogs open in a second window, "AppOverlay", of the same size exactly on top of the main one;
    while it is up, that is the window to look at and to click.
    """

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.s = _user32.GetDpiForWindow(hwnd) / BASE_DPI
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: restore without stealing focus
            time.sleep(1.0)

    # -- looking
    def rect(self) -> tuple[int, int, int, int]:
        r = w.RECT()
        _user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def overlay(self) -> int | None:
        h = None
        while h := _user32.FindWindowExW(None, h, None, "AppOverlay"):
            if _user32.GetWindow(h, 4) == self.hwnd and _user32.IsWindowVisible(h):  # 4 = GW_OWNER
                return h
        return None

    def shot(self) -> Image.Image:
        im, over = self._capture(self.hwnd), self.overlay()
        if over:
            top = self._capture(over)  # black where it is see-through
            if top.size == im.size:
                r, g, b = top.split()
                solid = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v else 0)
                im = Image.composite(top, im.point(lambda v: v // 2), solid)
        return im

    @staticmethod
    def _capture(hwnd: int) -> Image.Image:
        box = w.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(box))
        W, H = box.right - box.left, box.bottom - box.top
        dc = _user32.GetWindowDC(hwnd)
        mem = _gdi32.CreateCompatibleDC(dc)
        bmp = _gdi32.CreateCompatibleBitmap(dc, W, H)
        old = _gdi32.SelectObject(mem, bmp)
        try:
            if not _user32.PrintWindow(hwnd, mem, 2):  # PW_RENDERFULLCONTENT
                raise StudioError("could not capture the DJI Studio window")
            hdr = _BITMAPINFOHEADER(40, W, -H, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(W * H * 4)
            _gdi32.GetDIBits(mem, bmp, 0, H, buf, ctypes.byref(hdr), 0)
            return Image.frombuffer("RGB", (W, H), buf.raw, "raw", "BGRX", 0, 1)
        finally:
            _gdi32.SelectObject(mem, old)
            _gdi32.DeleteObject(bmp)
            _gdi32.DeleteDC(mem)
            _user32.ReleaseDC(hwnd, dc)

    def ocr(self, box: tuple[int, int, int, int] | None = None, zoom: float = 1.0) -> list[tuple[str, tuple]]:
        """[(normalised text, (x0, y0, x1, y1) in window coordinates)]"""
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        im = self.shot()
        ox, oy = (box[0], box[1]) if box else (0, 0)
        if box:
            im = im.crop(box)
        if zoom != 1:
            im = im.resize((int(im.width * zoom), int(im.height * zoom)), Image.LANCZOS)
        dwr = DataWriter()
        dwr.write_bytes(im.convert("RGBA").tobytes("raw", "BGRA"))
        sb = SoftwareBitmap.create_copy_from_buffer(dwr.detach_buffer(), BitmapPixelFormat.BGRA8, im.width, im.height)
        engine = OcrEngine.try_create_from_language(Language("zh-Hans-CN")) \
            or OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise StudioError("Windows OCR has no language pack installed")

        async def go():
            return await engine.recognize_async(sb)

        out = []
        for line in _run_async(go).lines:
            rs = [x.bounding_rect for x in line.words]
            x0, y0 = min(r.x for r in rs), min(r.y for r in rs)
            x1, y1 = max(r.x + r.width for r in rs), max(r.y + r.height for r in rs)
            out.append((norm_text(line.text), (int(x0 / zoom + ox), int(y0 / zoom + oy),
                                               int(x1 / zoom + ox), int(y1 / zoom + oy))))
        return out

    # -- accessibility
    def root(self):
        return uia.ControlFromHandle(self.hwnd)

    def children(self) -> list:
        return self.root().GetChildren()

    def rel(self, ctrl) -> tuple[int, int, int, int]:
        r, (x0, y0, _, _) = ctrl.BoundingRectangle, self.rect()
        return r.left - x0, r.top - y0, r.right - x0, r.bottom - y0

    def by_id(self, aid: str):
        return next((k for k in self.children() if k.AutomationId == aid), None)

    def dialogs(self) -> list:
        # since 1.2 the editor also keeps a "playerOverlay" window over the player at all times
        found = [k for k in self.children() if k.ControlTypeName == "WindowControl"
                 and k.AutomationId != "playerOverlay" and k.Name != "AppOverlay"]
        over = self.overlay()
        if over:
            found += [k for k in uia.ControlFromHandle(over).GetChildren() if k.ControlTypeName == "WindowControl"]
        return found

    def tabs(self) -> list:
        ts = [k for k in self.children() if k.AutomationId.startswith("delegateItemForProjectListView")]
        return sorted(ts, key=lambda k: int(re.sub(r"\D", "", k.AutomationId) or 0))

    # -- acting
    def message_box(self) -> int | None:
        """A plain Windows dialog of DJI Studio. While one is up, its own windows ignore every click."""
        pid, h = w.DWORD(), None
        _user32.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid))
        while h := _user32.FindWindowExW(None, h, "#32770", None):
            owner = w.DWORD()
            _user32.GetWindowThreadProcessId(h, ctypes.byref(owner))
            if owner.value == pid.value and _user32.IsWindowVisible(h):
                return h
        return None

    def _clear_message_box(self) -> None:
        box = self.message_box()
        if box is None:
            return
        name = ctypes.create_unicode_buffer(200)
        _user32.GetWindowTextW(box, name, 200)
        later = _user32.GetDlgItem(box, 101)
        if later and name.value in ("软件更新", "Software Update"):  # "remind me later": installs and skips nothing
            _user32.PostMessageW(later, 0x00F5, 0, 0)  # BM_CLICK
            end = time.time() + 5
            while time.time() < end:
                time.sleep(0.2)
                if self.message_box() is None:
                    time.sleep(0.5)
                    return
        raise StudioError(f"DJI Studio is showing a window ('{name.value}') that blocks everything else. "
                          "Answer it in DJI Studio, then try again")

    def _target(self) -> int:
        """The window that takes clicks and keys."""
        self._clear_message_box()
        over = self.overlay()
        if over is None:
            return self.hwnd
        if self._click_through(over):
            # clicking the window behind it can make the overlay solid again. With a dialog up, the export button
            # there does nothing.
            button = self.by_id("appBar_exportRectangle")
            if button is not None:
                a, b, c, d = self.rel(button)
                self._send(self.hwnd, (a + c) // 2, (b + d) // 2)
                time.sleep(0.3)
        return over

    @staticmethod
    def _click_through(hwnd: int) -> bool:
        return bool(_user32.GetWindowLongW(hwnd, -20) & 0x20)  # WS_EX_TRANSPARENT

    @contextmanager
    def _pointer(self, hwnd: int, x: int, y: int):
        """Lend the mouse pointer to a click at (x, y) for a moment, if the click would not count without it.

        At every mouse message DJI Studio looks where the real pointer is. While that is not over the dialog, it
        makes the overlay click-through and the message is lost. The pointer goes back to where it was."""
        if hwnd == self.hwnd or not self._click_through(hwnd):
            yield
            return
        was, (x0, y0, _, _) = w.POINT(), self.rect()
        _user32.GetCursorPos(ctypes.byref(was))
        try:
            for dx in (-12, 0, 4):  # it takes a movement over the window, not just being there
                _user32.SetCursorPos(x0 + int(x) + dx, y0 + int(y))
                self._post_move(self.hwnd, x + dx, y)
                end = time.time() + 0.15
                while self._click_through(hwnd) and time.time() < end:
                    time.sleep(0.005)
                if not self._click_through(hwnd):
                    break
            yield
            time.sleep(0.1)
        finally:
            _user32.SetCursorPos(was.x, was.y)

    def _post_move(self, hwnd: int, x: int, y: int) -> int:
        x0, y0, _, _ = self.rect()
        p = w.POINT(x0 + int(x), y0 + int(y))
        _user32.ScreenToClient(hwnd, ctypes.byref(p))
        at = ((p.y & 0xFFFF) << 16) | (p.x & 0xFFFF)
        _user32.PostMessageW(hwnd, 0x0200, 0, at)
        return at

    def _send(self, hwnd: int, x: int, y: int, down: int = 0x0201, up: int = 0x0202, key: int = 1,
              hover: float = 0.08) -> None:
        at = self._post_move(hwnd, x, y)
        time.sleep(hover)
        _user32.PostMessageW(hwnd, down, key, at)
        time.sleep(0.06)
        _user32.PostMessageW(hwnd, up, 0, at)

    def click(self, x: int, y: int, *, hover: float = 0.08) -> None:
        hwnd = self._target()
        with self._pointer(hwnd, x, y):
            self._send(hwnd, x, y, hover=hover)

    def right_click(self, x: int, y: int) -> None:
        hwnd = self._target()
        with self._pointer(hwnd, x, y):
            self._send(hwnd, x, y, 0x0204, 0x0205, 2, 0.15)

    def type_text(self, text: str) -> None:
        hwnd = self._target()
        for ch in text:
            _user32.PostMessageW(hwnd, 0x0102, ord(ch), 1)
            time.sleep(0.03)

    def press_enter(self) -> None:
        hwnd = self._target()
        _user32.PostMessageW(hwnd, 0x0100, 0x0D, 0x001C0001)
        time.sleep(0.05)
        _user32.PostMessageW(hwnd, 0x0101, 0x0D, 0xC01C0001)

    def click_ctrl(self, ctrl) -> None:
        a, b, c, d = self.rel(ctrl)
        self.click((a + c) // 2, (b + d) // 2)

    def wheel(self, x: int, y: int, notches: int) -> None:
        x0, y0, _, _ = self.rect()
        wp = ((notches * 120) & 0xFFFF) << 16
        lp = (((y0 + int(y)) & 0xFFFF) << 16) | ((x0 + int(x)) & 0xFFFF)
        hwnd = self._target()
        with self._pointer(hwnd, x, y):
            _user32.PostMessageW(hwnd, 0x020A, wp, lp)

    def until(self, act: Callable[[], None], done: Callable[[], bool], what: str, tries: int = 6,
              wait: float = 2.0) -> None:
        """Do `act` until `done`; never repeats the action once the state is reached."""
        if done():
            return
        for _ in range(tries):
            act()
            end = time.time() + wait
            while time.time() < end:
                time.sleep(0.25)
                if done():
                    time.sleep(0.25)
                    return
        p = w.POINT()
        _user32.GetCursorPos(ctypes.byref(p))
        x0, y0, x1, y1 = self.rect()
        hint = (" The mouse pointer is resting on DJI Studio's window, which can cancel background clicks: "
                "move it off the window and try again.") if x0 <= p.x < x1 and y0 <= p.y < y1 else ""
        raise StudioError(f"DJI Studio did not respond: {what}.{hint}")


def _run_async(factory):
    box: dict = {}

    def target():
        try:
            box["v"] = asyncio.run(factory())
        except BaseException as e:  # re-raised in the caller's thread
            box["e"] = e

    t = threading.Thread(target=target)
    t.start()
    t.join(30)
    if "e" in box:
        raise box["e"]
    if "v" not in box:
        raise StudioError("OCR timed out")
    return box["v"]


def _launch(exe: Path) -> None:
    """Start DJI Studio the way a double-click does: from Explorer, not as a child of this server.

    MCP clients stop a server by killing everything it started (on Windows through a job object), and a DJI
    Studio started here would go down with it, unsaved work and all."""
    if not draft.studio_running():
        subprocess.run(["explorer.exe", str(exe)], timeout=30)  # explorer hands it to the shell and exits


@contextmanager
def studio(launch: bool = True):
    """Exclusive access to the DJI Studio window (starts DJI Studio if it is not running)."""
    with LOCK, uia.UIAutomationInitializerInThread():
        hwnd = _find_hwnd()
        if hwnd is None and launch:
            exe = install.exe()
            if exe is None:
                raise StudioError("DJI Studio not found; set the DJI_STUDIO_EXE environment variable")
            _launch(exe)
            end = time.time() + 60
            while hwnd is None and time.time() < end:
                time.sleep(1)
                hwnd = _find_hwnd()
            time.sleep(5)
        if hwnd is None:
            raise StudioError("DJI Studio is not running")
        yield Studio(hwnd)


# ---------------------------------------------------------------- projects

def _is_home(st: Studio) -> bool:
    return st.by_id("appBar_exportRectangle") is None and any(t.startswith("最近项目") for t, _ in st.ocr())


def go_home(st: Studio) -> None:
    _no_dialog(st)
    def click_home():
        # The autosave indicator between Menu and Home can change width, including
        # after crash recovery. Home sits immediately to the left of the first tab.
        tabs = st.tabs()
        if not tabs:
            raise StudioError("cannot locate the home button: no project tab is visible")
        a, b, _, d = st.rel(tabs[0])
        st.click(a - round(42 * st.s), (b + d) // 2)

    st.until(click_home, lambda: _is_home(st), "open the home page")


def _no_dialog(st: Studio) -> None:
    dialogs = st.dialogs()
    if dialogs:
        if any(k.AutomationId == "confirmBtnForHomeViewConfirm" for dlg in dialogs for k in dlg.GetChildren()):
            raise StudioError("DJI Studio is asking for a decision on its home page. Check the recovery prompt "
                              "before continuing. No choice was made.")
        raise StudioError("a dialog is open in DJI Studio; close it first")


def project_name(pid: int) -> str:
    for p in draft.list_projects():
        if p.id == pid:
            return p.name
    raise StudioError(f"no DJI Studio project with id {pid}")


def _card_candidates(text: str, projects: list[tuple[int, str, str]]) -> tuple[float, set[int]]:
    """An explicit middle ellipsis requires two matching ends, even if fuzzy matching would pass."""
    text = norm_text(text)
    ellipsis = re.search(r"\.{2,}", text) or re.search(r"-\.|\.-", text)
    if ellipsis:
        start, end = text[:ellipsis.start()], text[ellipsis.end():]
        ids = {pid for pid, name, _ in projects if name == text}
        if len(start) >= 3 and len(end) >= 3:
            for pid, name, _ in projects:
                if len(name) <= len(start) + len(end) or not name.endswith(end):
                    continue
                # OCR can read the leading 1 of a workbench timestamp as I.
                # Keep literal matches too, so a real I/1 collision stays ambiguous.
                prefix = start
                if (re.fullmatch(r"Avata-\d{4}-\d{6}-[a-f0-9]{6}(?:-副本)?", name)
                        and re.fullmatch(r"Avata-[I0-9]{1,4}", start)):
                    prefix = start.replace("I", "1")
                if name.startswith(prefix):
                    ids.add(pid)
        return 1.0, ids

    label = _bare(text)
    exact = {pid for pid, _, bare in projects if label and label == bare}
    if exact:
        return 1.0, exact
    scored = []
    for pid, name, bare in projects:
        # Reject the whole reading. Skipping only the apparent truncation could
        # promote a lower scoring neighbour (e.g. the duplicate) to first place.
        if len(name) > len(text) and any(name.startswith(text[:i]) and name.endswith(text[i + 1:])
                                         for i in range(3, len(text) - 3) if text[i] == "-"):
            return 0, set()
        scored.append((difflib.SequenceMatcher(None, label, bare).ratio(), pid))
    score = max((r for r, _ in scored), default=0)
    return score, {pid for r, pid in scored if r == score}


def _cards(st: Studio) -> list[tuple[int, int, int]]:
    """Only uniquely identified home page cards, as (project id, thumbnail centre x, y)."""
    projects = [(p.id, norm_text(p.name), _bare(norm_text(p.name))) for p in draft.list_projects()]
    top = int(540 * st.s)
    W, H = st.rect()[2] - st.rect()[0], st.rect()[3] - st.rect()[1]
    best: list[list] = []  # [score, x0, y0, matching ids]; OCR at two sizes, the better reading of a label wins
    for zoom in (1.0, 1.6):
        for text, (x0, y0, x1, y1) in st.ocr((int(500 * st.s), top, W, H), zoom):
            score, ids = _card_candidates(text, projects)
            if score < 0.75:
                continue
            entry = [score, x0, y0, ids]
            same = next((e for e in best if abs(e[1] - x0) < 120 * st.s and abs(e[2] - y0) < 40 * st.s), None)
            if same is None:
                best.append(entry)
            elif score > same[0]:
                same[:] = entry
            elif score == same[0] and ids != same[3]:
                same[3] = set()  # conflicting readings at the same position
    visible = [pid for _, _, _, ids in best for pid in ids]
    return [(pid, x0 + int(90 * st.s), y0 - int(150 * st.s)) for _, x0, y0, ids in best if len(ids) == 1
            for pid in ids if visible.count(pid) == 1]


def _tab_ids(label: str, names: list[tuple[str, int]]) -> list[int]:
    """Studio abbreviates long tabs in the middle. Require both visible ends to match exactly."""
    label = norm_text(label)
    # On dimmed tabs OCR can merge two dots into a dash. A plain hyphen
    # is common in project names and must never act as a wildcard.
    parts = re.fullmatch(r"(.{3,}?)(?:\.{2,}|-\.|\.-)(.{3,})", label)
    if not parts:
        return [pid for name, pid in names if label and name == label]
    start, end = parts.groups()
    return [pid for name, pid in names if name == label or (
        len(name) > len(start) + len(end) and name.startswith(start) and name.endswith(end))]


def project_tabs(st: Studio) -> list[int]:
    """Project IDs in visual order, including tabs restored after an abnormal exit."""
    ids = draft.open_project_ids(strict=True, with_tab_check=True)
    tabs = st.tabs()
    if len(ids) == len(tabs) and len(set(ids)) == len(ids):
        return ids
    # A recovered tab can stay missing even after more projects have opened.
    # Only accept exact, unambiguous names. Never use fuzzy card matching here.
    names = [(norm_text(p.name), p.id) for p in draft.list_projects()]
    visible = []
    for tab in tabs:
        box = st.rel(tab)
        # Windows OCR can split one character into radicals on a dimmed,
        # inactive tab. Retry at a larger scale only after a complete miss.
        readings = []
        for zoom in (1.0, 1.1, 1.6, 2.0):
            label = "".join(t for t, _ in st.ocr(box, zoom))
            readings.append(label)
            matches = _tab_ids(label, names)
            if matches:
                break
        if len(matches) != 1 or matches[0] in visible:
            raise StudioError(f"Cannot verify the project tabs after recovery (tab {readings!r}, "
                              f"{len(matches)} matches). Save and reopen DJI Studio.")
        visible.append(matches[0])
    if not set(ids).issubset(visible) or len(st.tabs()) != len(visible):
        raise StudioError("DJI Studio's open project list is changing. Retry after it finishes saving.")
    return visible


def open_project(st: Studio, pid: int) -> None:
    _no_dialog(st)
    ids = project_tabs(st)
    if pid in ids:  # already open: select its tab
        st.click_ctrl(st.tabs()[ids.index(pid)])
        st.until(lambda: st.click_ctrl(st.tabs()[ids.index(pid)]),
                 lambda: st.by_id("appBar_exportRectangle") is not None, f"select project {pid}")
        time.sleep(0.8)
        return
    name = project_name(pid)
    go_home(st)
    W = st.rect()[2] - st.rect()[0]
    for _ in range(12):
        for x, y in [(x, y) for cid, x, y in _cards(st) if cid == pid]:
            before = set(project_tabs(st))
            st.until(lambda: st.click(x, y), lambda: st.by_id("appBar_exportRectangle") is not None,
                     f"open project '{name}'", wait=6)
            end = time.time() + 6
            while time.time() < end and len(st.tabs()) == len(before):
                time.sleep(0.3)
            after = set(project_tabs(st))
            if pid in after:
                time.sleep(1.5)
                return
            for wrong in after - before:  # same name, other project
                close_project(st, wrong)
            go_home(st)
        st.wheel(W // 2, int(1200 * st.s), -5)
        time.sleep(0.8)
    raise StudioError(f"project '{name}' (id {pid}) was not found on DJI Studio's home page")


def _card_menu(st: Studio, pid: int, item: str) -> tuple[int, int]:
    """Right-click a project card and pick a menu item by its exact text (never by position)."""
    go_home(st)
    spots = [(x, y) for cid, x, y in _cards(st) if cid == pid]
    if len(spots) != 1:
        raise StudioError(f"project {pid} is not uniquely visible on the home page ({len(spots)} matches)")
    x, y = spots[0]
    st.until(lambda: st.right_click(x, y), lambda: bool(st.dialogs()), "open the project menu")
    time.sleep(0.4)
    menu = st.rel(st.dialogs()[0])
    box = (x - int(30 * st.s), y - int(20 * st.s), x + int(330 * st.s), y + int(420 * st.s))

    def dismiss():
        st.click(int(1700 * st.s), int(1500 * st.s))  # empty area

    def pick():  # reads the menu again before every click: 删除 sits right next to the other items
        for zoom in (1.6, 1.0, 2.0):
            hits = [r for t, r in st.ocr(box, zoom) if t == item]
            if len(hits) == 1:
                a, b, c, d = hits[0]
                st.click((a + c) // 2, (b + d) // 2)
                return
        dismiss()
        raise StudioError(f"menu item '{item}' was not found")

    def gone() -> bool:  # closed, or replaced by another popup (the rename box)
        dialogs = st.dialogs()
        return not dialogs or st.rel(dialogs[0]) != menu

    try:
        st.until(pick, gone, f"choose '{item}'", wait=1.5)
    except StudioError:
        dismiss()
        raise
    return x, y


def duplicate_project(st: Studio, pid: int) -> int:
    before = {p.id for p in draft.list_projects()}
    _card_menu(st, pid, "复制草稿")
    end = time.time() + 15
    while time.time() < end:
        time.sleep(0.5)
        new = [p.id for p in draft.list_projects() if p.id not in before]
        if len(new) > 1:
            raise StudioError("several new projects appeared. Cannot identify the duplicate, so none was emptied")
        if new and draft.draft_dir(new[0]).is_dir():
            time.sleep(1.0)
            if {p.id for p in draft.list_projects()} - before == set(new):
                return new[0]
            raise StudioError("the project list changed while copying. No project was emptied")
    raise StudioError(f"DJI Studio did not duplicate project {pid}")


def rename_project(st: Studio, pid: int, name: str) -> None:
    old = {p.id: p.name for p in draft.list_projects()}
    x, _ = _card_menu(st, pid, "重命名")
    end = time.time() + 4
    while time.time() < end and not st.dialogs():
        time.sleep(0.2)
    time.sleep(0.6)
    edits = st.dialogs()
    if len(edits) != 1 or not (st.rel(edits[0])[0] <= x <= st.rel(edits[0])[2]):
        raise StudioError("the rename box did not open")
    st.type_text(name)
    time.sleep(0.3)
    st.press_enter()
    time.sleep(1.2)
    now = {p.id: p.name for p in draft.list_projects()}
    changed = {i: (old[i], now.get(i)) for i in old if now.get(i) != old[i]}
    if set(changed) - {pid}:
        raise StudioError(f"renamed the wrong project: {changed}")
    if now.get(pid) != name:
        raise StudioError(f"rename failed: the project is called '{now.get(pid)}'")


def new_project(st: Studio, name: str, template: int | None = None, ratio: str | None = None) -> int:
    """DJI Studio throws away empty projects when they close, so start from a duplicate and empty it."""
    if ratio is not None:
        draft.parse_ratio(ratio)
    _no_dialog(st)
    opened = project_tabs(st)
    if template is None:
        candidates = [p for p in draft.list_projects() if p.format == "nova"]
        nova = [p for p in candidates if p.id not in opened] or candidates
        if not nova:
            raise StudioError("create one project with a clip in DJI Studio first; new ones are made from it")
        template = nova[0].id
    pid = duplicate_project(st, template)
    draft.make_blank(pid, ratio)
    rename_project(st, pid, name)
    return pid


def close_project(st: Studio, pid: int) -> None:
    """Close a project's tab. DJI Studio saves it on close."""
    _no_dialog(st)
    ids = project_tabs(st)
    if pid not in ids:
        return
    tabs = st.tabs()
    if len(tabs) != len(ids):
        raise StudioError(f"DJI Studio shows {len(tabs)} tabs but lists {len(ids)} open projects; close the tab by hand")
    _, b, c, d = st.rel(tabs[ids.index(pid)])
    # A retry at the old coordinates could close the neighbour after the tabs shifted.
    st.click(c - int(37 * st.s), (b + d) // 2, hover=0.3)
    end = time.monotonic() + 8
    while time.monotonic() < end:
        if len(st.tabs()) == len(ids) - 1 and pid not in draft.open_project_ids(strict=True, with_tab_check=True):
            if project_tabs(st) == [x for x in ids if x != pid]:
                break
        time.sleep(0.3)
    else:
        raise StudioError(f"could not verify that project {pid} closed. Check its tab before retrying.")
    time.sleep(1.0)


# ---------------------------------------------------------------- export

def _confirm(st: Studio):
    for dlg in st.dialogs():
        for k in dlg.GetChildren():
            if k.AutomationId == "globalExportConfirm":
                return dlg, k
    return None, None


def _export_open(st: Studio) -> bool:
    return _confirm(st)[1] is not None


def open_export_dialog(st: Studio) -> None:
    def act():
        k = st.by_id("appBar_exportRectangle")
        if k is None:
            raise StudioError("no project is open in DJI Studio")
        st.click_ctrl(k)

    st.until(act, lambda: _export_open(st), "open the export dialog", wait=5)
    time.sleep(0.8)


def cancel_export_dialog(st: Studio) -> None:
    def act():
        dlg, ok = _confirm(st)
        buttons = [k for k in dlg.GetChildren() if k.ControlTypeName == "ButtonControl" and not k.AutomationId]
        st.click_ctrl(buttons[-1])

    if _export_open(st):
        st.until(act, lambda: not st.dialogs(), "close the export dialog")


def _form(st: Studio):
    dlg, _ = _confirm(st)
    if dlg is None:
        raise StudioError("the export dialog is not open")
    pane = next(k for k in dlg.GetChildren() if k.ControlTypeName == "PaneControl")
    return pane, {k.Name or k.ControlTypeName: k for k in reversed(pane.GetChildren())}


def _row(st: Studio, label: str) -> tuple[int, tuple[int, int, int, int]]:
    """(y centre of a form row, form pane rect). The form scrolls: for 全景视频 it has two more rows, and 码率 is
    below the fold."""
    for scroll in (0, -3, -3, 12):
        pane, _ = _form(st)
        box = st.rel(pane)
        if scroll:
            st.wheel((box[0] + box[2]) // 2, (box[1] + box[3]) // 2, scroll)
            time.sleep(0.6)
        for text, (x0, y0, x1, y1) in st.ocr(box):
            if text == label and x0 < box[0] + 200 * st.s and y1 < box[3] - 30 * st.s:
                return (y0 + y1) // 2, box
    raise StudioError(f"'{label}' is not shown in the export dialog")


def _row_value(st: Studio, label: str) -> str:
    y, box = _row(st, label)
    vals = [t for t, (x0, y0, _, y1) in st.ocr(box) if abs((y0 + y1) // 2 - y) < 25 * st.s and x0 > box[0] + 140 * st.s]
    return vals[0] if vals else ""


def _popup(st: Studio) -> bool:
    return len(st.dialogs()) >= 2


def _options(st: Studio, label_y: int, box) -> list[tuple[str, int, int]]:
    """Items of the open dropdown: (text, x, y)."""
    left, right = box[0] + int(150 * st.s), box[2]
    area = (left, label_y + int(40 * st.s), right, st.rect()[3] - st.rect()[1] - int(20 * st.s))
    items = []
    for text, (x0, y0, x1, y1) in st.ocr(area, zoom=1.6):
        indent = (x0 - left) / st.s
        text = re.sub(r"^[✓✔√vV~\-]+", "", text) if indent < 90 else text
        if 35 <= indent <= 150:
            items.append((text, (x0 + x1) // 2, (y0 + y1) // 2))
    return items


def _find_in_list(st: Studio, label_y: int, box, pick: Callable[[str], bool]) -> tuple[tuple | None, list[str]]:
    """Look through the open dropdown for an item. The list shows about five items and scrolls (60fps sits
    below the fold while 50fps is chosen), so it is read from the top down. Returns (item or None, all items)."""
    def scroll(items, notches):
        st.wheel(items[len(items) // 2][1], items[len(items) // 2][2], notches)
        time.sleep(0.4)

    items = _options(st, label_y, box)
    if items:
        scroll(items, 10)  # to the top
        items = _options(st, label_y, box)
    names: list[str] = []
    while items:
        names += [t for t, _, _ in items if t not in names]
        hit = next((i for i in items if pick(i[0])), None)
        if hit:
            return hit, names
        scroll(items, -1)
        after = _options(st, label_y, box)
        if [i[0] for i in after] == [i[0] for i in items]:
            break
        items = after
    return None, names


def _bare(t: str) -> str:
    return re.sub(r"[^0-9a-z一-鿿]", "", t.lower())


def _number(t: str) -> str:
    """The leading number of an option ('60' in '60fps', '4' in '4K-3840x2160'): it has to match exactly."""
    m = re.match(r"\D*(\d+)", norm_text(t))
    return m.group(1) if m else ""


def choose(st: Studio, label: str, want: str) -> str:
    """Set one dropdown of the export dialog; returns the value DJI Studio now shows."""
    want_n = norm_text(want)
    now = _row_value(st, label)
    if norm_text(now).lower().startswith(want_n.lower()):
        return now
    y, box = _row(st, label)
    st.until(lambda: st.click(box[2] - int(140 * st.s), y), lambda: _popup(st), f"open the {label} list", wait=1.5)
    match, names = _find_in_list(st, y, box, lambda t: t.lower() == want_n.lower())
    if match is None:  # OCR slips, such as '60fbs'; never another number
        close = difflib.get_close_matches(want_n.lower(), [n.lower() for n in names], 1, 0.6)
        if close and _number(close[0]) == _number(want_n):
            match, _ = _find_in_list(st, y, box, lambda t: t.lower() == close[0])
    if match is None:
        st.until(lambda: st.click(box[2] - int(140 * st.s), y), lambda: not _popup(st), f"close the {label} list", wait=1.5)
        raise StudioError(f"{label} has no option '{want}'. Offered: {names}")
    st.until(lambda: st.click(match[1], match[2]), lambda: not _popup(st), f"pick {want} in {label}", wait=1.5)
    time.sleep(0.6)
    now = _row_value(st, label)
    if not _bare(now).startswith(_bare(match[0])[:3]) or _number(now) != _number(want_n):
        raise StudioError(f"{label}: wanted {want}, DJI Studio shows '{now}'")
    return now


def list_options(st: Studio, label: str) -> list[str]:
    y, box = _row(st, label)
    st.until(lambda: st.click(box[2] - int(140 * st.s), y), lambda: _popup(st), f"open the {label} list", wait=1.5)
    _, names = _find_in_list(st, y, box, lambda t: False)
    st.until(lambda: st.click(box[2] - int(140 * st.s), y), lambda: not _popup(st), f"close the {label} list", wait=1.5)
    return names


def set_kind(st: Studio, panorama: bool) -> None:
    name = "全景视频" if panorama else "视频"
    _, form = _form(st)
    box = form.get(name)
    if box is None:
        if panorama:
            raise StudioError("this project cannot be exported as 全景视频")
        return

    def checked() -> bool:
        try:
            return _form(st)[1][name].GetTogglePattern().ToggleState == 1
        except Exception:
            return False

    if not checked():
        pane = st.rel(_form(st)[0])  # back to the top of the form, where the choice is
        st.wheel((pane[0] + pane[2]) // 2, (pane[1] + pane[3]) // 2, 12)
        time.sleep(0.5)
        st.until(lambda: st.click_ctrl(_form(st)[1][name]), checked, f"select {name}", wait=1.5)
        time.sleep(0.6)


def set_name(st: Studio, name: str) -> None:
    edit = _form(st)[1].get("EditControl")
    edit = edit or next(k for k in _form(st)[0].GetChildren() if k.ControlTypeName == "EditControl")
    edit.GetValuePattern().SetValue(name)
    time.sleep(0.4)
    if edit.GetValuePattern().Value != name:
        raise StudioError("could not set the export file name")


def export_folder(st: Studio | None = None) -> Path:
    """The folder DJI Studio exports to (its own setting; shown as 保存路径)."""
    ini = draft.DJI_ROOT / "setting.ini"
    for line in ini.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("key_export_folder="):
            return Path(line.split("=", 1)[1].strip().strip('"'))
    raise StudioError("DJI Studio's export folder is unknown")


def export_jobs(limit: int = 5, *, output_folder: Path | None = None) -> list[dict]:
    """DJI Studio's recent export jobs, newest first."""
    out = []
    for jid, path, state, created in draft._db_rows(
            f"select id, outPath, state, createTime from composeList order by id desc limit {int(limit)}"):
        p = Path(path or "")
        if output_folder is not None and p.parent != output_folder:
            continue
        try:
            info = p.lstat() if output_folder is not None else p.stat()
            if output_folder is not None and (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            size = info.st_size if stat.S_ISREG(info.st_mode) else 0
        except OSError:
            size = 0
        out.append({"job": jid, "output": str(p), "status": {1: "exporting", 2: "done"}.get(state, f"state {state}"),
                    "started": created, "size_mb": round(size / 1e6, 1)})
    return out


def _check_export_dialogs(st: Studio, pid: int) -> None:
    """Distinguish a duplicated project's offline media bin from missing timeline sources."""
    dialogs = st.dialogs()
    if not dialogs:
        return
    if len(dialogs) == 1:
        lines = st.ocr(st.rel(dialogs[0]))
        if {"链接媒体", "媒体名称", "源地址"}.issubset({t for t, _ in lines}):
            _, doc = draft.load(pid)
            assets = [n for n in doc["data"]["nodes"] if n["__type__"] == "Asset" and n.get("type") == 1]
            files = [Path(n.get("locator", "")) for n in assets]
            if files and all(p.is_absolute() and p.is_file() for p in files):
                raise StudioError(f"Studio is asking to link media. All {len(files)} timeline video sources "
                                  f"of project {pid} exist. Check for unused offline media inherited from "
                                  "the template in the project bin. Nothing was relinked.")
            raise StudioError(f"Studio is asking to link media. Check the timeline sources for project {pid} "
                              "before exporting. Nothing was relinked.")
    _no_dialog(st)


def start_export(st: Studio, pid: int, name: str | None, panorama: bool, resolution: str | None, fps: int | None,
                 bitrate: str | None, expected_duration: float | None = None, expected_clips: int | None = None,
                 *, output_folder: Path | None = None) -> dict:
    def recent():
        return export_jobs(20, output_folder=output_folder) if output_folder is not None else export_jobs(20)

    _check_export_dialogs(st, pid)
    open_project(st, pid)
    _check_export_dialogs(st, pid)
    open_export_dialog(st)
    try:
        set_kind(st, panorama)
        if resolution:
            choose(st, "分辨率", resolution)
        if fps:
            choose(st, "帧率", f"{fps}fps")
        if bitrate:
            choose(st, "码率", bitrate)
        base = name or project_name(pid)
        base = re.sub(r'[\\/:*?"<>|]', "_", base)
        base = base[:-4] if base.lower().endswith(".mp4") else base
        # 360° exports go to their own folder, so look everywhere DJI Studio has exported to
        folders = ({output_folder} if output_folder is not None else
                   {export_folder(), Path.home() / "Videos", *(Path(j["output"]).parent for j in export_jobs(50))})
        final, n = base, 2
        while any(os.path.lexists(f / f"{final}.mp4") for f in folders):
            final, n = f"{base} ({n})", n + 1
        set_name(st, final)
        settings = {k: _row_value(st, k) for k in ("分辨率", "帧率", "码率")}
        before = {j["job"] for j in recent()}
        draft.check_export_cut(pid, expected_duration, expected_clips)
        if output_folder is not None and export_folder() != output_folder:
            raise StudioError("DJI Studio 的保存路径已变更，请重新检查导出位置。")
        st.until(lambda: st.click_ctrl(_confirm(st)[1]), lambda: not _export_open(st), "start the export", wait=5)
    except Exception:
        try:
            cancel_export_dialog(st)
        except StudioError:
            pass  # what went wrong first is what matters
        raise
    end = time.time() + 20
    while time.time() < end:
        new = [j for j in recent() if j["job"] not in before and
               (output_folder is None or Path(j["output"]).stem == final)]
        if new:
            return {**new[0], "settings": settings}
        time.sleep(0.5)
    raise StudioError("DJI Studio closed the export dialog but no export job appeared")


def wait_export(job: int, seconds: float, *, output_folder: Path | None = None) -> dict:
    end = time.time() + seconds
    while True:
        jobs = export_jobs(20, output_folder=output_folder) if output_folder is not None else export_jobs(20)
        j = next((x for x in jobs if x["job"] == job), None)
        if j is None or j["status"] != "exporting" or time.time() >= end:
            return j or {"job": job, "status": "unknown"}
        time.sleep(1.5)
