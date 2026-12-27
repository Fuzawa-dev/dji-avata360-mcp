"""The DJI Studio installation: where it is, which version, and the D-Log M LUT that ships with it."""
from __future__ import annotations

import os
import re
import winreg
from pathlib import Path

import psutil

TESTED_VERSIONS = ("1.0.0.30440", "1.2.46.36626")  # writing, opening and exporting projects was checked with these
_excluded_drives: frozenset[str] = frozenset()


def exclude_drives(*drives: str) -> None:
    """Limit installation discovery in a dedicated process such as the local workbench."""
    global _excluded_drives, _found
    _excluded_drives = frozenset(d.upper().rstrip(":") + ":" for d in drives)
    _found = None


def _allowed(path: Path) -> bool:
    return not _excluded_drives or (
        path.is_absolute() and len(path.drive) == 2 and path.drive.upper() not in _excluded_drives
    )


def _find() -> Path | None:
    env = os.environ.get("DJI_STUDIO_EXE")
    if env and _allowed(Path(env)) and Path(env).exists():
        return Path(env)
    for p in psutil.process_iter(["name", "exe"]):
        if (p.info["name"] or "").lower() == "dji studio.exe" and p.info["exe"]:
            exe = Path(p.info["exe"])
            if not _allowed(exe):
                continue
            launcher = exe.parent.parent / "DJI Studio.exe"
            return launcher if launcher.exists() else exe
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(root, key) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sk:
                                if "DJI Studio" in winreg.QueryValueEx(sk, "DisplayName")[0]:
                                    loc = Path(winreg.QueryValueEx(sk, "InstallLocation")[0]) / "DJI Studio.exe"
                                    if _allowed(loc) and loc.exists():
                                        return loc
                        except OSError:
                            continue
            except OSError:
                continue
    for drive in "CDEFG":
        if drive + ":" in _excluded_drives:
            continue
        for base in ("", "Program Files/"):
            p = Path(f"{drive}:/{base}DJI Studio/DJI Studio.exe")
            if p.exists():
                return p
    return None


_found: Path | None = None


def exe() -> Path | None:
    global _found
    if _found is None or not _found.exists():
        _found = _find()
    return _found


def _version_dirs() -> list[Path]:
    """Installed versions, newest first. The launcher sits next to one folder per version."""
    launcher = exe()
    if launcher is None:
        return []
    for root in (launcher.parent, launcher.parent.parent):
        dirs = [d for d in root.iterdir() if re.fullmatch(r"\d+(\.\d+)+", d.name) and (d / "DJI Studio.exe").exists()]
        if dirs:
            return sorted(dirs, key=lambda d: [int(x) for x in d.name.split(".")], reverse=True)
    return []


def version() -> str | None:
    try:
        dirs = _version_dirs()
    except OSError:
        return None
    return dirs[0].name if dirs else None


def version_warning() -> str | None:
    v = version()
    if v is None or v in TESTED_VERSIONS:
        return None
    return (f"DJI Studio {v} is installed, but this server was tested with {' and '.join(TESTED_VERSIONS)}. Its project format may have "
            "changed: try a new project first (dji_new_project) and check that it opens before editing a real one.")


def dlogm_lut() -> Path | None:
    """DJI's own Avata 360 D-Log M to Rec.709 LUT."""
    try:
        for d in _version_dirs():
            cubes = sorted((d / "filter" / "LUT" / "LOG_Avata360_DLogM").glob("*.cube"))
            if cubes:
                return cubes[0]
    except OSError:
        pass
    return None
