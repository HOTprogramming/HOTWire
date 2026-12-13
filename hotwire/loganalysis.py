"""Offline log analysis (UI-free): what went wrong in a match, from the saved logs.

Input: a robot .wpilog (DataLogManager logs every NT topic, so HOTVision's camera and heartbeat
topics are in it) and, when it was copied next to it, the Driver Station's own log
(`ds/FIRST_DS_<UTC>.wpilog`, same name time within 30 s: battery, radio link, robot code status,
console errors, alerts, CAN use). Local files only: no robot connection, no gate.

Each check gives one Finding: pass / warn / fail / info / "no data", a one-line summary and
detail lines with the time ("1:23" = minutes into the match, counted from the first enable; from
the start of the log when the robot was never enabled). Problems while the robot was enabled count
more than the same thing while disabled (a Jetson reboot in the queue is fine, during auto it isn't).

Results are saved next to the log: <log>.analysis.txt (the short report) and <log>.analysis.json
(also the cache: reused while it's newer than the log and ANALYSIS_VERSION matches).
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from hotwire import dslogs, energy
from hotwire.pitcheck import ctre_alerts
from hotwire.pitcheck.wpilog import read_wpilog
from hotwire.systemserver import _varint, control_word_from_proto, decode_control

ANALYSIS_VERSION = 1
JSON_SUFFIX = ".analysis.json"
TEXT_SUFFIX = ".analysis.txt"

# limits
BATTERY_FAIL_V = 7.0  # brownout territory
BATTERY_WARN_V = 8.0
BATTERY_START_WARN_V = 12.3  # at the first enable: a tired battery
LOST_PACKETS_WARN = 50  # while enabled
CAN_WARN_PCT, CAN_FAIL_PCT = 70.0, 90.0
CAM_MIN_FPS = 30.0
CAM_STALL_S = 1.0  # frame_age_s above this = frames stopped
FPS_GRACE_S = 2.0  # after an enable or a reconnect, fps may still be low
HEARTBEAT_GAP_S = 2.0  # HOTVision publishes every 0.25 s
JETSON_TEMP_WARN_C = 90.0

# Driver Station log entries (read_wpilog names: "/DS:/Dscomm/...")
DS = "/DS:/Dscomm/"
DS_BATTERY = DS + "Status/Power/Battery"
DS_CONTROL = DS + "Control/Robot/ControlData"
DS_TCP = DS + "Status/Connection/HasTcpConn"
DS_NOT_UPDATING = DS + "Status/Robot/ControlDataNotUpdating"
DS_LOST = DS + "Status/Timing/LostPackets"
DS_USER_CODE = DS + "Status/Robot/HasUserCode"
DS_WATCHDOG = DS + "Status/Robot/WatchdogNotFed"
DS_CAN = DS + "Status/Resources/CanBusUtilizations"
DS_ERRORS = DS + "Console/ErrorInfo"
DS_CRASH = DS + "Console/ProgramCrashInfo"
DS_ALERTS = DS + "Alerts/"

HV = "/HOTVision/"
NOT_CAMERAS = {"heartbeat", "events", "status"}
EVENT_BAD = re.compile(r"stuck|pipeline error|frames stopped|disconnect|crash|exception", re.I)

ORDER = {"fail": 0, "warn": 1, "no data": 2, "info": 3, "pass": 4}


@dataclass
class Finding:
    check: str
    status: str  # pass | warn | fail | info | no data
    summary: str
    details: list[str] = field(default_factory=list)


@dataclass
class Analysis:
    log: str
    ds_log: str  # "" = not found
    title: str  # "Q12 (MIGA)" or the log's start time
    enabled: str  # "2:30 (auto 0:15, teleop 2:15)" or "never enabled"
    findings: list[Finding]
    version: int = ANALYSIS_VERSION
    analyzed: str = ""

    @property
    def status(self) -> str:
        worst = min((ORDER.get(f.status, 9) for f in self.findings), default=9)
        return {0: "fail", 1: "warn"}.get(worst, "pass")

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.findings:
            out[f.status] = out.get(f.status, 0) + 1
        return out


# ------------------------------------------------------------------ time helpers
Spans = list[tuple[float, float, str]]


def _in(t: float, spans: Spans) -> bool:
    return any(a <= t <= b for a, b, _ in spans)


def _held(series, spans: Spans):
    """The values in effect during the spans (sample-and-hold): [(t, v)], the value from before a
    span's start counted at the start."""
    out = []
    for a, b, _ in spans:
        prev = None
        for t, v in series:
            if t < a:
                prev = (a, v)
                continue
            if t > b:
                break
            if prev is not None:
                out.append(prev)
                prev = None
            out.append((t, v))
        if prev is not None:
            out.append(prev)
    return out


class Clock:
    """'m:ss' from the first enable (or the log's start)."""

    def __init__(self, spans: Spans, t_start: float):
        self.t0 = spans[0][0] if spans else t_start
        self.spans = spans

    def __call__(self, t: float) -> str:
        d = t - self.t0
        if d < 0:
            return f"{_fmt_dur(-d)} before the first enable"
        s = _fmt_dur(d)
        if self.spans and not _in(t, self.spans):
            s += " (disabled)"
        return s


def _fmt_dur(s: float) -> str:
    return f"{int(s // 60)}:{int(s % 60):02d}"


# ------------------------------------------------------------------ protobuf bits
def _pb_fields(b: bytes):
    i = 0
    while i < len(b):
        k, i = _varint(b, i)
        f, w = k >> 3, k & 7
        if w == 0:
            v, i = _varint(b, i)
        elif w == 2:
            n, i = _varint(b, i)
            v = b[i : i + n]
            i += n
        elif w == 5:
            v, i = b[i : i + 4], i + 4
        elif w == 1:
            v, i = b[i : i + 8], i + 8
        else:
            return
        yield f, v


def decode_error_info(raw: bytes) -> tuple[bool, str, int]:
    """ProtobufErrorInfoTimestamp -> (is_error, 'details (location)', occurrences)."""
    outer = dict(_pb_fields(raw))
    inner = dict(_pb_fields(outer.get(1, b"")))
    details = inner.get(3, b"").decode("utf-8", "replace").strip()
    loc = inner.get(4, b"").decode("utf-8", "replace").strip()
    text = details + (f"  ({loc})" if loc and len(loc) < 120 else "")
    return bool(inner.get(1, 0)), text, int(outer.get(4, 1) or 1)


def decode_crash(raw: bytes) -> str:
    inner = dict(_pb_fields(dict(_pb_fields(raw)).get(1, b"")))
    return (inner.get(3, b"") or inner.get(4, b"")).decode("utf-8", "replace").strip()


# ------------------------------------------------------------------ files
def ds_log_for(log: Path) -> Path | None:
    """The Driver Station log copied next to a robot log (its ds folder, name time within 30 s)."""
    t = dslogs.name_time(log.name)
    folder = log.parent / "ds"
    if t is None or not folder.is_dir():
        return None
    best = None
    for p in folder.glob("FIRST_DS_*.wpilog"):
        pt = dslogs.name_time(p.name)
        if pt is not None and abs((pt - t).total_seconds()) <= dslogs.MATCH_WINDOW_S:
            if best is None or abs((pt - t).total_seconds()) < abs((dslogs.name_time(best.name) - t).total_seconds()):
                best = p
    return best


def title_for(log: Path) -> str:
    """'Q12 (MIGA) · 2026-03-14 10:02' for an FMS match log, else the start time."""
    started = energy.log_time(log).strftime("%Y-%m-%d %H:%M")
    m = energy._NAME_RE.search(log.name) if dslogs.MATCH_LOG_RE.match(log.name) else None
    return f"{m['match']} ({m['event']}) · {started}" if m else started


def _one_line(text: str, n: int = 200) -> str:
    text = " | ".join(x.strip() for x in text.splitlines() if x.strip())
    return text if len(text) <= n else text[: n - 1] + "…"


def _cap(details: list[str], n: int = 20) -> list[str]:
    return details if len(details) <= n else details[:n] + [f"... and {len(details) - n} more"]


def cache_path(log: Path) -> Path:
    return log.with_name(log.name + JSON_SUFFIX)


def report_path(log: Path) -> Path:
    return log.with_name(log.name + TEXT_SUFFIX)


def cached(log: str | Path) -> Analysis | None:
    """The saved analysis when it's newer than the log and from this version, else None."""
    log = Path(log)
    c = cache_path(log)
    try:
        if c.stat().st_mtime < log.stat().st_mtime:
            return None
        d = json.loads(c.read_text(encoding="utf-8"))
        if d.get("version") != ANALYSIS_VERSION:
            return None
        d["findings"] = [Finding(**f) for f in d["findings"]]
        return Analysis(**d)
    except (OSError, ValueError, TypeError, KeyError):
        return None


def save(a: Analysis) -> None:
    log = Path(a.log)
    d = asdict(a)
    cache_path(log).write_text(json.dumps(d, indent=1), encoding="utf-8")
    report_path(log).write_text(report_text(a), encoding="utf-8")


def analyze_and_save(log: str | Path, force: bool = False) -> Analysis:
    if not force:
        a = cached(log)
        if a is not None:
            return a
    a = analyze(log)
    save(a)
    return a


def report_text(a: Analysis) -> str:
    c = a.counts()
    lines = [
        f"HOTWire log analysis: {Path(a.log).name}",
        f"{a.title} · enabled {a.enabled}",
        f"Driver Station log: {Path(a.ds_log).name if a.ds_log else 'not found (only the robot log was checked)'}",
        f"Result: {a.status.upper()}  ({', '.join(f'{n} {s}' for s, n in sorted(c.items(), key=lambda x: ORDER.get(x[0], 9)))})",
        f"Analyzed {a.analyzed}",
        "",
    ]
    for f in sorted(a.findings, key=lambda f: ORDER.get(f.status, 9)):
        lines.append(f"{f.status.upper():8s} {f.check}: {f.summary}")
        lines += [f"         - {d}" for d in f.details]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ analysis
def analyze(log: str | Path, ds_log: str | Path | None = None) -> Analysis:
    log = Path(log)
    ds = Path(ds_log) if ds_log else ds_log_for(log)
    rec, _ = read_wpilog(
        log,
        wanted_topics=list(energy.BATTERY_TOPICS),
        wanted_prefixes=[HV],
        string_prefixes=[HV + "events/"],
        raw_topics=[energy.CONTROL_WORD],
    )
    t_end = max((s[-1][0] for s in rec.values() if s), default=0.0)
    t_start = min((s[0][0] for s in rec.values() if s), default=0.0)
    spans = energy.enabled_spans(rec.get(energy.CONTROL_WORD, []), t_end)
    clock = Clock(spans, t_start)

    findings: list[Finding] = []
    dsrec: dict = {}
    if ds is not None:
        dsrec, _ = read_wpilog(
            ds,
            wanted_topics=[DS_BATTERY, DS_TCP, DS_NOT_UPDATING, DS_LOST, DS_USER_CODE, DS_WATCHDOG],
            wanted_prefixes=[DS_ALERTS],
            string_prefixes=[DS_ALERTS],
            raw_topics=[DS_CONTROL, DS_CAN, DS_ERRORS, DS_CRASH],
        )
        ds_spans = ds_enabled_spans(dsrec.get(DS_CONTROL, []))
        ds_clock = Clock(ds_spans, min((s[0][0] for s in dsrec.values() if s), default=0.0))
        findings += [
            check_battery(dsrec.get(DS_BATTERY, []), ds_spans, ds_clock),
            check_link(dsrec, ds_spans, ds_clock),
            check_robot_code(dsrec, ds_spans, ds_clock),
            check_errors(dsrec.get(DS_ERRORS, []), ds_clock),
            check_can(dsrec.get(DS_CAN, []), ds_spans, ds_clock),
            check_alerts(dsrec, ds_spans, ds_clock),
        ]
    else:
        batt = next((rec[t] for t in energy.BATTERY_TOPICS if rec.get(t)), [])
        findings.append(check_battery(batt, spans, clock))
    findings += check_cameras(rec, spans, clock)
    findings.append(check_jetson(rec, spans, clock))

    total = sum(b - a for a, b, _ in spans)
    by_mode: dict[str, float] = {}
    for a, b, m in spans:
        by_mode[m] = by_mode.get(m, 0.0) + b - a
    enabled = (
        f"{_fmt_dur(total)} ({', '.join(f'{m} {_fmt_dur(s)}' for m, s in by_mode.items())})" if spans else "never enabled"
    )
    return Analysis(
        log=str(log),
        ds_log=str(ds) if ds else "",
        title=title_for(log),
        enabled=enabled,
        findings=findings,
        analyzed=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def ds_enabled_spans(control: list[tuple[float, bytes]]) -> Spans:
    """Enabled spans from the DS log's ControlData (protobuf, field 5 ControlWord)."""
    spans: Spans = []
    start, mode = None, ""
    last_t = 0.0
    for t, raw in control:
        last_t = t
        w = control_word_from_proto(raw)
        if w is None:
            continue
        d = decode_control(w)
        name = {"autonomous": "auto", "teleoperated": "teleop"}.get(d.get("mode", ""), d.get("mode", ""))
        if d.get("enabled") and start is None:
            start, mode = t, name
        elif d.get("enabled") and name != mode:
            spans.append((start, t, mode))
            start, mode = t, name
        elif not d.get("enabled") and start is not None:
            spans.append((start, t, mode))
            start = None
    if start is not None:
        spans.append((start, last_t, mode))
    return spans


# ------------------------------------------------------------------ Driver Station checks
def check_battery(series, spans: Spans, clock: Clock) -> Finding:
    name = "Battery"
    if not series:
        return Finding(name, "no data", "no battery voltage in the logs")
    held = _held(series, spans) if spans else series
    t_min, v_min = min(held, key=lambda p: p[1])
    details = [f"lowest {v_min:.2f} V at {clock(t_min)}"]
    status = "pass"
    if spans:
        v0 = _held(series, [(spans[0][0], spans[0][0], "")])
        if v0:
            details.insert(0, f"{v0[0][1]:.2f} V at the first enable")
            if v0[0][1] < BATTERY_START_WARN_V:
                status = "warn"
                details.append(f"started below {BATTERY_START_WARN_V} V: was the battery charged?")
    if v_min < BATTERY_FAIL_V:
        status = "fail"
    elif v_min < BATTERY_WARN_V and status == "pass":
        status = "warn"
    when = "while enabled" if spans else "in the log"
    return Finding(name, status, f"lowest {v_min:.1f} V {when}", details)


def _rises(series, spans: Spans | None = None):
    """Times a boolean series turned on (inside the spans, if given)."""
    out, prev = [], 0.0
    for t, v in series:
        if v and not prev and (spans is None or _in(t, spans)):
            out.append(t)
        prev = v
    return out


def _falls(series, spans: Spans | None = None):
    out, prev = [], None
    for t, v in series:
        if not v and prev and (spans is None or _in(t, spans)):
            out.append(t)
        prev = v
    return out


def check_link(rec, spans: Spans, clock: Clock) -> Finding:
    name = "Driver Station link"
    if not spans:
        return Finding(name, "info", "robot never enabled")
    details, status = [], "pass"
    for t in _falls(rec.get(DS_TCP, []), spans):
        details.append(f"lost the connection at {clock(t)}")
        status = "fail"
    for t in _rises(rec.get(DS_NOT_UPDATING, []), spans):
        details.append(f"robot stopped getting control data at {clock(t)}")
        status = "fail"
    lost = sum(max(0.0, v) for t, v in rec.get(DS_LOST, []) if _in(t, spans))
    if lost > LOST_PACKETS_WARN and status == "pass":
        status = "warn"
    details.append(f"{lost:.0f} packets lost while enabled")
    summary = "connection dropped" if status == "fail" else f"{lost:.0f} packets lost"
    return Finding(name, status, summary, details)


def check_robot_code(rec, spans: Spans, clock: Clock) -> Finding:
    name = "Robot code"
    details, status = [], "pass"
    for t, raw in rec.get(DS_CRASH, []):
        details.append(f"crashed at {clock(t)}: {_one_line(decode_crash(raw))}")
        status = "fail"
    for t in _falls(rec.get(DS_USER_CODE, []), spans):
        details.append(f"robot code stopped at {clock(t)}")
        status = "fail"
    overruns = _rises(rec.get(DS_WATCHDOG, []), spans)
    if overruns:
        details.append(f"loop overran {len(overruns)} time(s) while enabled (first at {clock(overruns[0])})")
        if status == "pass":
            status = "warn"
    summary = {"fail": "crashed or stopped", "warn": f"{len(overruns)} loop overrun(s)"}.get(status, "ran the whole time")
    return Finding(name, status, summary, details)


def check_errors(series, clock: Clock) -> Finding:
    name = "Errors and warnings"
    if not series:
        return Finding(name, "pass", "none reported")
    seen: dict[tuple[bool, str], list] = {}
    for t, raw in series:
        try:
            is_err, text, n = decode_error_info(raw)
        except (IndexError, ValueError):
            continue
        e = seen.setdefault((is_err, text), [t, 0])
        e[1] += n
    errors = [(k, v) for k, v in seen.items() if k[0]]
    warns = [(k, v) for k, v in seen.items() if not k[0]]
    details = [f"ERROR x{v[1]} first at {clock(v[0])}: {_one_line(k[1])}" for k, v in errors]
    details += [f"warning x{v[1]} first at {clock(v[0])}: {_one_line(k[1])}" for k, v in warns]
    status = "warn" if errors else "info"
    return Finding(name, status, f"{len(errors)} error(s), {len(warns)} warning(s)", _cap(details))


def check_can(series, spans: Spans, clock: Clock) -> Finding:
    name = "CAN bus use"
    if not series:
        return Finding(name, "no data", "not in the Driver Station log")
    use = _held(series, spans) if spans else series
    peaks: dict[int, tuple[float, float]] = {}
    for t, raw in use:
        try:
            vals = struct.unpack(f"<{len(raw) // 4}f", raw[: len(raw) // 4 * 4])
        except struct.error:
            continue
        for i, v in enumerate(vals):
            if v > peaks.get(i, (0.0, -1.0))[1]:
                peaks[i] = (t, v)
    peaks = {i: p for i, p in peaks.items() if p[1] > 0}
    if not peaks:
        return Finding(name, "no data", "no CAN use reported")
    worst = max(p[1] for p in peaks.values())
    status = "fail" if worst > CAN_FAIL_PCT else "warn" if worst > CAN_WARN_PCT else "pass"
    details = [f"bus {i}: peak {v:.0f} % at {clock(t)}" for i, (t, v) in sorted(peaks.items())]
    return Finding(name, status, f"peak {worst:.0f} %", details)


def _alert_parts(topic: str):
    """'/DS:/Dscomm/Alerts/<group>/<level>/<name>/active' -> (group, level, name, field)."""
    parts = topic[len(DS_ALERTS) :].split("/")
    if len(parts) < 4 or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1]), "/".join(parts[2:-1]), parts[-1]


def check_alerts(rec, spans: Spans, clock: Clock) -> Finding:
    name = "Alerts"
    on: list[tuple[str, str, float, str]] = []  # (status, label, time, text)
    for topic, series in rec.items():
        p = _alert_parts(topic) if topic.startswith(DS_ALERTS) else None
        if p is None or p[3] != "active":
            continue
        group, level, alert, _ = p
        held = _held(series, spans) if spans else series
        when = next((t for t, v in held if isinstance(v, float) and v != 0), None)
        if when is None:
            continue
        text = next((v for _, v in rec.get(topic[: -len("active")] + "text", []) if v), "")
        m = ctre_alerts._NAME_RE.match(alert) if group == "CTRE" else None
        if m:
            status = ctre_alerts.grade(m["kind"])
            label = f"{m['dev']} {m['id']} ({m['bus']}): {ctre_alerts.describe(m['kind'])}"
        else:
            status = "warn" if level == 0 else "info"
            label = f"{group}: {alert}"
        on.append((status, label, when, str(text)))
    if not on:
        return Finding(name, "pass", "none on" + (" while enabled" if spans else ""))
    on.sort(key=lambda x: (ORDER[x[0]], x[2]))
    status = on[0][0]
    same: dict[str, list] = {}  # alerts that differ only in numbers (Telemetry warning0_1, 0_2, ...)
    for s, label, t, text in on:
        same.setdefault(_NUM.sub("#", f"{s} {label} {text}"), [s, label, t, text, 0])[4] += 1
    details = [
        f"{s.upper()} {label} (from {clock(t)}{f', x{n}' if n > 1 else ''}){': ' + _one_line(text, 150) if text else ''}"
        for s, label, t, text, n in same.values()
    ]
    n_bad = sum(1 for x in on if x[0] in ("fail", "warn"))
    return Finding(name, status, f"{len(on)} on ({n_bad} to look at)", _cap(details))


# ------------------------------------------------------------------ robot log checks (HOTVision)
def cameras_in(rec) -> list[str]:
    out = set()
    for t in rec:
        if t.startswith(HV) and t.endswith("/connected"):
            parts = t[len(HV) :].split("/")
            if len(parts) == 2 and parts[0] not in NOT_CAMERAS:
                out.add(parts[0])
    return sorted(out)


def _increases(series):
    out, prev = [], None
    for t, v in series:
        if prev is not None and v > prev:
            out.append((t, v - prev))
        prev = v
    return out


def check_cameras(rec, spans: Spans, clock: Clock) -> list[Finding]:
    cams = cameras_in(rec)
    if not cams:
        return [Finding("Cameras", "no data", "no HOTVision cameras in the robot log")]
    out = []
    for cam in cams:
        p = HV + cam + "/"
        conn = rec.get(p + "connected", [])
        name = f"Camera {cam}"
        if not any(v for _, v in conn):
            out.append(Finding(name, "warn", "never connected in this log (a spare, or unplugged?)"))
            continue
        details, status = [], "pass"
        for t in _falls(conn):
            back = next((u for u, v in conn if u > t and v), None)
            dur = f" for {back - t:.1f} s" if back else " (didn't come back)"
            details.append(f"disconnected at {clock(t)}{dur}")
            if _in(t, spans) or not spans:
                status = "fail"
            else:
                status = "warn" if status == "pass" else status
        fps = rec.get(p + "capture_fps") or rec.get(p + "status/fps") or []
        considered = _held(fps, spans) if spans else fps
        considered = [(t, v) for t, v in considered if not any(a <= t < a + FPS_GRACE_S for a, _, _ in spans)]
        live = [(t, v) for t, v in considered if v > 0]
        if live:
            t_low, v_low = min(live, key=lambda x: x[1])
            if v_low < CAM_MIN_FPS:
                details.append(f"capture fps fell to {v_low:.0f} at {clock(t_low)}")
                status = "warn" if status == "pass" else status
        age = _held(rec.get(p + "status/frame_age_s", []), spans) if spans else rec.get(p + "status/frame_age_s", [])
        stalls = [(t, v) for t, v in age if v > CAM_STALL_S]
        if stalls:
            t_s, v_s = max(stalls, key=lambda x: x[1])
            details.append(f"frames stopped for {v_s:.1f} s at {clock(t_s)}")
            status = "fail"
        for t, n in _increases(rec.get(p + "status/restarts", [])):
            bad = _in(t, spans) or not spans
            details.append(f"camera restarted at {clock(t)}")
            status = "fail" if bad else ("warn" if status == "pass" else status)
        if live:
            details.append(f"capture fps {min(v for _, v in live):.0f}-{max(v for _, v in live):.0f}")
        summary = {"fail": "problems while enabled", "warn": "look at the details"}.get(status, "ok the whole time")
        out.append(Finding(name, status, summary, _merge(details)))
    return out


def _resets(series):
    """Times a counter went down (e.g. an uptime: the Jetson or HOTVision restarted)."""
    out, prev = [], None
    for t, v in series:
        if prev is not None and v < prev - 1.0:
            out.append(t)
        prev = v
    return out


def check_jetson(rec, spans: Spans, clock: Clock) -> Finding:
    name = "Jetson / HOTVision"
    seq = rec.get(HV + "heartbeat/seq", [])
    if not seq:
        return Finding(name, "no data", "no HOTVision heartbeat in the robot log (older HOTVision?)")
    details, status = [], "pass"

    def bad(t, what, during="fail", outside="warn"):
        nonlocal status
        inside = _in(t, spans) or not spans
        details.append(f"{what} at {clock(t)}")
        new = during if inside else outside
        if ORDER[new] < ORDER[status]:
            status = new

    if spans and seq[0][0] > spans[0][0]:
        bad(spans[0][0], f"not running yet when the robot enabled (first heartbeat {seq[0][0] - spans[0][0]:.0f} s later)")
    for (t1, _), (t2, _) in zip(seq, seq[1:]):
        if t2 - t1 > HEARTBEAT_GAP_S:
            bad(t1, f"heartbeat stopped for {t2 - t1:.1f} s")
    reboots = _resets(rec.get(HV + "heartbeat/jetson_uptime_s", []))
    for t in reboots:
        bad(t, "Jetson rebooted")
    for t in _resets(rec.get(HV + "heartbeat/app_uptime_s", [])):
        if not any(abs(t - r) < 5 for r in reboots):
            bad(t, "HOTVision restarted")
    for t, n in _increases(rec.get(HV + "status/app_starts", [])):
        if not any(abs(t - r) < 5 for r in reboots):
            bad(t, "HOTVision started again (watchdog or crash)")
    for t, n in _increases(rec.get(HV + "events/usb_disconnects", [])):
        bad(t, f"{n:.0f} camera USB disconnect(s)")
    for t in _rises(rec.get(HV + "heartbeat/throttled", [])):
        bad(t, "throttled (power or temperature)", "warn", "warn")
    temps = rec.get(HV + "heartbeat/cpu_temp_c", []) + rec.get(HV + "heartbeat/gpu_temp_c", [])
    if temps:
        t_hot, hot = max(temps, key=lambda x: x[1])
        if hot > JETSON_TEMP_WARN_C:
            bad(t_hot, f"hot: {hot:.0f} °C", "warn", "warn")
    vmin = [v for _, v in rec.get(HV + "heartbeat/vin_min_v", []) if v > 0]
    if vmin:
        details.append(f"lowest input voltage {min(vmin):.2f} V")
    # HOTVision's own event messages: one line per kind (same text apart from the numbers)
    events: dict[str, list] = {}  # kind -> [first text, first t, last t, count]
    for t, text in rec.get(HV + "events/last_event", []):
        if not isinstance(text, str) or not text:
            continue
        if EVENT_BAD.search(text) and "usb" not in text.lower():
            new = "fail" if (_in(t, spans) or not spans) else "warn"
            if ORDER[new] < ORDER[status]:
                status = new
        e = events.setdefault(_NUM.sub("#", text), [text, t, t, 0])
        e[2], e[3] = t, e[3] + 1
    details = _merge(details)
    for text, t1, t2, n in events.values():
        when = f"at {clock(t1)}" if n == 1 else f"x{n}, {clock(t1)} to {clock(t2)}"
        details.append(f"event {when}: {_one_line(text, 150)}")
    summary = {"fail": "problems while enabled", "warn": "look at the details"}.get(status, "ran the whole time")
    return Finding(name, status, summary, _cap(details, 40))


_AT = re.compile(r"^(?P<what>.*) at (?P<when>\d+:\d\d.*)$")
_NUM = re.compile(r"\d+(\.\d+)?")


def _merge(details: list[str], keep: int = 3) -> list[str]:
    """Repeated problems: the first `keep` of a kind as they are, then
    '... 37 more like this, last at 2:10' (same text apart from the numbers and the time)."""
    groups: dict[str, list[str]] = {}
    for d in details:
        m = _AT.match(d)
        groups.setdefault(_NUM.sub("#", m["what"]) if m else d, []).append(d)
    out = []
    for items in groups.values():
        out += items[:keep]
        if len(items) > keep:
            last = _AT.match(items[-1])
            out.append(f"... {len(items) - keep} more like this, last at {last['when'] if last else '?'}")
    return _cap(out, 30)


# ------------------------------------------------------------------ finding logs
def latest_log(save_folder: str | Path) -> Path | None:
    logs = energy.find_logs(save_folder, limit=1)
    return logs[0] if logs else None


def logs_in(folder: str | Path, limit: int = 500) -> list[Path]:
    """Robot logs in a folder and below (newest first); a robot .wpilog picked directly is itself."""
    p = Path(folder)
    if p.is_file():
        return [p]
    return energy.find_logs(p, limit)
