"""CAN bus health checks for the pit test (UI-free).

The robot publishes each CAN bus's health live (2027_Biocore_Base `first.lib.CanBusStatus`, CTRE
`CANBus.getStatus()`, twice a second; read-only for us):

    /HOT/CAN/<bus>/State           string  ErrorActive = normal (ErrorPassive / BusOff = trouble)
    /HOT/CAN/<bus>/Status          string  OK when the status could be read
    /HOT/CAN/<bus>/UtilizationPct  double  bus use, %
    /HOT/CAN/<bus>/ErrorCount      int     bus errors (a counter)
    /HOT/CAN/<bus>/BusOffCount     int     times the bus went off (a counter)
    /HOT/CAN/<bus>/TxFullCount     int     times the transmit buffer was full (a counter)

Buses: the mechanism CANivore (RF), the drive CANivore (DT), can_s0. Every bus is found by
itself (any /HOT/CAN/<bus>/UtilizationPct), so a new bus needs no HOTWire change.

One CheckResult "CAN bus" with, per bus:
    use above max_util_pct (70 %)              fail
    ErrorCount went up more than max_errors    fail
    BusOffCount went up                        fail
    State not ErrorActive                      fail
    TxFullCount went up                        warn
    Status not OK                              warn (couldn't read the bus)
    an expected bus that isn't published       fail

pit_checks.yaml (optional):

    can:
      expect: [RF, DT]      # a missing bus fails
      max_util_pct: 70
      max_errors: 0         # how much ErrorCount may go up during the run
    # can: false            # no CAN bus checks
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from hotwire.pitcheck.motors import _in

ROOT = "/HOT/CAN"
KEYS = ("State", "Status", "UtilizationPct", "ErrorCount", "BusOffCount", "TxFullCount")
CAN_KEYS = {"expect", "max_util_pct", "max_errors"}
NAME = "CAN bus"
DISCOVER_S = 1.0  # after recording starts, wait this long for the buses' topics to be announced
GOOD_STATE = "ErrorActive"


@dataclass
class CanCheckCfg:
    enabled: bool = True
    expect: list[str] = field(default_factory=list)
    max_util_pct: float = 70.0
    max_errors: float = 0.0


def parse(raw, errors: list[str]) -> CanCheckCfg:
    """The `can:` section of pit_checks.yaml (None = defaults, false = off)."""
    if raw is None or raw is True:
        return CanCheckCfg()
    if raw is False:
        return CanCheckCfg(enabled=False)
    if not isinstance(raw, dict):
        errors.append("'can' must be a mapping (expect, max_util_pct, max_errors) or false")
        return CanCheckCfg()
    cfg = CanCheckCfg()
    bad = set(map(str, raw)) - CAN_KEYS
    if bad:
        errors.append(f"can: unknown key(s) {sorted(bad)}")
    exp = raw.get("expect")
    if exp is not None:
        if isinstance(exp, (list, tuple)):
            cfg.expect = [str(b).strip().strip("/") for b in exp if str(b).strip()]
        else:
            errors.append("can: expect must be a list of bus names, e.g. [RF, DT]")
    for key in ("max_util_pct", "max_errors"):
        if key in raw:
            try:
                setattr(cfg, key, float(raw[key]))
            except (TypeError, ValueError):
                errors.append(f"can: {key} must be a number")
    return cfg


def buses_in_topics(names) -> list[str]:
    out = set()
    pre, suf = ROOT + "/", "/UtilizationPct"
    for n in names:
        if n.startswith(pre) and n.endswith(suf) and len(n) > len(pre) + len(suf):
            out.add(n[len(pre) : -len(suf)])
    return sorted(out)


def topics_for(buses: list[str]) -> list[str]:
    return [f"{ROOT}/{b}/{k}" for b in buses for k in KEYS]


def buses_in_recording(rec: dict) -> list[str]:
    return [b for b in buses_in_topics(rec) if rec.get(f"{ROOT}/{b}/UtilizationPct")]


class CanWatch:
    """While a pit test records: find the buses (topics-only subscription), then record their topics
    with a 2nd Recorder. stop() drops every subscription (rule 7)."""

    def __init__(self, nt, cfg: CanCheckCfg):
        self.nt, self.cfg = nt, cfg
        self.buses: list[str] | None = None  # None = still looking
        self.rec = None
        self.t0 = 0.0
        self._disc_uid = None
        self._wall0 = 0.0

    def start(self, t0: float) -> None:
        self.t0 = t0
        self._wall0 = time.time()
        self._disc_uid = self.nt.subscribe([ROOT + "/"], prefix=True, topics_only=True)

    def tick(self) -> str:
        """Call while recording; returns a log line once the buses are found."""
        if self.buses is not None or time.time() - self._wall0 < DISCOVER_S:
            return ""
        from hotwire.pitcheck.recorder import Recorder

        found = buses_in_topics(t.name for t in self.nt.topics())
        self._unsubscribe()
        self.buses = sorted(set(found) | set(self.cfg.expect))
        if self.buses:
            self.rec = Recorder(self.nt, topics_for(self.buses))
            self.rec.start()
            self.t0 = self.rec.t_start_us / 1e6
        return (f"Pit test: checking {len(found)} CAN bus(es)" if found
                else "Pit test: the robot doesn't publish CAN bus health (HOT/CAN/<bus>/...)")

    def snapshot(self) -> dict:
        return self.rec.snapshot() if self.rec is not None else {}

    def _unsubscribe(self) -> None:
        if self._disc_uid is not None:
            self.nt.unsubscribe(self._disc_uid)
            self._disc_uid = None

    def stop(self) -> dict:
        """Stops everything; returns the bus recording."""
        self._unsubscribe()
        data = {}
        if self.rec is not None:
            self.rec.stop()
            data = self.rec.snapshot()
            self.rec = None
        return data


def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rise(samples) -> float:
    """How much a counter went up (only the increases count, so a robot code restart doesn't hide them)."""
    vals = [x for x in (_num(v) for _, v in samples) if x is not None]
    return sum(max(0.0, b - a) for a, b in zip(vals, vals[1:]))


def analyze_can(cfg: CanCheckCfg, rec: dict, buses: list[str] | None, t0: float, t1: float, final: bool) -> list:
    """One CheckResult "CAN bus" (empty list when turned off). buses: None = still looking (live)."""
    from hotwire.pitcheck.analyze import Metric
    from hotwire.pitcheck.cameras import _result

    if not cfg.enabled:
        return []
    if buses is None:
        if final:
            m = Metric(f"{ROOT}/", "CAN", None, "", "warn", "recording stopped before the CAN buses were checked")
            return [_result(NAME, [m], t0, t1, True, m.detail)]
        return [_result(NAME, [], t0, t1, False, "looking for CAN buses on NetworkTables…")]
    if not buses:
        m = Metric(f"{ROOT}/", "CAN", None, "", "info",
                   "the robot doesn't publish CAN bus health (HOT/CAN/<bus>/...): older robot code?")
        return [_result(NAME, [m], t0, t1, final, m.detail)]

    ms: list = []
    problems: list[str] = []
    lim = cfg.max_util_pct
    for bus in buses:
        base = f"{ROOT}/{bus}"
        util = _in(rec.get(f"{base}/UtilizationPct", []), t0, t1)
        if not util:
            ms.append(Metric(f"{base}/UtilizationPct", f"{bus}: use", None, f"≤ {lim:g} %", "fail",
                             "not on NetworkTables (bus missing?)"))
            problems.append(f"{bus}: not published")
            continue
        peak = max((x for x in (_num(v) for _, v in util) if x is not None), default=None)
        if peak is None:
            ms.append(Metric(f"{base}/UtilizationPct", f"{bus}: use", None, f"≤ {lim:g} %", "warn", "no numbers"))
        else:
            bad = peak > lim
            ms.append(Metric(f"{base}/UtilizationPct", f"{bus}: use", round(peak, 1), f"≤ {lim:g} %",
                             "fail" if bad else "pass", f"peak {peak:.0f} %" + (" (too busy)" if bad else "")))
            if bad:
                problems.append(f"{bus}: {peak:.0f} % use")
        for key, label, limit, status, why in (
            ("ErrorCount", "errors", cfg.max_errors, "fail", "bus errors"),
            ("BusOffCount", "bus off", 0.0, "fail", "the bus went off"),
            ("TxFullCount", "transmit full", 0.0, "warn", "the transmit buffer was full"),
        ):
            samples = _in(rec.get(f"{base}/{key}", []), t0, t1)
            if not samples:
                continue
            r = rise(samples)
            over = r > limit
            ms.append(Metric(f"{base}/{key}", f"{bus}: {label}", r, f"+{limit:g} at most",
                             status if over else "pass", f"went up by {r:g} ({why})" if over else ""))
            if over and status == "fail":
                problems.append(f"{bus}: {label} +{r:g}")
        states = [str(v) for _, v in _in(rec.get(f"{base}/State", []), t0, t1) if str(v)]
        if states:
            wrong = sorted(set(s for s in states if s != GOOD_STATE))
            ms.append(Metric(f"{base}/State", f"{bus}: state", None, GOOD_STATE, "fail" if wrong else "pass",
                             f"was {', '.join(wrong)}" if wrong else ""))
            if wrong:
                problems.append(f"{bus}: {', '.join(wrong)}")
        status_vals = [str(v) for _, v in _in(rec.get(f"{base}/Status", []), t0, t1) if str(v)]
        not_ok = sorted(set(s for s in status_vals if s != "OK"))
        if not_ok:
            ms.append(Metric(f"{base}/Status", f"{bus}: status", None, "OK", "warn",
                             f"couldn't read the bus: {', '.join(not_ok)}"))

    if problems:
        note = problems[0] + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else "")
    else:
        warns = [m for m in ms if m.status == "warn"]
        note = f"{len(buses)} bus(es) OK" + (f", {len(warns)} warning(s)" if warns else "")
    return [_result(NAME, ms, t0, t1, final, note)]
