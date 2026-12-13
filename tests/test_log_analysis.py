"""Offline log analysis (hotwire/loganalysis.py) and the Analysis tab, on synthetic logs."""

from __future__ import annotations

import struct
from pathlib import Path

from hotwire import loganalysis as la
from tests.test_energy import _wpilog, control_word


def _f64(v: float) -> bytes:
    return struct.pack("<d", v)


def _i64(v: int) -> bytes:
    return struct.pack("<q", v)


def _b(v: bool) -> bytes:
    return bytes([int(v)])


def _pb_len(field: int, b: bytes) -> bytes:
    assert len(b) < 128
    return bytes([field << 3 | 2, len(b)]) + b


def robot_log(path: Path) -> Path:
    """Auto 2-17 s, teleop 20-30 s, log to 32 s.
    FRONT: drops out 18-19 s (disabled) and 22-23 s (teleop). BACK: never connected. LEFT: fine.
    HOTVision heartbeat stops 8-12 s (auto) and restarts at 12 s."""
    entries = [
        (1, "DS:controlWord", "struct:ControlWord"),
        (2, "NT:/HOT/Robot/BatteryVolts", "double"),
        (3, "NT:/HOTVision/FRONT/connected", "boolean"),
        (4, "NT:/HOTVision/FRONT/capture_fps", "double"),
        (5, "NT:/HOTVision/BACK/connected", "boolean"),
        (6, "NT:/HOTVision/heartbeat/seq", "int64"),
        (7, "NT:/HOTVision/heartbeat/app_uptime_s", "double"),
        (8, "NT:/HOTVision/events/last_event", "string"),
        (9, "NT:/HOTVision/LEFT/connected", "boolean"),
        (10, "NT:/HOTVision/LEFT/capture_fps", "double"),
    ]
    recs = []
    for ts, en_, mode in ((0, False, 0), (2, True, 1), (17, False, 1), (20, True, 2), (30, False, 2)):
        recs.append((1, ts, control_word(en_, mode)))
    for ts, v in ((0, True), (18, False), (19, True), (22, False), (23, True)):
        recs.append((3, ts, _b(v)))
    recs += [(5, 0, _b(False)), (9, 0, _b(True))]
    seq = 0
    t = 0.0
    while t < 32.0:
        recs.append((2, t, _f64(12.4)))
        recs += [(4, t, _f64(60.0)), (10, t, _f64(60.0))]
        if not 8 < t < 12:
            seq += 1
            recs.append((6, t, _i64(seq)))
            recs.append((7, t, _f64(t + 100 if t < 10 else t - 12)))
        t = round(t + 0.25, 6)
    for i in range(5):
        recs.append((8, 13 + i * 0.1, f"camera: FRONT: frames resumed after {i + 1}.0 s".encode()))
    path.write_bytes(_wpilog(entries, recs))
    return path


def ds_log(path: Path) -> Path:
    """Same match from the Driver Station: battery dips to 6.5 V at 25 s, TCP drops at 24 s,
    one error (two lines of text, 2 occurrences)."""
    entries = [
        (1, "DS:/Dscomm/Status/Power/Battery", "double"),
        (2, "DS:/Dscomm/Control/Robot/ControlData", "proto:ProtobufControlData"),
        (3, "DS:/Dscomm/Status/Connection/HasTcpConn", "boolean"),
        (4, "DS:/Dscomm/Console/ErrorInfo", "proto:ProtobufErrorInfoTimestamp"),
        (5, "DS:/Dscomm/Status/Timing/LostPackets", "int64"),
    ]
    recs = []
    for ts, word in ((0, 0), (2, 0b011), (17, 0b010), (20, 0b101), (30, 0b100)):  # bit 0 enabled, bits 1-2 mode
        recs.append((2, ts, bytes([5 << 3, word])))
    t = 0.0
    while t < 32.0:
        recs.append((1, t, _f64(6.5 if 25 <= t < 25.5 else 12.6)))
        recs.append((5, t, _i64(1 if 2 <= t < 17 else 0)))
        t = round(t + 0.5, 6)
    recs += [(3, 0, _b(True)), (3, 24, _b(False)), (3, 24.5, _b(True))]
    inner = bytes([1 << 3, 1]) + _pb_len(3, b"CAN frame not received\nCheck the wiring")
    recs.append((4, 21, _pb_len(1, inner) + bytes([4 << 3, 2])))
    path.write_bytes(_wpilog(entries, recs))
    return path


def match_folder(tmp_path: Path) -> Path:
    d = tmp_path / "save" / "SystemCore" / "MIGA" / "Q12"
    (d / "ds").mkdir(parents=True)
    log = robot_log(d / "WPILIB_20261128_192647_MIGA_Q12.wpilog")
    ds_log(d / "ds" / "FIRST_DS_20261128_192650.wpilog")
    return log


def by_check(a: la.Analysis) -> dict[str, la.Finding]:
    return {f.check: f for f in a.findings}


def test_match_with_ds_log(tmp_path):
    log = match_folder(tmp_path)
    a = la.analyze(log)
    f = by_check(a)
    assert a.ds_log.endswith("FIRST_DS_20261128_192650.wpilog")
    assert a.title.startswith("Q12 (MIGA)")
    assert a.enabled.startswith("0:25")  # 15 s auto + 10 s teleop
    assert a.status == "fail"
    assert f["Battery"].status == "fail" and "6.5" in f["Battery"].summary
    assert f["Driver Station link"].status == "fail"
    assert any("lost the connection at 0:22" in d for d in f["Driver Station link"].details)  # 24 s = 22 s after the first enable
    assert f["Errors and warnings"].status == "warn"
    err = f["Errors and warnings"].details[0]
    assert "ERROR x2" in err and "\n" not in err and "CAN frame not received | Check the wiring" in err
    # FRONT: the teleop drop fails it; the one while disabled is marked as such
    front = f["Camera FRONT"]
    assert front.status == "fail"
    assert "disconnected at 0:16 (disabled) for 1.0 s" in front.details
    assert "disconnected at 0:20 for 1.0 s" in front.details
    assert f["Camera BACK"].status == "warn"
    assert f["Camera LEFT"].status == "pass"
    jet = f["Jetson / HOTVision"]
    assert jet.status == "fail"
    assert any(d.startswith("heartbeat stopped for") and d.endswith("at 0:06") for d in jet.details)
    assert any(d.startswith("HOTVision restarted at 0:10") for d in jet.details)
    # five events that differ only in a number: one line
    ev = [d for d in jet.details if "frames resumed" in d]
    assert len(ev) == 1 and ev[0].startswith("event x5, 0:11 to 0:11")


def test_without_ds_log_uses_the_robot_battery(tmp_path):
    log = robot_log(tmp_path / "WPILIB_20261128_192647.wpilog")
    a = la.analyze(log)
    f = by_check(a)
    assert a.ds_log == ""
    assert "Driver Station link" not in f
    assert f["Battery"].status == "pass" and "12.4" in f["Battery"].summary
    assert " · " not in a.title  # not an FMS match: just the start time
    assert "not found" in la.report_text(a)


def test_saved_next_to_the_log_and_reused(tmp_path):
    log = match_folder(tmp_path)
    a = la.analyze_and_save(log)
    assert la.report_path(log).read_text(encoding="utf-8").startswith(f"HOTWire log analysis: {log.name}")
    again = la.cached(log)
    assert again is not None and again.status == a.status and len(again.findings) == len(a.findings)
    assert la.analyze_and_save(log).analyzed == a.analyzed  # from the cache
    import os
    import time

    os.utime(log, (time.time() + 10, time.time() + 10))  # the log changed: analyzed again
    assert la.cached(log) is None


def test_merge_repeated_details():
    details = [f"heartbeat stopped for {i}.5 s at 0:{i:02d}" for i in range(10, 16)] + ["lowest 5.0 V"]
    out = la._merge(details)
    assert out[:3] == details[:3]
    assert out[3] == "... 3 more like this, last at 0:15"
    assert out[4] == "lowest 5.0 V"


def test_logs_in_folder_and_latest(tmp_path):
    log = match_folder(tmp_path)
    assert la.logs_in(tmp_path / "save") == [log]  # not the DS log
    assert la.logs_in(log) == [log]
    assert la.latest_log(tmp_path / "save") == log


def test_analysis_tab_shows_the_newest_log(tmp_path, monkeypatch):
    import os
    import time

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.analysis_tab import AnalysisTab
    from hotwire.ui.context import AppContext

    app = QApplication.instance() or QApplication([])
    log = match_folder(tmp_path)
    (tmp_path / "other").mkdir()
    other = robot_log(tmp_path / "other" / "WPILIB_20261127_100000.wpilog")
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port = 15897
    s.system_server = False
    s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
    ctx = AppContext(s)

    def wait(cond, limit=15):
        t = time.time()
        while time.time() - t < limit and not cond():
            app.processEvents()
            time.sleep(0.02)
        assert cond()

    try:
        tab = AnalysisTab(ctx)
        tab.show()
        wait(lambda: log in tab.results and tab._job is None)
        assert tab.current == log and tab.logs == [log]
        assert tab.badge.text() == "FAIL" and tab.badge.isVisible()
        assert tab.log_table.item(0, 1).text() == "Q12 (MIGA)"
        assert tab.log_table.item(0, 2).text() == "FAIL"
        top = [tab.tree.topLevelItem(i) for i in range(tab.tree.topLevelItemCount())]
        assert top[0].text(0) == "FAIL" and top[-1].text(0) == "PASS"  # worst first
        assert la.report_path(log).exists() and tab.b_report.isEnabled()
        # another folder
        tab.set_folder(tmp_path / "other")
        wait(lambda: tab.logs == [other] and other in tab.results and tab._job is None)
        assert tab.b_save.isVisible()
        tab.set_folder(None)
        wait(lambda: tab.logs == [log])
        tab.shutdown()
    finally:
        ctx.stop_nt()


def test_ask_chat_copies_are_not_listed(tmp_path):
    log = match_folder(tmp_path)
    req = tmp_path / "save" / "AskChat" / "20261213_144730_Q12"
    req.mkdir(parents=True)
    robot_log(req / "robot.wpilog")
    assert la.logs_in(tmp_path / "save") == [log]  # the original, not the request's copy
    assert la.logs_in(req) == [req / "robot.wpilog"]  # picked on purpose: still found
