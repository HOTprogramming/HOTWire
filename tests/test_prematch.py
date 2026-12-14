"""Pre-match readiness (hotwire/prematch.py) and the Pre-match tab against the fake robot with the FMS attached."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from hotwire import prematch as pm
from hotwire.joysticks import Joystick
from hotwire.robotstate import RobotState

ROOT = Path(__file__).parents[1]
CTRE = '/Netcomm/Alerts/CTRE/2/Talon FX 10 ("RF") '


def good_inputs(**over) -> pm.Inputs:
    robot = {
        "/DriverStation/OpMode": "Drive and Intake",
        "/FMSInfo/IsRedAlliance": False,
        "/FMSInfo/StationNumber": 3,
        "/HOT/CAN/RF/UtilizationPct": 40.0,
        "/HOT/CAN/RF/State": "ErrorActive",
        "/HOT/CAN/RF/Status": "OK",
        pm.HV + "heartbeat/jetson_uptime_s": 125.0,
        pm.HV + "heartbeat/cpu_temp_c": 55.0,
    }
    system = {
        "/Netcomm/Status/HasUserCode": True,
        CTRE + "IsConnected/active": 0,
        CTRE + "Fault_Hardware/active": 0,
        "/sys/storageavail": 5e9,
        "/sys/emmc/status": "good",
    }
    robot.update(over.pop("robot", {}))
    system.update(over.pop("system", {}))
    st = RobotState(nt_connected=True, known=True, ds_attached=True, fms_attached=True, mode="autonomous",
                    event="MIGA", match="Q12")
    for k, v in over.pop("state", {}).items():
        setattr(st, k, v)
    cam = pm.CamLive(nt_connected=True, capture_fps=60.0, streaming_s=10.0, stream_fps=28.0)
    args = dict(
        state=st,
        robot_get=robot.get,
        robot_topics=list(robot),
        sys_connected=True,
        sys_get=system.get,
        sys_topics=list(system),
        battery=12.8,
        joysticks=[Joystick(0, "Xbox"), Joystick(1, "Xbox")],
        heartbeat_age=0.3,
        cameras={"FRONT": cam},
        ds_teleop="Teleop",  # the DS's saved teleop choice
    )
    args.update(over)
    return pm.Inputs(**args)


def by_key(items):
    return {i.key: i for i in items}


def test_everything_good_is_ready():
    items = pm.grade(good_inputs())
    assert pm.ready(items), [(i.key, i.status, i.value) for i in items if i.status != "pass"]
    k = by_key(items)
    assert k["field"].value == "Blue 3" and k["field"].detail == "MIGA Q12" and k["field"].status == "info"
    assert k["opmode"].value == "Teleop · Auto: Drive and Intake" and k["opmode"].status == "warn"
    assert k["jetson"].status == "pass" and "Jetson up 2:05" in k["jetson"].detail
    assert k["cam:FRONT"].value == "60 fps"


def test_each_problem_blocks_ready():
    cases = {
        "battery": dict(battery=12.1),
        "joy": dict(joysticks=[Joystick(0, "Xbox")]),
        "motors": dict(system={CTRE + "IsConnected/active": 1.0}),
        "code": dict(system={"/Netcomm/Status/HasUserCode": False}),
        "ds": dict(state={"ds_attached": False}),
        "opmode": dict(state={"mode": "teleoperated"}, robot={"/DriverStation/OpMode": "Pit Test"}),
        "can": dict(robot={"/HOT/CAN/RF/State": "BusOff"}),
        "sys": dict(system={"/sys/brownout": 1.0}),
        "jetson": dict(heartbeat_age=8.0),
        "cam:FRONT": dict(cameras={"FRONT": pm.CamLive(nt_connected=False)}),
    }
    for key, over in cases.items():
        items = pm.grade(good_inputs(**over))
        assert by_key(items)[key].status == "fail", key
        assert not pm.ready(items) and key in [i.key for i in pm.not_ready(items)]


def test_warnings_dont_block():
    items = pm.grade(good_inputs(
        system={CTRE + "Fault_Hardware/active": 0, '/Netcomm/Alerts/CTRE/1/Talon FX 10 ("RF") StickyFault_Hardware/active': 1.0},
        robot={pm.HV + "heartbeat/throttled": True},
        cameras={"FRONT": pm.CamLive(nt_connected=True, capture_fps=20.0, streaming_s=10.0, stream_fps=20.0)},
    ))
    k = by_key(items)
    assert k["motors"].status == "warn" and k["jetson"].status == "warn" and k["cam:FRONT"].status == "warn"
    assert pm.ready(items)


def test_opmode_tile():
    def tile(mode, name, **kw):
        return by_key(pm.grade(good_inputs(state={"mode": mode}, robot={"/DriverStation/OpMode": name}, **kw)))["opmode"]

    t = tile("teleoperated", "Teleop")
    assert (t.status, t.value) == ("pass", "Teleop")
    t = tile("teleoperated", "Teleop Practice")  # another teleop opmode: no startup song
    assert t.status == "fail" and "Select Teleop" in t.detail
    assert tile("teleoperated", "").status == "fail"
    assert tile("utility", "Pit Test").status == "fail"  # a test opmode
    assert tile("teleoperated", "Anything", want_teleop="").status == "pass"  # setting empty: any

    # DS in Auto (on the field): the teleop choice from the DS's saved settings
    t = tile("autonomous", "Drive and Intake")  # good teleop + an auto: only yellow, doesn't block READY
    assert (t.status, t.value) == ("warn", "Teleop · Auto: Drive and Intake")
    t = tile("autonomous", "Drive and Intake", ds_teleop="Practice Teleop")
    assert (t.status, t.value) == ("fail", "Teleop: Practice Teleop") and "saved settings" in t.detail
    assert tile("autonomous", "Drive and Intake", ds_teleop="").status == "fail"  # none / not robot code's
    # no DS settings: the teleop seen while the DS was in Teleop, else red until it's been checked
    t = tile("autonomous", "Drive and Intake", ds_teleop=None, seen_teleop="Teleop")
    assert t.status == "warn" and "was in Teleop" in t.detail
    assert tile("autonomous", "Drive and Intake", ds_teleop=None, seen_teleop="Practice Teleop").status == "fail"
    t = tile("autonomous", "Drive and Intake", ds_teleop=None)
    assert (t.status, t.value) == ("fail", "Teleop not checked") and "then switch back to Auto" in t.detail


def test_opmode_names_and_ds_settings():
    raw = bytes.fromhex(
        "0a2b092bfb1895ffffff02120654656c656f701a00220028ffffffffffffffffff0130ffffffffffffffffff01"
        "0a340990d19b3000000002120f50726163746963652054656c656f701a00220028ffffffffffffffffff01"
        "30ffffffffffffffffff01"
    )  # captured from a SystemCore
    names = pm.opmode_names(raw)
    assert names == {216172780320258859: "Teleop", 144115188891373968: "Practice Teleop"}
    assert pm.opmode_names(None) == {} and pm.opmode_names(b"\xff") == {}
    h = 144115188891373968
    assert pm.ds_teleop_name({"TeleOpModeHash": h}, names) == "Practice Teleop"
    assert pm.ds_teleop_name({"TeleOpModeHash": 0}, names) == ""
    assert pm.ds_teleop_name({}, names) is None and pm.ds_teleop_name({"TeleOpModeHash": h}, {}) is None


def test_camera_stream_states():
    def cam(**kw):
        return pm.camera("FRONT", pm.CamLive(nt_connected=True, capture_fps=60.0, **kw))

    assert cam(streaming_s=0.0, error="No direct Jetson address").status == "fail"
    assert cam(streaming_s=1.0, stream_fps=0.0).status == "waiting"
    assert cam(streaming_s=9.0, stream_fps=0.0, stalled=True).status == "fail"
    assert cam(streaming_s=9.0, stream_fps=25.0, frozen=True).status == "warn"
    missing = pm.camera("X", pm.CamLive())
    assert (missing.status, missing.value) == ("fail", "missing")
    early = pm.camera("X", pm.CamLive(), hotvision_up=False)
    assert (early.status, early.value) == ("waiting", "not seen yet")


def test_listed_camera_not_there_blocks_ready():
    for up, status in ((True, "fail"), (False, "waiting")):
        items = pm.grade(good_inputs(cameras={"FRONT": pm.CamLive()}, hotvision_up=up))
        assert by_key(items)["cam:FRONT"].status == status
        assert not pm.ready(items)


def test_cameras_wanted():
    topics = ["/HOTVision/FRONT/connected", "/HOTVision/LEFT/connected", "/HOTVision/BACK/apriltag/x",
              "/HOTVision/heartbeat/seq"]
    assert pm.cameras_wanted(topics, "") == ["FRONT", "LEFT"]
    assert pm.cameras_wanted(topics, "FRONT, BACK_LEFT") == ["FRONT", "BACK_LEFT"]
    assert pm.cameras_wanted([], "A, B, A, C, D, E") == ["A", "B", "C", "D"]  # 4 spots, no repeats
    many = [f"/HOTVision/C{i}/connected" for i in range(6)]
    assert len(pm.cameras_wanted(many, "")) == pm.CAM_SLOTS


def test_prematch_camera_spots(tmp_path, monkeypatch):
    """Listed cameras have their spots from the start and show why there's no picture; the rest are empty."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.prematch_tab import PrematchTab

    app = QApplication.instance() or QApplication([])
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port = 15891  # nothing there
    s.system_server = False
    s.device("Jetson").hosts = [HostEntry("127.0.0.1")]
    s.device("Jetson").web_port = 15890  # nothing there either
    s.prematch_cameras = "FRONT, LEFT"
    ctx = AppContext(s)
    try:
        tab = PrematchTab(ctx)
        assert tab._cam_order == ["FRONT", "LEFT"]
        assert tab.cams["FRONT"].img.text() == "not checking"
        assert [e.isHidden() for e in tab.empty] == [True, True, False, False]
        tab.show()
        for _ in range(5):
            tab._tick(ctx.update_state())
            app.processEvents()
        k = by_key(tab.items)
        assert (k["cam:FRONT"].status, k["cam:FRONT"].value) == ("waiting", "not seen yet")
        assert tab.cams["FRONT"].img.text().startswith("NOT SEEN YET")
        assert "WAIT" in tab.cams["LEFT"].label.text()
        assert not tab.is_ready()
        tab.shutdown()
        assert tab.cams["FRONT"].img.text() == "not checking"
    finally:
        ctx.stop_nt()


def test_prematch_tab_on_the_field(tmp_path, monkeypatch):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire import joysticks
    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.prematch_tab import PrematchTab

    monkeypatch.setattr(joysticks, "connected", lambda: [Joystick(0, "Xbox"), Joystick(1, "Xbox")])
    fake = [sys.executable, str(ROOT / "tools" / "fake_robot.py")]
    p = subprocess.Popen(fake + ["--port", "15898", "--fms", "--auto", "--web-port", "15899"])
    psys = subprocess.Popen(fake + ["--port", "15897", "--system", "--fms", "--auto"])
    app = QApplication.instance() or QApplication([])
    ctx = None
    try:
        time.sleep(0.8)
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port, s.system_port = 15898, 15897
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        jet = s.device("Jetson")
        jet.hosts = [HostEntry("127.0.0.1"), HostEntry("10.0.67.7", via="SystemCore")]  # the via one is skipped
        jet.web_port = 15899
        s.prematch_battery_v = 11.0  # the fake battery is 11.55 V
        ds_dir = tmp_path / "FIRSTDriverStation"
        (ds_dir / "Logs").mkdir(parents=True)
        s.ds_log_dir = str(ds_dir / "Logs")
        storage = ds_dir / "DriverStationStorage.json"
        storage.write_text(json.dumps({"TeleOpModeHash": 216172780320258859, "AutoOpModeHash": 72057594596563499}))
        ctx = AppContext(s)
        tab = PrematchTab(ctx)
        closed = []
        tab.close_requested.connect(lambda: closed.append(1))
        tab.show()

        def spin_until(cond, limit=20.0):
            t = time.time()
            while time.time() - t < limit and not cond():
                ctx.update_state()  # the app's 1 s tick, faster
                app.processEvents()
                time.sleep(0.1)
            return cond()

        assert spin_until(lambda: ctx.state.fms_attached and tab.active)
        # on the field everything else drops its subscriptions; this tab keeps reading and streaming
        assert spin_until(lambda: tab.is_ready(), 25.0), [(i.key, i.status, i.value, i.detail) for i in tab.items]
        k = by_key(tab.items)
        assert k["opmode"].value == "Teleop · Auto: Drive and Intake" and k["opmode"].status == "warn"
        assert k["field"].value == "Red 2"
        assert set(tab.cams) == {"LEFT", "FRONT", "BACK_LEFT", "BACK_RIGHT"}
        assert all(v.reader is not None and v.reader.st.frames > 0 for v in tab.cams.values())
        assert tab.ready.text().startswith("READY")

        # the DS's teleop choice changes while it's in Auto: seen through its saved settings
        storage.write_text(json.dumps({"TeleOpModeHash": 144115188891373968}))
        assert spin_until(lambda: by_key(tab.items)["opmode"].status == "fail" and not tab.is_ready())
        assert by_key(tab.items)["opmode"].value == "Teleop: Practice Teleop"
        storage.write_text(json.dumps({"TeleOpModeHash": 216172780320258859}))
        assert spin_until(lambda: tab.is_ready())
        tab.ready.click()
        assert closed == [1]

        # the match starts: everything stops and stays stopped
        tab._tick(RobotState(nt_connected=True, known=True, fms_attached=True, enabled=True))
        assert tab.match_running and not tab.active
        assert all(v.reader is None for v in tab.cams.values())
        assert tab._robot_uid is None and tab._sys_uid is None
        assert tab.ready.text() == "MATCH RUNNING"
        tab._tick(RobotState(nt_connected=True, known=True, fms_attached=True, enabled=False))  # between auto and teleop
        assert not tab.active
        tab.shutdown()
    finally:
        if ctx is not None:
            ctx.stop_nt()
        p.kill()
        psys.kill()


def test_api_cameras():
    d = {"FRONT": {"pipelines": ["apriltag", "raw"], "connected": True, "fps": 59.5}, "X": "junk"}
    assert pm.api_cameras(d) == {"FRONT": {"pipelines": ["apriltag"], "connected": True, "fps": 59.5}}
    assert pm.cameras_wanted([], "", pm.api_cameras(d)) == ["FRONT"]


def test_prematch_streams_without_robot_code(tmp_path, monkeypatch):
    """Robot code's NT isn't there (no HOTVision topics): the cameras come from HOTVision's own list."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.prematch_tab import PrematchTab

    p = subprocess.Popen([sys.executable, str(ROOT / "tools" / "fake_robot.py"), "--port", "15894", "--web-port", "15893"])
    app = QApplication.instance() or QApplication([])
    ctx = None
    try:
        time.sleep(0.8)
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port = 15892  # nothing there: robot code not running
        s.system_server = False
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        jet = s.device("Jetson")
        jet.hosts = [HostEntry("127.0.0.1")]
        jet.web_port = 15893
        ctx = AppContext(s)
        tab = PrematchTab(ctx)
        tab.show()
        t = time.time()
        while time.time() - t < 20 and not (
            len(tab.cams) == 4 and all(v.reader is not None and v.reader.st.frames > 0 for v in tab.cams.values())
            and by_key(tab.items).get("cam:FRONT", pm.Item("", "", "waiting", "")).status in ("pass", "warn")
        ):
            tab._tick(ctx.update_state())
            app.processEvents()
            time.sleep(0.1)
        assert set(tab.cams) == {"LEFT", "FRONT", "BACK_LEFT", "BACK_RIGHT"}
        assert all(v.reader.st.frames > 0 for v in tab.cams.values())
        assert by_key(tab.items)["cam:FRONT"].status in ("pass", "warn")
        assert not tab.is_ready()  # robot code isn't running
        tab.shutdown()
        assert all(v.reader is None for v in tab.cams.values())
    finally:
        if ctx is not None:
            ctx.stop_nt()
        p.kill()


def test_can_tile_shows_every_bus():
    it = pm.can(good_inputs(robot={"/HOT/CAN/DT/UtilizationPct": 31.0, "/HOT/CAN/DT/State": "ErrorActive"}))
    assert it.value == "peak 40 %" and it.detail.splitlines() == ["DT: 31 % · RF: 40 %"]
