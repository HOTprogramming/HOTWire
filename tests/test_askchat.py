"""Ask Chat requests (hotwire/askchat.py): build info, commit lookup, request folder, the commands
the /analyze-match skill runs, and the form on the Analysis tab. Synthetic logs, a temp git repo."""

from __future__ import annotations

import json
import os
import struct
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from hotwire import askchat as ac
from tests.test_energy import _wpilog, control_word
from tests.test_log_analysis import ds_log

SHA = "f08c5166e36d6c2f519e7ffd6c2b4ffbc966b521"


def _f64(v: float) -> bytes:
    return struct.pack("<d", v)


def match_log(path: Path, build: str | None = f"main {SHA}, built 2026-11-29 13:08:53 EST") -> Path:
    """Auto 2-17 s, teleop 20-30 s. Shooter at 80 rot/s, stalls to 0 with 60 A from 25 to 27 s
    (match time 0:23-0:25); the shooter state string goes SHOOTING -> JAMMED -> IDLE."""
    entries = [
        (1, "DS:controlWord", "struct:ControlWord"),
        (2, "HOT/Robot/BatteryVolts", "double"),
        (3, "HOT/Shooter/Flywheel/ShooterFlywheelVelocity", "double"),
        (4, "HOT/Shooter/Flywheel/ShooterFlywheelSupply Current", "double"),
        (5, "HOT/Shooter/State", "string"),
        (6, "HOT/Intake/Roller/IntakeRollerVelocity", "double"),
    ]
    if build is not None:
        entries.append((7, "HOT/Build/Version", "string"))
    recs = []
    for ts, en_, mode in ((0, False, 0), (2, True, 1), (17, False, 1), (20, True, 2), (30, False, 2)):
        recs.append((1, ts, control_word(en_, mode)))
    t = 0.0
    while t < 32.0:
        jam = 25 <= t < 27
        recs += [(2, t, _f64(11.0 if jam else 12.4)), (3, t, _f64(0.0 if jam else 80.0)),
                 (4, t, _f64(60.0 if jam else 12.0)), (6, t, _f64(30.0))]
        t = round(t + 0.02, 6)
    recs += [(5, 20, b"SHOOTING"), (5, 25, b"JAMMED"), (5, 27, b"IDLE"), (5, 27.02, b"IDLE")]
    if build is not None:
        recs.append((7, 0.5, build.encode()))
    path.write_bytes(_wpilog(entries, recs))
    return path


def match_folder(tmp_path: Path, **kw) -> Path:
    d = tmp_path / "save" / "SystemCore" / "MIGA" / "Q12"
    (d / "ds").mkdir(parents=True)
    log = match_log(d / "WPILIB_20261128_192647_MIGA_Q12.wpilog", **kw)
    ds_log(d / "ds" / "FIRST_DS_20261128_192650.wpilog")
    return log


def git_repo(path: Path) -> str:
    path.mkdir(parents=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def git(*a):
        return subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True, text=True, env=env).stdout

    git("init", "-q")
    (path / "Shooter.java").write_text("class Shooter { double LIMIT = 60; }\n")
    git("add", ".")
    git("commit", "-q", "-m", "shooter")
    return git("rev-parse", "HEAD").strip()


def make(tmp_path, log, **kw) -> Path:
    args = dict(problem="mechanism", phase="Teleop", when="0:24", part="Shooter",
                seen="The shooter stopped and made a grinding noise.", tried="Checked the belt.")
    args.update(kw)
    return ac.create(log, tmp_path / "requests", now=datetime(2026, 12, 13, 15, 4, 5), **args)


def run(capsys, *argv) -> str:
    ac.main(list(argv))
    return capsys.readouterr().out


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))


def test_parse_build():
    b = ac.parse_build(f"main {SHA}, built 2026-11-29 13:08:53 EST")
    assert (b.repo, b.branch, b.sha, b.dirty, b.built) == ("", "main", SHA, False, "2026-11-29 13:08:53 EST")
    b = ac.parse_build(f"2027_Biocore_Base feature/x {SHA[:10]} (uncommitted changes), built today")
    assert (b.repo, b.branch, b.sha, b.dirty) == ("2027_Biocore_Base", "feature/x", SHA[:10], True)
    assert ac.parse_build("not a build") is None and ac.parse_build("") is None


def test_times():
    assert ac.parse_time("1:45") == 105 and ac.parse_time("1:45.5") == 105.5 and ac.parse_time("90") == 90
    assert ac.parse_time("-0:05") == -5 and ac.parse_time("x") is None and ac.parse_time("") is None
    assert ac.fmt_time(105.25) == "1:45.25" and ac.near("battery 6.5 V at 0:23", 24) and not ac.near("at 1:23", 24)


def test_find_commit_in_any_repo(tmp_path):
    root = tmp_path / "code"
    sha = git_repo(root / "repos" / "2027_Biocore_Base")
    git_repo(root / "repos" / "Other")
    (root / "vision" / "HOTVision" / ".git").mkdir(parents=True)  # found by name
    repos = ac.git_repos(ac.code_roots(str(root)))
    assert {p.name for p in repos} == {"2027_Biocore_Base", "Other", "HOTVision"}
    assert ac.find_commit(repos, sha).name == "2027_Biocore_Base"
    assert ac.find_commit(repos, "0" * 40) is None
    assert ac.find_named(repos, "hotvision").name == "HOTVision"


def test_request_folder(tmp_path):
    root = tmp_path / "code"
    sha = git_repo(root / "2027_Biocore_Base")
    log = match_folder(tmp_path, build=f"main {sha}, built 2026-12-13 10:00:00 EST")
    folder = make(tmp_path, log, code_folders=str(root))
    assert folder.name == "20261213_150405_Q12_MIGA"
    for name in (ac.REQUEST_JSON, ac.REQUEST_MD, ac.ROBOT_COPY, ac.DS_COPY):
        assert (folder / name).is_file(), name
    r = ac.load(folder)
    assert r.build["sha"] == sha and r.robot_repo.endswith("2027_Biocore_Base")
    assert r.part == "Shooter" and r.when == "0:24" and r.findings
    md = (folder / ac.REQUEST_MD).read_text(encoding="utf-8")
    assert "A mechanism didn't work right" in md and "about 0:24 into the match" in md
    assert "(near the reported time)" in md  # the DS battery dip / link loss at 0:22-0:23


def test_request_copies_the_matchs_jetson_journal(tmp_path):
    log = match_folder(tmp_path)
    (log.parent / "jetson").mkdir()
    (log.parent / "jetson" / "boot_007_aaaaaaaa.txt").write_text("== kernel\nusb 1-2: USB disconnect\n")
    (log.parent / "jetson" / "boot_007_aaaaaaaa.journal.gz").write_bytes(b"x")  # big one: not copied
    folder = make(tmp_path, log)
    assert ac.load(folder).jetson_journal == ["jetson_boot_007_aaaaaaaa.txt"]
    assert "USB disconnect" in (folder / "jetson_boot_007_aaaaaaaa.txt").read_text()
    assert not list(folder.glob("*.journal.gz"))
    assert "jetson_boot_007_aaaaaaaa.txt" in (folder / ac.REQUEST_MD).read_text(encoding="utf-8")


def test_no_build_info(tmp_path):
    folder = make(tmp_path, match_folder(tmp_path, build=None))
    r = ac.load(folder)
    assert r.build == {} and "code that ran is unknown" in (folder / ac.REQUEST_MD).read_text(encoding="utf-8")


def test_commands(tmp_path, capsys):
    root = tmp_path / "code"
    sha = git_repo(root / "2027_Biocore_Base")
    log = match_folder(tmp_path, build=f"main {sha}, built x")
    folder = str(make(tmp_path, log, code_folders=str(root)))
    cf = ["--code-folders", str(root)]

    out = run(capsys, *cf, "show", folder)
    assert "Write the report to:" in out and "report.md" in out
    assert f"git -C \"{root / '2027_Biocore_Base'}\" show {sha[:12]}:<path/in/repo>" in out

    out = run(capsys, *cf, "topics", folder, "shooter")
    assert "/HOT/Shooter/Flywheel/ShooterFlywheelVelocity  [double]" in out and "IntakeRoller" not in out

    # default window: the reported time (0:24) +- 10 s; the jam is 0:23-0:25
    out = run(capsys, *cf, "signals", folder, "flywheel velocity", "/HOT/Shooter/State")
    assert "Window: 0:14.00 to 0:34.00" in out
    assert "### /HOT/Shooter/Flywheel/ShooterFlywheelVelocity" in out and "min 0  max 80" in out
    assert "bucketed" in out  # 50 Hz over 20 s > 120 points
    assert "0:23.00  JAMMED" in out and out.count("IDLE") == 1  # strings: changes only

    out = run(capsys, *cf, "signals", folder, "battery", "--from", "0:22.9", "--to", "0:23.1", "--points", "50")
    assert "0:22.90  12.4" in out and "0:23.00  11" in out and "bucketed" not in out

    out = run(capsys, *cf, "events", folder, "--from", "0:00", "--to", "0:30")
    assert "0:00.00  ENABLED (auto)" in out and "/HOT/Shooter/State = JAMMED" in out
    assert "ERROR x2: CAN frame not received | Check the wiring" in out  # from the DS log
    assert "Connection/HasTcpConn = 0" in out


def test_commit_not_on_this_laptop(tmp_path, capsys):
    log = match_folder(tmp_path)  # SHA isn't in any repo
    folder = str(make(tmp_path, log, code_folders=str(tmp_path / "nothing")))
    out = run(capsys, "--code-folders", str(tmp_path), "code", folder)
    assert "isn't in any repo" in out and "git fetch" in out


def test_entries_and_parts(tmp_path):
    log = match_log(tmp_path / "x.wpilog")
    ents = ac.entries(log)
    assert ents["/HOT/Shooter/State"] == "string" and ents["/DS:controlWord"] == "struct:ControlWord"
    assert ac.parts_in(list(ents)) == ["Intake", "Shooter"]


def test_vscode_uri():
    assert ac.claude_uri("/analyze-match 20261213_150405_Q12") == (
        "vscode://anthropic.claude-code/open?prompt=%2Fanalyze-match%2020261213_150405_Q12")


def test_skill_file():
    text = (Path(__file__).parents[1] / ".claude" / "skills" / "analyze-match" / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: analyze-match\n")
    for cmd in ("show", "topics", "signals", "events", "code"):
        assert f"hotwire.askchat {cmd}" in text


def test_ask_chat_form(tmp_path, monkeypatch):
    """The Analysis tab's Ask Chat form saves a request; the Chat report button finds report.md."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QMessageBox

    from hotwire import loganalysis as la
    from hotwire.settings import Settings
    from hotwire.ui import askchat_dialog as dlg
    from hotwire.ui.context import AppContext

    app = QApplication.instance() or QApplication([])
    log = match_folder(tmp_path)
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.system_server = False
    s.nt_port = 15881
    ctx = AppContext(s)
    saved = []
    monkeypatch.setattr(ac, "requests_dir", lambda save: tmp_path / "requests")
    monkeypatch.setattr(dlg, "show_saved", lambda parent, folder, *_: saved.append(folder))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    try:
        d = dlg.AskChatDialog(ctx, log, la.analyze_and_save(log))
        d.ask()
        assert "describe what you saw" in d.status.text()  # 'seen' is required
        d.seen.setPlainText("Shooter stopped")
        d.when.setText("abc")
        d.ask()
        assert "1:45" in d.status.text()
        d.when.setText("0:24")
        d.part.setCurrentText("Shooter")
        d.ask()
        for _ in range(200):
            app.processEvents()
            if saved:
                break
            import time

            time.sleep(0.02)
        assert saved and ac.load(saved[0]).seen == "Shooter stopped"
        b = dlg.ReportButton()
        monkeypatch.setattr(ac, "request_dirs", lambda save=None: [tmp_path / "requests"])
        b.update_for(log, s.save_folder)
        assert b.folder is None
        (saved[0] / ac.REPORT_MD).write_text("# Q12: belt slipped\n", encoding="utf-8")
        b.update_for(log, s.save_folder)
        assert b.folder == saved[0]
    finally:
        ctx.stop_nt()


def test_topic_names_mangled_by_git_bash():
    topics = ["/HOT/Shooter/State", "/HOT/Shooter/StateOld", "/Robot/intake/roller/amps"]
    assert ac.match_topics(topics, ["C:/Program Files/Git/HOT/Shooter/State"]) == ["/HOT/Shooter/State"]
    assert ac.match_topics(topics, ["HOT/Shooter/State"]) == ["/HOT/Shooter/State", "/HOT/Shooter/StateOld"]
    assert ac.match_topics(topics, ["intake AMPS"]) == ["/Robot/intake/roller/amps"]


def test_parts_from_epilogue_and_tables():
    topics = ["/Robot/intake/pivot/active", "/Robot/LoopMs/x", "/Drive/Pose", "/Drive/Velocity", "/Energy/Drive",
              "/HOT/Pit/Intake/PivotAmps", "/HOT/Build/Version", "/DS:controlWord", "/.schema/struct:Pose2d",
              "/DriverStation/OpMode", "/RobotManager/Wanted", "/systemTime"]
    assert ac.parts_in(topics) == ["Drive", "Intake", "RobotManager"]


def test_hotwire_repo_from_the_exe(tmp_path, monkeypatch):
    """In HOTWire.exe there's no checkout: the HOTWire repo (with the skill) is found under the code
    folders, also when a single robot repo was picked as the code folder."""
    import sys

    root = tmp_path / "HOT67"
    git_repo(root / "2027_Biocore")
    (root / "HOTWire" / ".git").mkdir(parents=True)
    (root / "HOTWire" / ".claude" / "skills" / "analyze-match").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert ac.hotwire_checkout() is None
    assert ac.hotwire_repo(str(root)) == root / "HOTWire"
    assert ac.hotwire_repo(str(root / "2027_Biocore")) == root / "HOTWire"  # next to the picked repo
    assert ac.hotwire_repo("") is None
