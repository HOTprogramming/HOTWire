"""CAN bus health checks (hotwire/pitcheck/canbus.py)."""

from __future__ import annotations

from hotwire.pitcheck import canbus as cc
from hotwire.pitcheck import config as pc


def _bus(name, util=(30.0, 40.0), errors=(5, 5), busoff=(0, 0), txfull=(0, 0), state=("ErrorActive",), status="OK"):
    b = f"/HOT/CAN/{name}/"
    return {
        b + "UtilizationPct": [(9.0 + i, v) for i, v in enumerate(util)],
        b + "ErrorCount": [(9.0 + i * 2, v) for i, v in enumerate(errors)],
        b + "BusOffCount": [(9.0 + i * 2, v) for i, v in enumerate(busoff)],
        b + "TxFullCount": [(9.0 + i * 2, v) for i, v in enumerate(txfull)],
        b + "State": [(9.0 + i * 2, v) for i, v in enumerate(state)],
        b + "Status": [(9.0, status)],
    }


def test_config():
    assert pc.load_text("signals: {}").can == cc.CanCheckCfg()  # on by default
    assert not pc.load_text("signals: {}\ncan: false").can.enabled
    cfg = pc.load_text("signals: {}\ncan: {expect: [RF, DT], max_util_pct: 60, max_errors: 3}")
    assert cfg.can.expect == ["RF", "DT"] and cfg.can.max_util_pct == 60 and cfg.can.max_errors == 3 and not cfg.errors
    bad = pc.load_text("signals: {}\ncan: {expect: RF, max_util_pct: lots, speed: 1}")
    assert len(bad.errors) == 3, bad.errors


def test_buses_found():
    names = ["/HOT/CAN/RF/UtilizationPct", "/HOT/CAN/RF/State", "/HOT/CAN/DT/UtilizationPct", "/HOT/CAN/x/State"]
    assert cc.buses_in_topics(names) == ["DT", "RF"]
    assert cc.rise([(0, 3), (1, 5), (2, 0), (3, 2)]) == 4  # a restart (5 -> 0) doesn't hide the increases


def test_analyze():
    rec = {}
    rec.update(_bus("OK"))
    rec.update(_bus("BUSY", util=(50.0, 82.0)))
    rec.update(_bus("ERR", errors=(5, 7)))
    rec.update(_bus("OFF", busoff=(0, 1), state=("ErrorActive", "BusOff")))
    rec.update(_bus("TX", txfull=(0, 2), status="CanMessageStale"))
    buses = cc.buses_in_recording(rec) + ["GONE"]
    (r,) = cc.analyze_can(cc.CanCheckCfg(), rec, buses, 10.0, 14.0, final=True)
    by = {m.kind: m.status for m in r.metrics}
    assert all(v == "pass" for k, v in by.items() if k.startswith("OK:")), by
    assert by["BUSY: use"] == "fail"
    assert by["ERR: errors"] == "fail" and by["ERR: use"] == "pass"
    assert by["OFF: bus off"] == "fail" and by["OFF: state"] == "fail"
    assert by["TX: transmit full"] == "warn" and by["TX: status"] == "warn"
    assert by["GONE: use"] == "fail"
    assert r.status == "fail"
    # an allowed error count
    (r2,) = cc.analyze_can(cc.CanCheckCfg(max_errors=5), _bus("ERR", errors=(5, 7)), ["ERR"], 10, 14, True)
    assert r2.status == "pass" and r2.note == "1 bus(es) OK"


def test_no_buses_and_live():
    (r,) = cc.analyze_can(cc.CanCheckCfg(), {}, [], 10, 14, True)
    assert r.status == "info"
    (r,) = cc.analyze_can(cc.CanCheckCfg(), {}, None, 10, 14, False)
    assert r.status == "running"
    (r,) = cc.analyze_can(cc.CanCheckCfg(), _bus("B", util=(90.0,)), ["B"], 10, 14, False)
    assert r.status == "fail"  # live: fails at once
    assert cc.analyze_can(cc.CanCheckCfg(enabled=False), _bus("B"), ["B"], 10, 14, True) == []
