"""Motor faults from CTRE's alerts (UI-free): the robot's motors, CANcoders and Pigeon.

The robot code puts every CTRE device in CTRE's `AlertableCollection("CTRE")` (2027_Biocore_Base
`Kraken.ALERTS`). The SystemCore's own NT server (port 6810, `SystemReader`) shows each alert as

    /Netcomm/Alerts/CTRE/<level>/<Device> <id> ("<bus>") <Kind>/active   int: 0 = off, else when it went on
    /Netcomm/Alerts/CTRE/<level>/<Device> <id> ("<bus>") <Kind>/text     'Talon FX 9 ("RF"): Fault_RotorFault1 - ...'

Seen on the robot 2026-12-12 (722 topics): Device = "Talon FX", "CANcoder", "Pigeon 2"; Kind =
IsConnected, HasReset, FirmVersCheck, Fault_<Name> and StickyFault_<Name> (Tuner X's fault names;
CANcoders have Fault_BadMagnet). CTRE's levels don't follow how bad it is (Fault_RotorFault1 is
level 2 = info, StickyFault_Hardware level 1), so HOTWire grades by the Kind:

    IsConnected (on = NOT connected), Fault_*     fail
    StickyFault_*, HasReset, FirmVersCheck, other warn

The alerts only name the CAN id and bus, so `motors: names:` in pit_checks.yaml can give them the
robot's names ("Talon FX 16 (RF)": Intake/Pivot).

A pit test records each alert's `active` value from the SystemCore server on the app tick (times
are the robot code server's clock, like the rest of the recording) and its text once it's on.
"""

from __future__ import annotations

import re
import time

ROOT = "/Netcomm/Alerts/CTRE"
DISCOVER_S = 1.0  # after recording starts, wait this long for the alert values to arrive
_NAME_RE = re.compile(r'^(?P<dev>.+?) (?P<id>\d+) \("(?P<bus>[^"]*)"\) (?P<kind>\S+)$')


def parse(topic: str) -> tuple[str, str, str] | None:
    """'/Netcomm/Alerts/CTRE/2/Talon FX 9 ("RF") Fault_RotorFault1/active'
    -> ('Talon FX 9 (RF)', 'Fault_RotorFault1', 'active')."""
    if not topic.startswith(ROOT + "/"):
        return None
    parts = topic[len(ROOT) + 1 :].split("/")
    if len(parts) != 3 or not parts[0].isdigit():
        return None
    m = _NAME_RE.match(parts[1])
    if not m:
        return None
    return f"{m['dev']} {m['id']} ({m['bus']})", m["kind"], parts[2]


def grade(kind: str) -> str:
    return "fail" if kind == "IsConnected" or kind.startswith("Fault_") else "warn"


def describe(kind: str) -> str:
    if kind == "IsConnected":
        return "not connected (CAN)"
    if kind == "HasReset":
        return "reset or power cycled"
    if kind == "FirmVersCheck":
        return "firmware version check"
    if kind.startswith("StickyFault_"):
        return "sticky " + kind[len("StickyFault_") :]
    if kind.startswith("Fault_"):
        return kind[len("Fault_") :]
    return kind


def explanation(text) -> str:
    """CTRE's explanation from an alert text ('...: Fault_BadMagnet - The magnet distance ...')."""
    t = str(text or "")
    return t.split(" - ", 1)[1].strip() if " - " in t else ""


def devices_in_topics(names) -> list[str]:
    return sorted({p[0] for n in names if (p := parse(n))})


def active_topics(names) -> list[str]:
    return sorted(n for n in names if (p := parse(n)) and p[2] == "active")


def _on(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0


def live_status(topic_names, get, names: dict[str, str] | None = None) -> tuple[int, list[str], int]:
    """For the header: (devices, problems like 'Intake/Pivot: RotorFault1', sticky/other warnings)."""
    names = names or {}
    topic_names = list(topic_names)
    devs = devices_in_topics(topic_names)
    problems: dict[str, list[str]] = {}
    warns = 0
    for t in active_topics(topic_names):
        if not _on(get(t)):
            continue
        dev, kind, _ = parse(t)
        if grade(kind) == "fail":
            problems.setdefault(dev, []).append(describe(kind))
        else:
            warns += 1
    out = [f"{names.get(d, d)}: {', '.join(sorted(k))}" for d, k in sorted(problems.items())]
    return len(devs), out, warns


class AlertWatch:
    """While a pit test records: subscribe to the CTRE alerts on the SystemCore server and keep every
    change of each alert's `active` value (and its text once on). stop() drops the subscription."""

    def __init__(self, sys_nt, robot_nt):
        self.sys_nt, self.robot_nt = sys_nt, robot_nt
        self.rec: dict[str, list] = {}
        self.devices: list[str] | None = None  # None = still looking
        self.t0 = 0.0
        self._uid = None
        self._wall0 = 0.0
        self._last: dict[str, object] = {}

    def start(self, t0: float) -> None:
        self.t0 = t0
        self._wall0 = time.time()
        self._uid = self.sys_nt.subscribe([ROOT + "/"], prefix=True, periodic=0.2)

    def _now(self) -> float:
        return self.robot_nt.server_time_us() / 1e6

    def tick(self) -> str:
        """Call while recording; returns a log line once the devices are found."""
        if self._uid is None:
            return ""
        first = self.devices is None
        if first and time.time() - self._wall0 < DISCOVER_S:
            return ""
        names = [t.name for t in self.sys_nt.topics()]
        t = self.t0 if first else self._now()  # the first look holds from the start of the run
        for topic in active_topics(names):
            v = self.sys_nt.get(topic)
            if v is None or self._last.get(topic) == v:
                continue
            self._last[topic] = v
            self.rec.setdefault(topic, []).append((t, v))
            if _on(v):
                txt = topic[: -len("active")] + "text"
                self.rec.setdefault(txt, []).append((t, str(self.sys_nt.get(txt) or "")))
        if not first:
            return ""
        self.devices = devices_in_topics(names)
        return (f"Pit test: checking {len(self.devices)} CTRE device(s) for faults (alerts)" if self.devices
                else "")

    def snapshot(self) -> dict:
        return {k: list(v) for k, v in self.rec.items()}

    def stop(self) -> dict:
        if self._uid is not None:
            self.sys_nt.unsubscribe(self._uid)
            self._uid = None
        return self.snapshot()


def devices_in_recording(rec: dict) -> list[str]:
    return devices_in_topics(k for k, v in rec.items() if v)


def analyze_alerts(cfg, rec: dict, devices: list[str] | None, t0: float, t1: float, final: bool) -> list:
    """One CheckResult "Motor faults" from CTRE alerts. cfg: motors.MotorCheckCfg (names, expect)."""
    from hotwire.pitcheck.analyze import Metric
    from hotwire.pitcheck.cameras import _result
    from hotwire.pitcheck.motors import NAME, _in

    if not cfg.enabled:
        return []
    if devices is None:
        if final:
            m = Metric(f"{ROOT}/", "motors", None, "", "warn", "recording stopped before the motors were checked")
            return [_result(NAME, [m], t0, t1, True, m.detail)]
        return [_result(NAME, [], t0, t1, False, "looking for CTRE alerts on the SystemCore…")]
    names = cfg.names or {}
    by_dev: dict[str, list[tuple[str, str, float]]] = {d: [] for d in devices}  # dev -> (status, text, first on)
    for topic, ser in rec.items():
        p = parse(topic)
        if not p or p[2] != "active" or p[0] not in by_dev:
            continue
        dev, kind, _ = p
        on = [t for t, v in _in(ser, t0, t1) if _on(v)]
        if not on:
            continue
        why = describe(kind)
        expl = explanation(next((v for _, v in reversed(rec.get(topic[: -len("active")] + "text", [])) if v), ""))
        when = "the whole test" if on[0] <= t0 else f"from {on[0] - t0:.1f} s"
        detail = f"{why} ({when})" + (f": {expl}" if expl and grade(kind) == "fail" else "")
        by_dev[dev].append((grade(kind), detail, on[0]))

    ms: list = []
    problems: list[str] = []
    shown = {names.get(d, d) for d in devices}
    for want in cfg.expect:
        if want not in shown and want not in devices:
            ms.append(Metric(f"{ROOT}/", want, None, "no faults", "fail", "not in the robot's CTRE alerts (device missing?)"))
            problems.append(f"{want}: not published")
    for dev in devices:
        label = names.get(dev, dev)
        issues = sorted(by_dev[dev], key=lambda i: (i[0] != "fail", i[2]))
        if not issues:
            ms.append(Metric(f"{ROOT}/{dev}", label, 0.0, "no faults", "pass"))
            continue
        status = issues[0][0]
        ms.append(Metric(f"{ROOT}/{dev}", label, float(len(issues)), "no faults", status, "; ".join(i[1] for i in issues)))
        if status == "fail":
            problems.append(f"{label}: {issues[0][1].split(' (')[0]}")
    if problems:
        note = problems[0] + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else "")
    else:
        warns = [m for m in ms if m.status == "warn"]
        note = f"{len(devices)} CTRE devices OK" + (f", {len(warns)} with sticky faults or resets" if warns else "")
    return [_result(NAME, ms, t0, t1, final, note)]
