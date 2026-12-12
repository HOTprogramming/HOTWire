"""Motor faults from CTRE's alerts on the SystemCore server (hotwire/pitcheck/ctre_alerts.py)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hotwire.pitcheck import canbus as canc
from hotwire.pitcheck import config as pc
from hotwire.pitcheck import ctre_alerts as ca
from hotwire.pitcheck import motors as mc
from tests.test_nt_fake_robot import BACKENDS

ROOT = Path(__file__).parents[1]
NT_PORT, SYS_PORT = 15890, 15891
R = ca.ROOT


def test_config():
    assert pc.load_text("signals: {}").motors == mc.MotorCheckCfg()  # on by default
    assert not pc.load_text("signals: {}\nmotors: false").motors.enabled
    cfg = pc.load_text('signals: {}\nmotors: {expect: [Intake/Pivot, /Shooter/Flywheel], names: {"Talon FX 16 (RF)": Intake/Pivot}}')
    assert cfg.motors.expect == ["Intake/Pivot", "Shooter/Flywheel"] and not cfg.errors
    assert cfg.motors.names == {"Talon FX 16 (RF)": "Intake/Pivot"}
    bad = pc.load_text("signals: {}\nmotors: {expect: Intake/Pivot, colour: red}")
    assert len(bad.errors) == 2, bad.errors


def test_parse_and_grade():
    t = f'{R}/2/Talon FX 9 ("RF") Fault_RotorFault1/active'
    assert ca.parse(t) == ("Talon FX 9 (RF)", "Fault_RotorFault1", "active")
    assert ca.parse(f'{R}/0/Pigeon 2 50 ("DT") IsConnected/text') == ("Pigeon 2 50 (DT)", "IsConnected", "text")
    assert ca.parse(f'{R}/0/Talon FX 12 ("can_s0") HasReset/active')[0] == "Talon FX 12 (can_s0)"
    assert ca.parse("/Netcomm/Alerts/Motors/0/Intake/Pivot/active") is None
    assert ca.parse(f"{R}/1/Signal Logger Stopped/active") is None
    # CTRE's levels don't say how bad it is: graded by kind
    assert ca.grade("Fault_RotorFault1") == "fail" and ca.grade("IsConnected") == "fail"
    assert ca.grade("Fault_BadMagnet") == "fail"
    assert ca.grade("StickyFault_Hardware") == "warn" and ca.grade("HasReset") == "warn"
    assert ca.describe("IsConnected") == "not connected (CAN)" and ca.describe("StickyFault_Hardware") == "sticky Hardware"
    assert ca.explanation('CANcoder 40 ("DT"): Fault_BadMagnet - The magnet distance is not correct') == (
        "The magnet distance is not correct"
    )


def _a(dev, kind, lvl=0):
    return f"{R}/{lvl}/{dev} {kind}/active"


def test_live_status():
    vals = {
        _a('Talon FX 9 ("RF")', "Fault_RotorFault1", 2): 123,
        _a('Talon FX 9 ("RF")', "IsConnected"): 0,
        _a('Talon FX 1 ("DT")', "StickyFault_Hardware", 1): 456,
        _a('CANcoder 47 ("RF")', "IsConnected"): 789,
    }
    n, problems, warns = ca.live_status(list(vals), vals.get, {"Talon FX 9 (RF)": "Shooter/Left Top"})
    assert n == 3 and warns == 1
    assert problems == ["CANcoder 47 (RF): not connected (CAN)", "Shooter/Left Top: RotorFault1"]


def test_analyze_alerts():
    rot, txt = _a('Talon FX 9 ("RF")', "Fault_RotorFault1", 2), f'{R}/2/Talon FX 9 ("RF") Fault_RotorFault1/text'
    rec = {
        rot: [(9.0, 0.0), (11.5, 5.0)],
        txt: [(11.5, 'Talon FX 9 ("RF"): Fault_RotorFault1 - The rotor is not where it should be')],
        _a('Talon FX 1 ("DT")', "StickyFault_Hardware", 1): [(9.0, 7.0)],
        _a('Talon FX 2 ("DT")', "IsConnected"): [(9.0, 0.0)],
        _a('CANcoder 47 ("RF")', "Fault_BadMagnet", 1): [(9.0, 0.0), (15.0, 3.0)],  # after the window
    }
    devs = ca.devices_in_recording(rec)
    cfg = mc.MotorCheckCfg(names={"Talon FX 9 (RF)": "Shooter/Left Top"}, expect=["Intake/Pivot"])
    (r,) = ca.analyze_alerts(cfg, rec, devs, 10.0, 14.0, final=True)
    by = {m.kind: m for m in r.metrics}
    assert by["Shooter/Left Top"].status == "fail"
    assert "RotorFault1 (from 1.5 s)" in by["Shooter/Left Top"].detail and "rotor is not" in by["Shooter/Left Top"].detail
    assert by["Talon FX 1 (DT)"].status == "warn" and "sticky Hardware (the whole test)" in by["Talon FX 1 (DT)"].detail
    assert by["Talon FX 2 (DT)"].status == "pass"
    assert by["CANcoder 47 (RF)"].status == "pass"  # its fault came after the run
    assert by["Intake/Pivot"].status == "fail"  # expected, not among the alerts
    assert r.status == "fail" and r.check.name == mc.NAME
    (r,) = ca.analyze_alerts(mc.MotorCheckCfg(), rec, None, 10, 14, final=False)
    assert r.status == "running"
    assert ca.analyze_alerts(mc.MotorCheckCfg(enabled=False), rec, devs, 10, 14, True) == []
    bad = []
    assert mc.parse({"names": ["x"]}, bad) == mc.MotorCheckCfg() and bad


@pytest.mark.parametrize("backend", BACKENDS)
def test_pit_test_reads_ctre_alerts(tmp_path, monkeypatch, backend):
    """Fake robot code (with two bad CAN buses) + fake SystemCore server with a RotorFault1 and a sticky
    fault: the header badge and the Pit Test's Motor faults row come from the alerts, the CAN bus row
    from HOT/CAN, the saved recording re-checks the same, and every subscription is closed after the run."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.pitcheck.recorder import load_csv
    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext
    from hotwire.ui.pit_tab import PitTab

    fake = [sys.executable, str(ROOT / "tools" / "fake_robot.py")]
    procs = [
        subprocess.Popen(fake + ["--port", str(NT_PORT), "--can-util", "RF=85", "--can-errors", "DT"],
                         stdout=subprocess.DEVNULL),
        subprocess.Popen(fake + ["--port", str(SYS_PORT), "--system", "--ctre-alert", "Talon FX 10 (RF)=Fault_RotorFault1",
                                 "--ctre-alert", "CANcoder 47 (RF)=StickyFault_Undervoltage"], stdout=subprocess.DEVNULL),
    ]
    try:
        time.sleep(1.0)
        app = QApplication.instance() or QApplication([])
        f = tmp_path / "pit_checks.yaml"
        shutil.copy(ROOT / "examples" / "pit_checks_2027.yaml", f)
        s = Settings()
        s.save_folder = str(tmp_path / "save")
        s.nt_port, s.system_port, s.system_server = NT_PORT, SYS_PORT, True
        s.nt_backend = backend
        s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
        s.device("SystemCore").auto = False
        s.device("Jetson").hosts = []
        s.pit_config = str(f)
        s.save()
        ctx = AppContext(s)
        last = [0.0]

        def spin(sec, until):
            t = time.time()
            while time.time() - t < sec:
                app.processEvents()
                if time.time() - last[0] > 0.5:
                    last[0] = time.time()
                    ctx.update_state()
                if until():
                    return True
                time.sleep(0.02)
            return until()

        try:
            assert spin(6, lambda: ctx.nt.connected and ctx.system.nt.connected and ctx.state.known)
            # header: from the alerts (4 CTRE devices)
            assert spin(4, lambda: ctx.motor_faults()[0] == 4), ctx.motor_faults()
            assert ctx.motor_warnings == 1
            assert ctx.motor_faults()[1] == ["Talon FX 10 (RF): RotorFault1"]

            tab = PitTab(ctx)
            assert ("–", mc.NAME, None, "") in tab.planned_rows()  # planned before the run
            assert ("–", canc.NAME, None, "") in tab.planned_rows()
            tab.start_recording()
            assert spin(4, lambda: tab._alerts is not None and tab._alerts.devices is not None)
            assert spin(3, lambda: any(r.check.name == mc.NAME and r.status == "fail" for r in tab.results))
            assert spin(3, lambda: tab.can_list is not None), "CAN buses never looked up"
            assert tab.can_list == ["DT", "RF", "can_s0"]
            spin(2.5, lambda: False)  # DT's error counter goes up once a second
            # live: the CAN row has data while recording (not "not published")
            (c,) = [r for r in tab.results if r.check.name == canc.NAME]
            assert not any("not on NetworkTables" in m.detail for m in c.metrics), c.metrics
            tab.stop_recording()
            (r,) = [r for r in tab.results if r.check.name == mc.NAME]
            by = {m.kind: m.status for m in r.metrics}
            # the example file names the devices (motors: names:)
            assert by == {"Shooter/Flywheel": "fail", "Intake/Pivot": "pass", "Intake/Pivot/CANcoder": "warn",
                          "Intake/Roller": "pass"}, r.metrics
            assert "RotorFault1" in r.note
            (c,) = [r for r in tab.results if r.check.name == canc.NAME]
            can_by = {m.kind: m.status for m in c.metrics}
            assert c.status == "fail" and can_by["RF: use"] == "fail" and can_by["DT: errors"] == "fail", c.metrics
            assert can_by["can_s0: use"] == "pass" and can_by["can_s0: state"] == "pass", c.metrics
            names = [x.check.name for x in tab.results]
            assert names.index(mc.NAME) + 1 == names.index(canc.NAME)  # motors, then CAN
            # every subscription the run opened is closed
            assert tab._alerts._uid is None
            assert tab._can.rec is None and tab._can._disc_uid is None
            run = sorted((tmp_path / "save" / "PitTests").iterdir())[-1]
            rec = load_csv(run / "recording.csv")
            tab.rec, tab.rec_source = rec, str(run / "recording.csv")
            tab.run_analysis(final=True)
            (again,) = [r for r in tab.results if r.check.name == mc.NAME]
            assert {m.kind: m.status for m in again.metrics} == by
            (c2,) = [r for r in tab.results if r.check.name == canc.NAME]
            assert {m.kind: m.status for m in c2.metrics} == can_by
            tab.shutdown()
        finally:
            ctx.stop_nt()
    finally:
        for p in procs:
            p.terminate()
            p.wait(5)
