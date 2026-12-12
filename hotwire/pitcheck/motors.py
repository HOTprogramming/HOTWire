"""The pit test's "Motor faults" row: its YAML section (UI-free).

A faulted motor that just sits there while its partner does the work passes every mechanism
check (the mechanism still gets to its target), so the pit test also grades every CTRE device's
faults. They come from CTRE's own alerts on the SystemCore server: see ctre_alerts.py (the
reading, grading and analysis). The robot's old `HOT/Motors/<name>/Faults` topics
(2027_Biocore_Base `DeviceFaults`, removed 2026-12-12) aren't read any more.

pit_checks.yaml (optional; without it every CTRE device the robot reports is checked):

    motors:
      names: {"Talon FX 16 (RF)": Intake/Pivot}  # names for CTRE's alerts (they only give id and bus)
      expect: [Intake/Pivot, Shooter/Flywheel]   # a missing device fails
    # motors: false                              # no motor fault checks
"""

from __future__ import annotations

from dataclasses import dataclass, field

MOTOR_KEYS = {"expect", "names"}
NAME = "Motor faults"


@dataclass
class MotorCheckCfg:
    enabled: bool = True
    expect: list[str] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # CTRE alert device ("Talon FX 16 (RF)") -> robot name


def parse(raw, errors: list[str]) -> MotorCheckCfg:
    """The `motors:` section of pit_checks.yaml (None = defaults, false = off)."""
    if raw is None or raw is True:
        return MotorCheckCfg()
    if raw is False:
        return MotorCheckCfg(enabled=False)
    if not isinstance(raw, dict):
        errors.append("'motors' must be a mapping (names, expect) or false")
        return MotorCheckCfg()
    cfg = MotorCheckCfg()
    bad = set(map(str, raw)) - MOTOR_KEYS
    if bad:
        errors.append(f"motors: unknown key(s) {sorted(bad)}")
    exp = raw.get("expect")
    if exp is not None:
        if isinstance(exp, (list, tuple)):
            cfg.expect = [str(m).strip().strip("/") for m in exp if str(m).strip()]
        else:
            errors.append("motors: expect must be a list of motor names, e.g. [Intake/Pivot]")
    nm = raw.get("names")
    if nm is not None:
        if isinstance(nm, dict):
            cfg.names = {str(k).strip(): str(v).strip() for k, v in nm.items()}
        else:
            errors.append('motors: names must map CTRE devices to names, e.g. {"Talon FX 16 (RF)": Intake/Pivot}')
    return cfg


def _in(ser, t0: float, t1: float):
    """Samples from t0 to t1, plus the value held at t0."""
    held = [p for p in ser if p[0] <= t0]
    inside = [p for p in ser if t0 < p[0] <= t1]
    return ([held[-1]] if held else []) + inside
