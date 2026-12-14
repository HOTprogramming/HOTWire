"""Pre-match readiness (UI-free): one green / red tile per thing that must be right before a match.

HOTWire runs on the Driver Station laptop. The Pre-match tab reads everything live (NT only, no
SSH) and streams every camera, **also while the FMS is attached** (the one exception to the field
gate, see AGENTS.md); it goes idle for good once a match starts (enabled with the FMS attached).
The tech closes HOTWire with the READY box when everything is green.

Tiles (status: pass / warn / fail / waiting / info; READY = no fail and no waiting):
    Robot code     robot code's NT server connected and the SystemCore says user code is running
    Driver Station DS attached
    Field          FMS, match, alliance and station (info only)
    OpMode         teleop must be settings.prematch_teleop, else fail (in Test too). In Teleop: what
                   robot code reports (/DriverStation/OpMode). In Auto (on the field): the DS's saved
                   choice (DriverStationStorage.json TeleOpModeHash, named by /Netcomm/OpModeOptions),
                   else the one seen while the DS was in Teleop, else fail. Teleop OK in Auto warns
    Battery        /sys/battery (or the robot's battery topic) >= settings.prematch_battery_v
    Motors         CTRE alerts on the SystemCore server: an active fault or a missing device fails
                   (CANcoder Fault_BadMagnet too); sticky faults and resets only warn
    CAN bus        /HOT/CAN/<bus>/...: State not ErrorActive or use > 90 % fails; > 70 % warns
    SystemCore     brownout fails; eMMC not good, less than 1 GB free warn
    Joysticks      controllers Windows sees on this laptop >= settings.prematch_joysticks
    Jetson         HOTVision heartbeat updating; throttled or hot warns
    Camera <cam>   NT connected and the overlay stream delivering frames; low capture fps or a
                   frozen picture warns. Up to CAM_SLOTS cameras, each with a fixed spot: a listed
                   camera HOTVision doesn't have yet waits (HOTVision not reachable) or fails (missing)
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hotwire.pitcheck import canbus, ctre_alerts
from hotwire.robotstate import RobotState

HV = "/HOTVision/"
HEARTBEAT_MAX_AGE_S = 3.0  # HOTVision publishes every 0.25 s
JETSON_HOT_C = 90.0
CAM_SLOTS = 4  # camera spots on the tab (and streams at most)
CAM_MIN_FPS = 30.0
STREAM_MIN_FPS = 5.0
STREAM_GRACE_S = 5.0  # a stream that just opened may not have frames yet
CAN_WARN_PCT, CAN_FAIL_PCT = 70.0, 90.0
DISK_WARN_BYTES = 1e9
# subscriptions the tab keeps (read-only), also on the field
ROBOT_TOPICS = [HV, canbus.ROOT + "/", "/FMSInfo/", "/DriverStation/OpMode"]
OPMODE_OPTIONS = "/Netcomm/OpModeOptions"  # robot code's opmodes (hash + name), SystemCore server
SYSTEM_TOPICS = [ctre_alerts.ROOT + "/", "/sys/", "/Netcomm/Status/HasUserCode", OPMODE_OPTIONS]
DS_STORAGE = "DriverStationStorage.json"  # next to the DS's Logs folder; the DS saves its choices there


def opmode_names(raw) -> dict[int, str]:
    """/Netcomm/OpModeOptions (ProtobufAvailableOpModes): repeated field 1 {1: fixed64 hash, 2: name}
    -> {hash: name}. Empty if missing or unreadable."""
    from hotwire.systemserver import _varint

    out: dict[int, str] = {}
    if not isinstance(raw, (bytes, bytearray)):
        return out

    def fields(b: bytes):
        i = 0
        while i < len(b):
            key, i = _varint(b, i)
            f, wt = key >> 3, key & 7
            if wt == 0:
                v, i = _varint(b, i)
            elif wt == 1:
                v, i = int.from_bytes(b[i:i + 8], "little"), i + 8
            elif wt == 2:
                ln, i = _varint(b, i)
                v, i = b[i:i + ln], i + ln
            elif wt == 5:
                v, i = b[i:i + 4], i + 4
            else:
                raise ValueError("bad wire type")
            yield f, v

    try:
        for f, msg in fields(bytes(raw)):
            if f != 1 or not isinstance(msg, bytes):
                continue
            h, name = None, ""
            for f2, v in fields(msg):
                if f2 == 1 and isinstance(v, int):
                    h = v
                elif f2 == 2 and isinstance(v, bytes):
                    name = v.decode("utf-8", "replace")
            if h is not None:
                out[h] = name
    except (IndexError, ValueError):
        return {}
    return out


def ds_teleop_hash(storage: dict) -> int | None:
    """The DS's saved teleop choice (DriverStationStorage.json "TeleOpModeHash")."""
    h = storage.get("TeleOpModeHash") if isinstance(storage, dict) else None
    return h if isinstance(h, int) and not isinstance(h, bool) else None


def ds_teleop_name(storage: dict, names: dict[int, str]) -> str | None:
    """Its name from robot code's opmodes; "" = none selected / not one of robot code's; None = can't tell."""
    h = ds_teleop_hash(storage)
    if h is None or not names:
        return None
    return names.get(h, "")

BLOCKING = {"fail", "waiting"}


@dataclass
class Item:
    key: str
    name: str
    status: str  # pass | warn | fail | waiting | info
    value: str  # short, shown big on the tile
    detail: str = ""  # what to do / more lines (tooltip and under the value)


@dataclass
class CamLive:
    """One camera: NT values and its stream (the tab fills this in)."""

    nt_connected: bool | None = None  # None = no topic
    capture_fps: float | None = None
    streaming_s: float = 0.0  # how long its stream has been open
    stream_fps: float = 0.0
    stalled: bool = False
    frozen: bool = False
    error: str = ""


@dataclass
class Inputs:
    state: RobotState
    robot_get: object  # callable(topic) -> value
    robot_topics: list[str]
    sys_connected: bool
    sys_get: object
    sys_topics: list[str]
    battery: float | None
    joysticks: list | None  # joysticks.connected()
    heartbeat_age: float | None  # seconds since /HOTVision/heartbeat/seq last changed; None = never seen
    cameras: dict[str, CamLive] = field(default_factory=dict)
    hotvision_up: bool = True  # HOTVision answers (NT topics, heartbeat or its camera list)
    want_joysticks: int = 2
    min_battery_v: float = 12.5
    want_teleop: str = "Teleop"  # the teleop opmode's name
    ds_teleop: str | None = None  # teleop opmode in the DS's saved settings ("" = none / not robot code's); None = unknown
    seen_teleop: str | None = None  # /DriverStation/OpMode last seen while the DS was in Teleop


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def ready(items: list[Item]) -> bool:
    return bool(items) and not any(i.status in BLOCKING for i in items)


def not_ready(items: list[Item]) -> list[Item]:
    return [i for i in items if i.status in BLOCKING]


def api_cameras(d) -> dict[str, dict]:
    """HOTVision's GET /api/cameras ({cam: {pipelines, connected, fps, ...}}) ->
    {cam: {"pipelines": [...], "connected": bool | None, "fps": float | None}}. Used when robot
    code's NT has no HOTVision topics (robot code not running): HOTVision is asked directly."""
    out = {}
    if not isinstance(d, dict):
        return out
    for name, c in d.items():
        if not isinstance(c, dict):
            continue
        conn = c.get("connected")
        out[str(name)] = {
            "pipelines": [str(p) for p in c.get("pipelines") or [] if str(p) != "raw"],
            "connected": conn if isinstance(conn, bool) else None,
            "fps": _num(c.get("fps")),
        }
    return out


def cameras_wanted(robot_topics: list[str], setting: str, api: dict | None = None) -> list[str]:
    """The cameras to check, in spot order (at most CAM_SLOTS): the setting's list, else every
    camera HOTVision has (a 'connected' topic on NT, or in HOTVision's own list when NT has none)."""
    listed = list(dict.fromkeys(c.strip() for c in setting.replace(";", ",").split(",") if c.strip()))
    if listed:
        return listed[:CAM_SLOTS]
    out = set(api or {})
    for t in robot_topics:
        if t.startswith(HV) and t.endswith("/connected"):
            parts = t[len(HV):].split("/")
            if len(parts) == 2 and parts[0] not in ("heartbeat", "events", "status"):
                out.add(parts[0])
    return sorted(out)[:CAM_SLOTS]


def grade(inp: Inputs) -> list[Item]:
    return [
        robot_code(inp),
        driver_station(inp),
        field_info(inp),
        opmode(inp),
        battery(inp),
        motors(inp),
        can(inp),
        systemcore(inp),
        joysticks(inp),
        jetson(inp),
        *[camera(name, c, inp.hotvision_up) for name, c in inp.cameras.items()],
    ]


def robot_code(inp: Inputs) -> Item:
    st = inp.state
    code = inp.sys_get("/Netcomm/Status/HasUserCode") if inp.sys_connected else None
    if not st.nt_connected and not inp.sys_connected:
        return Item("code", "Robot code", "fail", "robot not connected", "Is the robot on and the radio linked?")
    if code is False:
        return Item("code", "Robot code", "fail", "NOT running", "Restart robot code from the Driver Station")
    if not st.nt_connected:
        return Item("code", "Robot code", "fail", "no NT server", "Robot code isn't serving NetworkTables yet")
    return Item("code", "Robot code", "pass", "running")


def driver_station(inp: Inputs) -> Item:
    st = inp.state
    if not st.known:
        return Item("ds", "Driver Station", "waiting", "no robot state yet")
    if not st.ds_attached:
        return Item("ds", "Driver Station", "fail", "not attached", "Start the Driver Station / check its connection")
    if st.estop:
        return Item("ds", "Driver Station", "fail", "E-STOPPED", "The robot is e-stopped: it needs a reboot")
    return Item("ds", "Driver Station", "pass", "attached")


def field_info(inp: Inputs) -> Item:
    st, g = inp.state, inp.robot_get
    if not st.fms_attached:
        return Item("field", "Field", "info", "no FMS", "Alliance and station come from the field")
    red = g("/FMSInfo/IsRedAlliance")
    station = _num(g("/FMSInfo/StationNumber"))
    side = "" if red is None else ("Red" if red else "Blue")
    where = f"{side} {int(station)}".strip() if station else side
    match = " ".join(b for b in (st.event, st.match) if b)
    return Item("field", "Field", "info", where or "FMS attached", match)


def opmode(inp: Inputs) -> Item:
    """The opmode selected on the DS, as robot code reports it (/DriverStation/OpMode: the selected
    opmode of the DS's current mode). Teleop must be settings.prematch_teleop (at practice the robot
    code plays the startup song only in that one); an auto opmode only warns (the FMS puts the DS in
    Auto before a match, and then only the auto is visible)."""
    st = inp.state
    name = inp.robot_get("/DriverStation/OpMode")
    name = name.strip() if isinstance(name, str) else ""
    want = inp.want_teleop.strip()
    if not st.known or not st.nt_connected:
        return Item("opmode", "OpMode", "waiting", "-", "Robot code not connected")
    if st.mode == "autonomous":
        # Robot code only sees the auto now. The teleop choice: the DS's saved settings on this
        # laptop, else the one seen while the DS was last in Teleop, else not checked (red).
        if inp.ds_teleop is not None:
            teleop, where = inp.ds_teleop, "the Driver Station's saved settings"
        else:
            teleop, where = inp.seen_teleop, "seen while the Driver Station was in Teleop"
        auto_txt = f"Auto: {name or 'none'}"
        if teleop is None:
            return Item("opmode", "OpMode", "fail", "Teleop not checked",
                        f"Select TeleOperated on the Driver Station, pick {want or 'the teleop opmode'}, "
                        f"then switch back to Auto. ({auto_txt})")
        if not teleop or (want and teleop != want):
            return Item("opmode", "OpMode", "fail", f"Teleop: {teleop or 'none'}",
                        f"Select {want or 'a teleop opmode'} under TeleOperated on the Driver Station "
                        f"(from {where}). {auto_txt}")
        return Item("opmode", "OpMode", "warn", f"{teleop} · {auto_txt}",
                    f"Teleop OK (from {where}). An auto is selected: check it's the one the drive team "
                    "wants (on the field the FMS switches to Auto by itself).")
    if st.mode == "teleoperated":
        if not want or name == want:
            return Item("opmode", "OpMode", "pass" if name else "fail", name or "none selected",
                        "Teleop opmode selected" if name else "Select the teleop opmode on the Driver Station")
        return Item("opmode", "OpMode", "fail", name or "none selected",
                    f"Select {want} on the Driver Station (teleop opmode)")
    mode = {"utility": "Test / Utility", "unknown": "no mode"}.get(st.mode, st.mode or "no mode")
    return Item("opmode", "OpMode", "fail", f"{mode}: {name or 'none'}",
                f"Select {want or 'the teleop opmode'} on the Driver Station, not a test opmode")


def battery(inp: Inputs) -> Item:
    v = inp.battery
    if v is None:
        return Item("battery", "Battery", "waiting", "n/a", "No battery voltage yet")
    if v < inp.min_battery_v:
        return Item("battery", "Battery", "fail", f"{v:.2f} V", f"Below {inp.min_battery_v:.1f} V: swap the battery")
    return Item("battery", "Battery", "pass", f"{v:.2f} V")


def motors(inp: Inputs) -> Item:
    if not inp.sys_connected:
        return Item("motors", "Motors / encoders", "waiting", "n/a", "SystemCore status (port 6810) not connected")
    n, problems, warns = ctre_alerts.live_status(inp.sys_topics, inp.sys_get)
    if not n:
        return Item("motors", "Motors / encoders", "waiting", "no devices", "No CTRE alerts yet: is robot code running?")
    if problems:
        return Item("motors", "Motors / encoders", "fail", f"{len(problems)} fault(s)", "\n".join(problems))
    if warns:
        return Item("motors", "Motors / encoders", "warn", f"{n} OK",
                    f"{warns} sticky fault / reset alert(s): clear them in Tuner X")
    return Item("motors", "Motors / encoders", "pass", f"{n} OK")


def can(inp: Inputs) -> Item:
    g = inp.robot_get
    if inp.sys_connected and inp.sys_get("/sys/faults/canbus_down"):
        return Item("can", "CAN bus", "fail", "bus down", "The SystemCore reports a CAN bus down")
    buses = canbus.buses_in_topics(inp.robot_topics)
    if not buses:
        return Item("can", "CAN bus", "warn", "n/a", "Robot code doesn't publish /HOT/CAN")
    status, lines, worst = "pass", [], 0.0
    for b in buses:
        p = f"{canbus.ROOT}/{b}/"
        use = _num(g(p + "UtilizationPct"))
        state = g(p + "State")
        ok = g(p + "Status")
        if use is not None:
            worst = max(worst, use)
            lines.append(f"{b}: {use:.0f} %")
        if isinstance(state, str) and state and state != canbus.GOOD_STATE:
            status = "fail"
            lines.append(f"{b}: {state}")
        elif use is not None and use > CAN_FAIL_PCT:
            status = "fail"
        elif use is not None and use > CAN_WARN_PCT and status == "pass":
            status = "warn"
        if isinstance(ok, str) and ok and ok != "OK" and status == "pass":
            status = "warn"
            lines.append(f"{b}: {ok}")
    return Item("can", "CAN bus", status, f"peak {worst:.0f} %", " · ".join(lines))  # one line: the tile shows every bus


def systemcore(inp: Inputs) -> Item:
    if not inp.sys_connected:
        return Item("sys", "SystemCore", "waiting", "n/a", "SystemCore status (port 6810) not connected")
    g = inp.sys_get
    if _num(g("/sys/brownout")):
        return Item("sys", "SystemCore", "fail", "BROWNOUT", "Check the battery and its connections")
    bits, status = [], "pass"
    emmc = g("/sys/emmc/status")
    if isinstance(emmc, str) and emmc and emmc != "good":
        status = "warn"
        bits.append(f"eMMC {emmc}")
    free = _num(g("/sys/storageavail"))
    if free is not None and free < DISK_WARN_BYTES:
        status = "warn"
        bits.append("disk almost full: pull the logs")
    value = f"{free / 1e9:.1f} GB free" if free is not None else "OK"
    return Item("sys", "SystemCore", status, value, "\n".join(bits))


def joysticks(inp: Inputs) -> Item:
    js = inp.joysticks
    if js is None:
        return Item("joy", "Joysticks", "warn", "n/a", "Can't read controllers on this computer")
    names = "\n".join(j.name for j in js)
    if len(js) < inp.want_joysticks:
        return Item("joy", "Joysticks", "fail", f"{len(js)} of {inp.want_joysticks}",
                    "Plug in the controllers" + (f"\nConnected:\n{names}" if names else ""))
    return Item("joy", "Joysticks", "pass", f"{len(js)} connected", names)


def jetson(inp: Inputs) -> Item:
    g = inp.robot_get
    age = inp.heartbeat_age
    if age is None:
        if not inp.state.nt_connected:
            return Item("jetson", "Jetson", "waiting", "n/a", "Robot NetworkTables not connected")
        return Item("jetson", "Jetson", "fail", "no heartbeat", "HOTVision isn't publishing: is the Jetson on?")
    if age > HEARTBEAT_MAX_AGE_S:
        return Item("jetson", "Jetson", "fail", f"stopped {age:.0f} s ago", "HOTVision stopped: Jetson rebooting or crashed?")
    lines, status = [], "pass"
    up = _num(g(HV + "heartbeat/jetson_uptime_s"))
    app = _num(g(HV + "heartbeat/app_uptime_s"))
    if up is not None:
        lines.append(f"Jetson up {_dur(up)}")
    if app is not None:
        lines.append(f"HOTVision up {_dur(app)}")
    if g(HV + "heartbeat/throttled"):
        status = "warn"
        lines.append("THROTTLED (power or temperature)")
    temps = [t for t in (_num(g(HV + "heartbeat/cpu_temp_c")), _num(g(HV + "heartbeat/gpu_temp_c"))) if t is not None]
    if temps:
        lines.append(f"{max(temps):.0f} °C")
        if max(temps) > JETSON_HOT_C:
            status = "warn"
    vin = _num(g(HV + "heartbeat/vin_min_v"))
    if vin:
        lines.append(f"input min {vin:.2f} V")
    return Item("jetson", "Jetson", status, "running", "\n".join(lines))


def _dur(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def camera(name: str, c: CamLive, hotvision_up: bool = True) -> Item:
    key = "cam:" + name
    title = f"Camera {name}"
    if c.nt_connected is None:
        if not hotvision_up:
            return Item(key, title, "waiting", "not seen yet", "Waiting for HOTVision (Jetson) to list its cameras")
        return Item(key, title, "fail", "missing",
                    "HOTVision doesn't have this camera: check its USB cable, "
                    "or the name in Settings → Pre-match cameras")
    if not c.nt_connected:
        return Item(key, title, "fail", "disconnected", "Check the camera's USB cable")
    if not c.streaming_s:
        return Item(key, title, "fail", "no stream", c.error)
    if c.streaming_s < STREAM_GRACE_S and c.stream_fps < STREAM_MIN_FPS:
        return Item(key, title, "waiting", "starting stream", c.error)
    if c.stalled or c.stream_fps < STREAM_MIN_FPS:
        return Item(key, title, "fail", "no picture", c.error or "The stream isn't delivering frames")
    fps = f"{c.capture_fps:.0f} fps" if c.capture_fps is not None else f"{c.stream_fps:.0f} fps"
    if c.capture_fps is not None and c.capture_fps < CAM_MIN_FPS:
        return Item(key, title, "warn", fps, f"Capture below {CAM_MIN_FPS:.0f} fps")
    if c.frozen:
        return Item(key, title, "warn", fps, "The picture hasn't changed for a few seconds: frozen, or a still scene?")
    return Item(key, title, "pass", fps)
