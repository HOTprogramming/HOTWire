"""Jetson journal per boot (hotwire/jetsonjournal.py) against a fake SSH connection."""

from __future__ import annotations

import gzip
import threading

import pytest

from hotwire import jetsonjournal as jj
from hotwire.settings import Device

IDS = ["a" * 32, "b" * 32, "c" * 32, "d" * 32]

OLD_FORMAT = f"""-2 {IDS[0]} Thu 2026-12-10 18:01:02 EST—Thu 2026-12-10 18:40:00 EST
-1 {IDS[1]} Thu 2026-12-10 18:01:02 EST—Thu 2026-12-10 19:10:00 EST
 0 {IDS[2]} Thu 2026-12-10 18:01:02 EST—Thu 2026-12-10 19:30:00 EST
"""
NEW_FORMAT = f"""IDX BOOT ID                          FIRST ENTRY                 LAST ENTRY
 -1 {IDS[1]} Thu 2026-12-10 18:01:02 EST Thu 2026-12-10 19:10:00 EST
  0 {IDS[2]} Thu 2026-12-10 18:01:02 EST Thu 2026-12-10 19:30:00 EST
"""


class FakeConn:
    """Answers journalctl like a Jetson would; each boot's export is gzip of its id."""

    def __init__(self, listing=OLD_FORMAT, list_err="", export_rc=0, on_chunk=None):
        self.listing, self.list_err, self.export_rc, self.on_chunk = listing, list_err, export_rc, on_chunk
        self.cmds: list[str] = []

    def run(self, cmd, timeout=20.0):
        self.cmds.append(cmd)
        assert cmd == jj.LIST_CMD
        return (1 if self.list_err else 0), self.listing, self.list_err

    def run_to_file(self, cmd, dest, cancel=None, progress=None, header="", timeout=60.0):
        self.cmds.append(cmd)
        assert "rm " not in cmd and "delete" not in cmd and "vacuum" not in cmd  # read-only
        boot = next(w for w in cmd.replace("'", " ").split() if len(w) == 32)
        if "-o export" in cmd:
            data = gzip.compress(f"__CURSOR=x\n_BOOT_ID={boot}\nMESSAGE=hello\n".encode())
            if self.export_rc:
                data = data[:5]  # cut off
        else:
            data = f"== kernel\n[    1.0] usb 1-1: new device ({boot[:4]})\n".encode()
        with open(dest, "wb") as f:
            f.write(header.encode())
            for k in range(0, len(data), 8):
                f.write(data[k:k + 8])
                if progress:
                    progress(k + 8)
                if self.on_chunk:
                    self.on_chunk()
                if cancel is not None and cancel.is_set():
                    return -1, "cancelled"
        return (self.export_rc if "-o export" in cmd else 0), ("boom" if self.export_rc else "")


def dev():
    return Device("Jetson", "jetson", "hotros")


def test_parse_boots_both_formats():
    old = jj.parse_boots(OLD_FORMAT)
    assert [(b.idx, b.boot_id) for b in old] == [(-2, IDS[0]), (-1, IDS[1]), (0, IDS[2])]
    assert "18:40:00" in old[0].span
    new = jj.parse_boots(NEW_FORMAT)  # header line skipped
    assert [b.idx for b in new] == [-1, 0]
    assert jj.parse_boots("No journal files were found.\n") == []


def test_commands_are_read_only_and_checked():
    assert "pipefail" in jj.export_cmd(IDS[0]) and "-o export" in jj.export_cmd(IDS[0])
    t = jj.text_cmd(IDS[0], "hotvision.service")
    assert "-k" in t and "-u hotvision.service" in t and "short-monotonic" in t
    with pytest.raises(AssertionError):
        jj.export_cmd("a; rm -rf /")


def test_pull_copies_finished_boots_once_numbered_in_boot_order(tmp_path):
    done = jj.Done(tmp_path / "done.json")
    save = tmp_path / "save"
    r = jj.pull(FakeConn(), dev(), str(save), done)
    folder = save / "Jetson" / "journal"
    assert r.skipped_current and not r.note
    assert sorted(r.copied) == sorted([
        f"boot_001_{IDS[0][:8]}.journal.gz", f"boot_001_{IDS[0][:8]}.txt",
        f"boot_002_{IDS[1][:8]}.journal.gz", f"boot_002_{IDS[1][:8]}.txt",
    ])  # the oldest boot is 001; the current boot (c...) isn't copied
    assert not list(folder.glob(f"*{IDS[2][:8]}*"))
    assert not list(folder.glob("*.part"))
    with gzip.open(folder / f"boot_002_{IDS[1][:8]}.journal.gz") as f:
        assert IDS[1].encode() in f.read()
    txt = (folder / f"boot_001_{IDS[0][:8]}.txt").read_text(encoding="utf-8")
    assert txt.startswith(f"Jetson system journal, boot {IDS[0]}") and "18:40:00" in txt and "== kernel" in txt

    # again: nothing new
    assert jj.pull(FakeConn(), dev(), str(save), jj.Done(tmp_path / "done.json")).copied == []
    # after a reboot: the old current boot is finished now and gets the next number
    later = f"-2 {IDS[1]} x—y\n-1 {IDS[2]} x—y\n 0 {IDS[3]} x—y\n"
    r = jj.pull(FakeConn(later), dev(), str(save), jj.Done(tmp_path / "done.json"))
    assert sorted(r.copied) == [f"boot_003_{IDS[2][:8]}.journal.gz", f"boot_003_{IDS[2][:8]}.txt"]


def test_event_folder(tmp_path):
    jj.pull(FakeConn(), dev(), str(tmp_path), jj.Done(tmp_path / "d.json"), event="Midland")
    assert len(list((tmp_path / "Midland" / "journal").glob("*.journal.gz"))) == 2


def test_no_permission_or_no_persistent_journal(tmp_path):
    hint = "Hint: You are currently not seeing messages from other users and the system."
    r = jj.pull(FakeConn("", list_err=hint), dev(), str(tmp_path), jj.Done(tmp_path / "d.json"))
    assert r.copied == [] and "group adm" in r.note
    r = jj.pull(FakeConn(f" 0 {IDS[2]} x—y\n"), dev(), str(tmp_path), jj.Done(tmp_path / "d.json"))
    assert r.copied == [] and "setup_journal.sh" in r.note


def test_failed_export_keeps_nothing(tmp_path):
    with pytest.raises(jj.JournalError):
        jj.pull(FakeConn(export_rc=1), dev(), str(tmp_path), jj.Done(tmp_path / "d.json"))
    folder = tmp_path / "Jetson" / "journal"
    assert not list(folder.glob("*.part")) and not list(folder.glob("*.journal.gz"))


def test_stops_when_the_gate_closes(tmp_path):
    """The robot gets enabled during the copy: stop at once, no half-written file, nothing recorded."""
    state = {"ok": True}
    conn = FakeConn(on_chunk=lambda: state.update(ok=False))
    done = jj.Done(tmp_path / "d.json")
    r = jj.pull(conn, dev(), str(tmp_path), done, allowed=lambda: state["ok"])
    assert r.copied == []
    assert not list((tmp_path / "Jetson" / "journal").glob("*"))
    assert not done.copied("Jetson", IDS[1])
    # cancel (quitting) before starting: nothing copied
    ev = threading.Event()
    ev.set()
    assert jj.pull(FakeConn(), dev(), str(tmp_path), done, cancel=ev).copied == []


def test_only_the_newest_boots_on_the_first_sync(tmp_path):
    ids = [f"{i:02d}" + "e" * 30 for i in range(1, 31)]
    listing = "".join(f"{i - 31} {b} x—y\n" for i, b in enumerate(ids, start=1)) + f" 0 {'f' * 32} x—y\n"
    r = jj.pull(FakeConn(listing), dev(), str(tmp_path), jj.Done(tmp_path / "d.json"), max_boots=5)
    assert len(r.copied) == 10  # 5 boots x 2 files, the newest 5
    assert any(ids[-1][:8] in n for n in r.copied) and not any(ids[0][:8] in n for n in r.copied)


# ------------------------------------------------------------------ next to the match logs
def _log_with_boots(path, boot_ids):
    """A robot .wpilog where /HOTVision/status/boot_id took these values (HOTVision's dashed form)."""
    import struct

    def rec(eid, ts, payload):
        return bytes([0b0111_1111]) + struct.pack("<IIQ", eid, len(payload), ts) + payload

    def s(x):
        b = x.encode()
        return struct.pack("<I", len(b)) + b

    out = b"WPILOG" + struct.pack("<HI", 0x0100, 0)
    out += rec(0, 0, b"\x00" + struct.pack("<I", 1) + s("NT:/HOTVision/status/boot_id") + s("string") + s(""))
    for i, b in enumerate(boot_ids):
        dashed = f"{b[:8]}-{b[8:12]}-{b[12:16]}-{b[16:20]}-{b[20:]}"
        out += rec(1, (i + 1) * 1_000_000, dashed.encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out)
    return path


def test_norm_boot_id():
    assert jj.norm_boot_id("1B4E28BA-2FA1-11D2-883F-0016D3CCA427\n") == "1b4e28ba2fa111d2883f0016d3cca427"
    assert jj.norm_boot_id("") == "" and jj.norm_boot_id("not-a-boot") == ""


def test_boots_go_next_to_their_match_logs(tmp_path):
    save = tmp_path / "save"
    done = jj.Done(tmp_path / "done.json")
    jj.pull(FakeConn(), dev(), str(save), done)  # boots a (-2) and b (-1); c is current
    robot = save / "SystemCore" / "MIGA"
    q12 = _log_with_boots(robot / "Q12" / "FRC_20261210_184000_MIGA_Q12.wpilog", [IDS[0]])
    q13 = _log_with_boots(robot / "Q13" / "FRC_20261210_191000_MIGA_Q13.wpilog", [IDS[1], IDS[2]])
    q14 = _log_with_boots(robot / "Q14" / "FRC_20261210_193000_MIGA_Q14.wpilog", [])  # older HOTVision
    _log_with_boots(save / "SystemCore" / "2026-12-10" / "FRC_20261210_170000.wpilog", [IDS[0]])  # not a match

    cache = jj.LogBoots(tmp_path / "cache.json")
    placed = jj.place(str(save), "SystemCore", done, cache)
    assert {(p.boot_id, p.log.name) for p in placed} == {(IDS[0], q12.name), (IDS[1], q13.name)}
    assert sorted(f.name for f in (q12.parent / "jetson").iterdir()) == ["boot_001_aaaaaaaa.journal.gz", "boot_001_aaaaaaaa.txt"]
    assert sorted(f.name for f in (q13.parent / "jetson").iterdir()) == ["boot_002_bbbbbbbb.journal.gz", "boot_002_bbbbbbbb.txt"]
    assert not (q14.parent / "jetson").exists()
    assert not (save / "SystemCore" / "2026-12-10" / "jetson").exists()
    assert (save / "Jetson" / "journal" / "boot_001_aaaaaaaa.txt").exists()  # copied, not moved

    # nothing new: nothing copied, and the logs aren't read again (cache)
    assert jj.LogBoots(tmp_path / "cache.json").data[str(q13)]["boots"] == [IDS[1], IDS[2]]
    assert jj.place(str(save), "SystemCore", done, jj.LogBoots(tmp_path / "cache.json")) == []

    # the Jetson reboots: Q13's second boot is copied and joins it
    later = f"-2 {IDS[1]} x—y\n-1 {IDS[2]} x—y\n 0 {IDS[3]} x—y\n"
    jj.pull(FakeConn(later), dev(), str(save), done)
    placed = jj.place(str(save), "SystemCore", done, jj.LogBoots(tmp_path / "cache.json"))
    assert [(p.boot_id, p.log.name) for p in placed] == [(IDS[2], q13.name)]
    assert len(list((q13.parent / "jetson").iterdir())) == 4


def test_place_event_folder(tmp_path):
    done = jj.Done(tmp_path / "done.json")
    jj.pull(FakeConn(), dev(), str(tmp_path), done, event="Midland")
    log = _log_with_boots(tmp_path / "Midland" / "Q1" / "FRC_20261210_184000_MIGA_Q1.wpilog", [IDS[1]])
    placed = jj.place(str(tmp_path), "SystemCore", done, jj.LogBoots(tmp_path / "c.json"), event="Midland")
    assert [p.log for p in placed] == [log] and len(list((log.parent / "jetson").iterdir())) == 2
