"""Game controllers plugged into this laptop (the Driver Station laptop), through Windows' winmm.

winmm.dll is part of Windows (no native dependency to install, nothing Smart App Control can
block). It lists up to 16 joystick slots; a slot counts when joyGetPosEx answers for it. The
Driver Station assigns its own USB order: this only says how many controllers Windows sees and
their names, not which DS slot each one is in.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass

JOY_RETURNALL = 0xFF
JOYERR_NOERROR = 0


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [(n, wintypes.DWORD) for n in (
        "dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos", "dwUpos", "dwVpos",
        "dwButtons", "dwButtonNumber", "dwPOV", "dwReserved1", "dwReserved2",
    )]


class _JOYCAPSW(ctypes.Structure):
    _fields_ = (
        [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("szPname", wintypes.WCHAR * 32)]
        + [(n, wintypes.UINT) for n in (
            "wXmin", "wXmax", "wYmin", "wYmax", "wZmin", "wZmax", "wNumButtons", "wPeriodMin", "wPeriodMax",
            "wRmin", "wRmax", "wUmin", "wUmax", "wVmin", "wVmax", "wCaps", "wMaxAxes", "wNumAxes", "wMaxButtons",
        )]
        + [("szRegKey", wintypes.WCHAR * 32), ("szOEMVxD", wintypes.WCHAR * 260)]
    )


@dataclass
class Joystick:
    slot: int  # Windows' joystick id, not the Driver Station's slot
    name: str
    buttons: int = 0
    axes: int = 0


def _winmm():
    if sys.platform != "win32":
        return None
    try:
        return ctypes.WinDLL("winmm")
    except OSError:
        return None


def connected() -> list[Joystick] | None:
    """The controllers Windows sees now; None when it can't be read (not Windows)."""
    mm = _winmm()
    if mm is None:
        return None
    out = []
    n = min(int(mm.joyGetNumDevs()), 16)
    for i in range(n):
        info = _JOYINFOEX(dwSize=ctypes.sizeof(_JOYINFOEX), dwFlags=JOY_RETURNALL)
        if mm.joyGetPosEx(i, ctypes.byref(info)) != JOYERR_NOERROR:
            continue
        caps = _JOYCAPSW()
        name = f"Controller {i + 1}"
        buttons = axes = 0
        if mm.joyGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == JOYERR_NOERROR:
            name = caps.szPname.strip() or name
            buttons, axes = caps.wNumButtons, caps.wNumAxes
        out.append(Joystick(i, name, buttons, axes))
    return out
