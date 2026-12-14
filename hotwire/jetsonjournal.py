"""The Jetson's system journal, one file per boot (UI-free).

HOTVision's `deploy/setup_journal.sh` keeps the journal across reboots (capped at 300 MB, a new
file every boot). HOTWire copies each **finished** boot it hasn't copied yet:

    <save>/<Jetson>/journal/boot_<nnn>_<id8>.journal.gz   journalctl -b <id> -o export, gzipped
                                                          (everything, exact per boot)
    <save>/<Jetson>/journal/boot_<nnn>_<id8>.txt           kernel + HOTVision lines, short-monotonic
                                                          (read it without journalctl)

The current boot is never copied: it's still being written (like a robot log in use). At an event
the robot is power-cycled for every match, so each match's boot is copied at the next sync after it.
<nnn> numbers the boots in the order they happened, because the Jetson's clock is wrong (no clock
battery); the Jetson's own times are in the .txt header. Read-only on the Jetson: nothing is ever
deleted there (journald caps itself). The SSH user must be in group `adm` or `systemd-journal`.

Each copied boot also goes next to its match log: <match folder>/jetson/boot_<nnn>_<id8>.{journal.gz,txt}.
The match comes from the robot log itself: HOTVision publishes the Jetson's boot id as
/HOTVision/status/boot_id (/proc/sys/kernel/random/boot_id, the same id journalctl uses, with
dashes), and DataLogManager records it. A match where the Jetson rebooted gets both boots. A log
without that topic (older HOTVision, or HOTVision never started) gets nothing. Local files only:
the boot ids found in each log are cached in <data dir>/journal_log_boots.json.

To read a .journal.gz on Linux: gunzip it, then `/lib/systemd/systemd-journal-remote -o x.journal
boot.export` and `journalctl --file x.journal`.
"""

from __future__ import annotations

import gzip
import json
import re
import shlex
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import os
import shutil

from hotwire import folders
from hotwire.settings import Device, data_dir

FOLDER = "journal"
MAX_BOOTS = 20  # look at the newest this many finished boots (the first sync can't pull a year)
LIST_CMD = "journalctl --list-boots --no-pager"
NO_ACCESS = re.compile(r"not seeing messages from other users|No journal files were (found|opened)", re.I)
BOOT_ID = re.compile(r"^[0-9a-f]{32}$")
BOOT_ID_TOPIC = "/HOTVision/status/boot_id"  # HOTVision's health/startup.py
MATCH_SUBFOLDER = "jetson"  # <match folder>/jetson/


class JournalError(Exception):
    pass


@dataclass
class Boot:
    idx: int  # journalctl's: 0 = this boot, -1 = the one before, ...
    boot_id: str
    span: str  # the Jetson's first and last entry times (its clock may be wrong)


def parse_boots(text: str) -> list[Boot]:
    """`journalctl --list-boots` (any systemd version: lines "IDX BOOTID first—last"), oldest first."""
    out = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 2 or not re.fullmatch(r"-?\d+", parts[0]) or not BOOT_ID.match(parts[1]):
            continue
        out.append(Boot(int(parts[0]), parts[1], parts[2].strip() if len(parts) > 2 else ""))
    return sorted(out, key=lambda b: b.idx)


def export_cmd(boot_id: str) -> str:
    assert BOOT_ID.match(boot_id)
    # pipefail: a journalctl failure must not look like a good (short) file
    return f"bash -o pipefail -c 'journalctl -b {boot_id} -o export --no-pager | gzip -c'"


def text_cmd(boot_id: str, service: str) -> str:
    assert BOOT_ID.match(boot_id)
    svc = shlex.quote(service)
    return (
        f"echo '== kernel'; journalctl -b {boot_id} -k -o short-monotonic --no-pager; "
        f"echo; echo '== {service}'; journalctl -b {boot_id} -u {svc} -o short-monotonic --no-pager"
    )


class Done:
    """Which boots were copied, per device: <data dir>/jetson_journal.json."""

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "jetson_journal.json")
        self._lock = threading.Lock()
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def dev(self, device: str) -> dict:
        return self.data.setdefault(device, {"next_seq": 1, "boots": {}})

    def copied(self, device: str, boot_id: str) -> bool:
        e = self.dev(device)["boots"].get(boot_id)
        return bool(e and e.get("files") and all(Path(f).exists() for f in e["files"]))

    def seq(self, device: str, boot_id: str) -> int:
        d = self.dev(device)
        e = d["boots"].setdefault(boot_id, {})
        if "seq" not in e:
            e["seq"] = d["next_seq"]
            d["next_seq"] += 1
        return e["seq"]

    def record(self, device: str, boot: Boot, files: list[Path]) -> None:
        e = self.dev(device)["boots"].setdefault(boot.boot_id, {})
        e.update(files=[str(f) for f in files], span=boot.span, time=datetime.now().isoformat(timespec="seconds"))
        self.save()

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            tmp.replace(self.path)


@dataclass
class PullResult:
    copied: list[str]  # file names written
    skipped_current: bool  # the current boot exists and was left for later
    note: str = ""  # why nothing could be copied (permissions, no persistent journal), else ""


def to_copy(boots: list[Boot], done: Done, device: str, max_boots: int = MAX_BOOTS) -> list[Boot]:
    """Finished boots not copied yet, among the newest max_boots; numbered in boot order (oldest first)."""
    finished = [b for b in boots if b.idx < 0][-max_boots:]
    todo = [b for b in finished if not done.copied(device, b.boot_id)]
    for b in todo:  # oldest first, so the numbers follow the boots
        done.seq(device, b.boot_id)
    return todo


def pull(
    conn,
    dev: Device,
    save_folder: str,
    done: Done,
    event: str = "",
    cancel: threading.Event | None = None,
    allowed: Callable[[], bool] = lambda: True,
    progress: Callable[[str, int], None] = lambda name, n: None,
    max_boots: int = MAX_BOOTS,
) -> PullResult:
    """Copies the finished boots not copied yet, newest first. conn: an open SSH connection with
    .run(cmd) and .run_to_file(cmd, path, cancel, progress). Stops (keeping what's done) when
    cancel is set or allowed() turns False (the field gate, re-checked between and during boots)."""
    cancel = cancel or threading.Event()
    rc, out, err = conn.run(LIST_CMD, timeout=30)
    boots = parse_boots(out)
    if NO_ACCESS.search(err) or (rc != 0 and not boots):
        return PullResult([], False, f"can't read the journal ({(err or out).strip()[:160]}); "
                          f"add {dev.user} to group adm or systemd-journal")
    current = any(b.idx == 0 for b in boots)
    if not any(b.idx < 0 for b in boots):
        note = "only the current boot is kept: run HOTVision's deploy/setup_journal.sh once" if current else ""
        return PullResult([], current, note)
    todo = to_copy(boots, done, dev.name, max_boots)
    done.save()
    folder = folders.base(save_folder, dev.name, event) / FOLDER
    copied: list[str] = []
    for b in reversed(todo):  # newest first: the last match matters most
        if cancel.is_set() or not allowed():
            break
        stem = f"boot_{done.seq(dev.name, b.boot_id):03d}_{b.boot_id[:8]}"
        folder.mkdir(parents=True, exist_ok=True)
        files = _copy_boot(conn, dev, b, folder, stem, cancel, allowed, progress)
        if files is None:
            break
        done.record(dev.name, b, files)
        copied += [f.name for f in files]
    return PullResult(copied, current)


def _copy_boot(conn, dev, b: Boot, folder: Path, stem: str, cancel, allowed, progress) -> list[Path] | None:
    """Both files of one boot, each through a .part file; None if stopped (nothing half-written kept)."""

    def watch(name):
        def cb(n):
            if not allowed():
                cancel.set()
            progress(name, n)

        return cb

    gz, txt = folder / f"{stem}.journal.gz", folder / f"{stem}.txt"
    parts = []
    try:
        part = gz.with_name(gz.name + ".part")
        parts.append(part)
        rc, err = conn.run_to_file(export_cmd(b.boot_id), part, cancel, watch(gz.name))
        if cancel.is_set():
            return None
        if rc != 0 or not _gzip_ok(part):
            raise JournalError(f"boot {b.boot_id[:8]}: journalctl export failed (rc={rc}) {err.strip()[:160]}")
        part.replace(gz)

        part = txt.with_name(txt.name + ".part")
        parts.append(part)
        header = (
            f"Jetson system journal, boot {b.boot_id}\n"
            f"Jetson clock (may be wrong): {b.span}\n"
            f"Copied by HOTWire {datetime.now():%Y-%m-%d %H:%M:%S} (laptop clock)\n"
            f"Times below: seconds since that boot.\n\n"
        )
        rc, err = conn.run_to_file(text_cmd(b.boot_id, dev.service), part, cancel, watch(txt.name), header=header)
        if cancel.is_set():
            return None
        if rc != 0:
            raise JournalError(f"boot {b.boot_id[:8]}: journalctl text failed (rc={rc}) {err.strip()[:160]}")
        part.replace(txt)
        return [gz, txt]
    finally:
        for p in parts:
            p.unlink(missing_ok=True)


def _gzip_ok(path: Path) -> bool:
    """The whole gzip stream reads back (a cut-off copy doesn't)."""
    try:
        with gzip.open(path, "rb") as f:
            while f.read(1 << 20):
                pass
        return path.stat().st_size > 0
    except (OSError, EOFError):
        return False


# ------------------------------------------------------------------ next to the match logs
def norm_boot_id(text: str) -> str:
    """'1b4e28ba-2fa1-11d2-883f-0016d3cca427' (/proc) -> journalctl's form; '' if not a boot id."""
    b = str(text).strip().lower().replace("-", "")
    return b if BOOT_ID.match(b) else ""


def log_boot_ids(log: str | Path) -> list[str]:
    """The Jetson boot ids a robot log saw, in order (two = the Jetson rebooted during it)."""
    from hotwire.pitcheck.wpilog import read_wpilog

    rec, _ = read_wpilog(log, wanted_topics=[BOOT_ID_TOPIC], string_topics=[BOOT_ID_TOPIC])
    out: list[str] = []
    for _, v in rec.get(BOOT_ID_TOPIC, []):
        b = norm_boot_id(v)
        if b and b not in out:
            out.append(b)
    return out


class LogBoots:
    """Cache of log_boot_ids per log (keyed by path, size and mtime): <data dir>/journal_log_boots.json."""

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "journal_log_boots.json")
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.changed = False

    def get(self, log: Path) -> list[str]:
        st = log.stat()
        key = f"{st.st_size}:{int(st.st_mtime)}"
        e = self.data.get(str(log))
        if e and e.get("key") == key:
            return e["boots"]
        try:
            boots = log_boot_ids(log)
        except (OSError, ValueError):
            boots = []
        self.data[str(log)] = {"key": key, "boots": boots}
        self.changed = True
        return boots

    def save(self) -> None:
        if self.changed:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            tmp.replace(self.path)
            self.changed = False


@dataclass
class Placed:
    boot_id: str
    log: Path
    files: list[Path]  # copies in <match folder>/jetson/


def copied_boots(done: Done) -> dict[str, list[Path]]:
    """boot id -> its files on the laptop, from every Jetson in Settings."""
    out: dict[str, list[Path]] = {}
    for dev in list(done.data.values()):
        for bid, e in list(dev.get("boots", {}).items()):
            files = [Path(f) for f in e.get("files") or []]
            if files and all(f.exists() for f in files):
                out[bid] = files
    return out


def place(
    save_folder: str | Path,
    device: str,
    done: Done,
    cache: LogBoots | None = None,
    event: str = "",
    max_logs: int = 60,
) -> list[Placed]:
    """Copies each copied Jetson boot into <match folder>/jetson/ of every FMS match log (of
    `device`, the robot) whose /HOTVision/status/boot_id is that boot. Copies, never moves; skips
    files already there. Looks at the newest max_logs match logs."""
    from hotwire import dslogs

    if not str(save_folder).strip():
        return []
    boots = copied_boots(done)
    base = folders.base(save_folder, device, event)
    if not boots or not base.is_dir():
        return []
    cache = cache or LogBoots()
    logs = [p for p in base.rglob("*.wpilog") if dslogs.MATCH_LOG_RE.match(p.name)]
    logs.sort(key=lambda p: dslogs.name_time(p.name) or datetime.min, reverse=True)
    out: list[Placed] = []
    try:
        for log in logs[:max_logs]:
            for bid in cache.get(log):
                if bid not in boots:
                    continue
                dest_dir = log.parent / MATCH_SUBFOLDER
                new = []
                for src in boots[bid]:
                    dest = dest_dir / src.name
                    if dest.exists() and dest.stat().st_size == src.stat().st_size:
                        continue
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    part = dest.with_name(dest.name + ".part")
                    shutil.copy2(src, part)
                    os.replace(part, dest)
                    new.append(dest)
                if new:
                    out.append(Placed(bid, log, new))
    finally:
        cache.save()
    return out
