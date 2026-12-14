"""Ask Chat (UI-free): a student's problem report for one match, saved as a request folder that
Claude Code works through with the /analyze-match skill (.claude/skills/analyze-match/SKILL.md).

HOTWire never calls Claude: a request is files on disk. A mentor opens it in Claude Code (VS Code)
on their own Claude plan, and the skill runs the commands below to read the logs. Local files only:
no robot connection, no gate.

Request folder: <requests dir>/<YYYYmmdd_HHMMSS>_<match>/
    request.json   the answers, the build the robot ran, paths, the offline findings
    request.md     the same, for people
    robot.wpilog   copy of the robot log, ds.wpilog copy of the Driver Station log (so the folder
                   can move to another laptop; logs over COPY_MAX_BYTES are only referenced)
    jetson_boot_<nnn>_<id8>.txt   the Jetson's journal (kernel + HOTVision) of the boot(s) during the
                   match, when HOTWire put it in <match folder>/jetson/ (jetsonjournal.place)
    report.md      written by Claude (the skill)
Requests dir: <HOTWire checkout>/analysis_requests (git-ignored) when HOTWire runs from the repo,
else <save folder>/AskChat.

Which code ran: robot code publishes its git build once at startup (gversion BuildConstants,
first.robot.Robot: Logging.live("Build/Version", ...)) as /HOT/Build/Version:
    "[<repo>] <branch> <sha>[ (uncommitted changes)], built <date>"
find_commit() looks for that commit in every git repo under the code folders (settings.code_folders,
or the folder around the HOTWire checkout), so the robot repo can change without a setting.

Commands (the skill runs them; times are m:ss from the first enable, like the Analysis tab):
    python -m hotwire.askchat list
    python -m hotwire.askchat show   <request|latest>
    python -m hotwire.askchat code   <request|latest>
    python -m hotwire.askchat topics <request|latest> [words...]
    python -m hotwire.askchat signals <request|latest> <topic or words> [...] [--from 1:30] [--to 2:00] [--points 120]
    python -m hotwire.askchat events <request|latest> [--from 1:30] [--to 2:00]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from hotwire import energy
from hotwire import loganalysis as la
from hotwire.nt4 import norm
from hotwire.pitcheck.wpilog import read_wpilog

REQUEST_JSON = "request.json"
REQUEST_MD = "request.md"
REPORT_MD = "report.md"
ROBOT_COPY = "robot.wpilog"
DS_COPY = "ds.wpilog"
COPY_MAX_BYTES = 400 * 1024 * 1024
BUILD_TOPIC = "/HOT/Build/Version"
NEAR_S = 15.0  # findings this close to the reported time come first
MAX_SIGNALS = 12
MAX_EVENTS = 250
NO_NUMBERS = ["/__no_numbers__"]  # read_wpilog: an empty list means "every numeric entry"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "build", "bin", "obj", ".gradle", "__pycache__", "dist"}

PROBLEMS = [
    ("stopped", "Robot stopped or died"),
    ("comms", "Lost connection (Driver Station / radio)"),
    ("power", "Brownout, battery or power"),
    ("auto", "Auto didn't run or did the wrong thing"),
    ("mechanism", "A mechanism didn't work right"),
    ("drive", "Driving felt wrong"),
    ("vision", "Camera or vision problem"),
    ("other", "Something else"),
]
PHASES = ["Don't know", "Before the match", "Auto", "Teleop", "Endgame", "After the match"]
# where the skill should look first, per problem kind (shown in request.md)
FOCUS = {
    "stopped": "robot code status, crashes, watchdog, brownout, DS link, enable/disable changes",
    "comms": "DS link (TCP, lost packets), radio, robot code restarts, CAN use",
    "power": "battery voltage dips, brownout, the biggest current draws at that moment",
    "auto": "the opmode chosen, enable times, the auto's commands and mechanism states",
    "mechanism": "that mechanism's motor currents, velocities, positions, faults and states, and its code",
    "drive": "drive motor currents and velocities, gyro/pose, CAN errors",
    "vision": "HOTVision camera topics, heartbeat, events, the Jetson",
    "other": "everything near the reported time",
}


# ------------------------------------------------------------------ build info
@dataclass
class Build:
    raw: str = ""
    repo: str = ""  # only when robot code puts it in the string
    branch: str = ""
    sha: str = ""
    dirty: bool = False
    built: str = ""


_BUILD_RE = re.compile(
    r"^(?:(?P<repo>\S+) )?(?P<branch>\S+) (?P<sha>[0-9a-fA-F]{7,40})(?P<dirty> \(uncommitted changes\))?"
    r"(?:, built (?P<built>.+))?$"
)


def parse_build(s: str) -> Build | None:
    m = _BUILD_RE.match((s or "").strip())
    if not m:
        return None
    return Build(
        raw=s.strip(),
        repo=m["repo"] or "",
        branch=m["branch"],
        sha=m["sha"].lower(),
        dirty=bool(m["dirty"]),
        built=(m["built"] or "").strip(),
    )


def read_build(log: str | Path) -> Build | None:
    rec, _ = read_wpilog(log, wanted_topics=NO_NUMBERS, string_topics=[BUILD_TOPIC])
    for _t, v in rec.get(norm(BUILD_TOPIC), []):
        b = parse_build(v)
        if b is not None:
            return b
    return None


# ------------------------------------------------------------------ code folders and git
def hotwire_checkout() -> Path | None:
    """The HOTWire git checkout this code runs from (None in the .exe)."""
    if getattr(sys, "frozen", False):
        return None
    root = Path(__file__).resolve().parents[1]
    return root if (root / ".git").exists() else None


def hotwire_repo(code_folders: str = "") -> Path | None:
    """A HOTWire checkout to run /analyze-match in: the one this code runs from, else (in the
    .exe) one under the code folders. The skill and its commands live in that repo."""
    co = hotwire_checkout()
    if co is not None:
        return co
    roots = code_roots(code_folders)
    repos = git_repos(roots)
    found = find_named(repos, "HOTWire")
    if found is None:
        # a robot repo picked directly as the code folder: look next to it too
        found = find_named(git_repos([r.parent for r in roots if (r / ".git").exists()], depth=1), "HOTWire")
    return found if found is not None and (found / ".claude" / "skills" / "analyze-match").is_dir() else None


def code_roots(setting: str = "") -> list[Path]:
    """Folders to look for git repos in: the setting (';'-separated), else the folder that holds
    the HOTWire checkout (C:\\Data\\HOT67 for C:\\Data\\HOT67\\HOTWire)."""
    listed = [Path(p.strip()) for p in setting.split(";") if p.strip()]
    if listed:
        return [p for p in listed if p.is_dir()]
    co = hotwire_checkout()
    return [co.parent] if co is not None else []


def git_repos(roots: list[Path], depth: int = 3, limit: int = 200) -> list[Path]:
    out: list[Path] = []

    def walk(d: Path, left: int):
        if len(out) >= limit:
            return
        if (d / ".git").exists():
            out.append(d)
            return  # no repos inside repos
        if left <= 0:
            return
        try:
            subs = sorted(p for p in d.iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))
        except OSError:
            return
        for p in subs:
            walk(p, left - 1)

    for r in roots:
        walk(r, depth)
    return list(dict.fromkeys(out))


def _git(repo: Path, *args: str, timeout: float = 10.0) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def has_commit(repo: Path, sha: str) -> bool:
    r = _git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    return r is not None and r.returncode == 0


def find_commit(repos: list[Path], sha: str, name_hint: str = "") -> Path | None:
    """The repo that has this commit; a repo named like the hint is tried first."""
    if not sha:
        return None
    hint = name_hint.lower()
    for repo in sorted(repos, key=lambda p: p.name.lower() != hint):
        if has_commit(repo, sha):
            return repo
    return None


def find_named(repos: list[Path], name: str) -> Path | None:
    """A repo whose folder or GitHub remote is called <name> (e.g. HOTVision)."""
    name = name.lower()
    for repo in repos:
        if repo.name.lower() == name:
            return repo
    for repo in repos:
        r = _git(repo, "remote", "get-url", "origin")
        if r is not None and r.returncode == 0 and r.stdout.strip().lower().removesuffix(".git").endswith("/" + name):
            return repo
    return None


def repo_head(repo: Path) -> str:
    r = _git(repo, "rev-parse", "HEAD")
    return r.stdout.strip() if r is not None and r.returncode == 0 else ""


# ------------------------------------------------------------------ requests
@dataclass
class Request:
    id: str
    created: str
    title: str  # "Q12 (MIGA) · 2026-03-14 10:02"
    log: str  # the original robot log
    ds_log: str  # "" = none
    robot_copy: str  # file name in the folder, "" = not copied (use log)
    ds_copy: str
    problem: str  # PROBLEMS key
    phase: str
    when: str  # "1:45" or ""
    part: str
    seen: str
    tried: str
    build: dict = field(default_factory=dict)  # asdict(Build) or {}
    robot_repo: str = ""  # where the commit was found when the request was made ("" = not found)
    hotvision_repo: str = ""
    enabled: str = ""
    findings: list[dict] = field(default_factory=list)
    hotwire_version: str = ""
    jetson_journal: list[str] = field(default_factory=list)  # file names in the folder


def requests_dir(save_folder: str | Path) -> Path:
    co = hotwire_checkout()
    return co / "analysis_requests" if co is not None else Path(save_folder) / "AskChat"


def request_dirs(save_folder: str | Path | None = None) -> list[Path]:
    """Every place requests may be: the checkout's folder and the save folder's AskChat."""
    out = []
    co = hotwire_checkout()
    if co is not None:
        out.append(co / "analysis_requests")
    if save_folder:
        out.append(Path(save_folder) / "AskChat")
    return list(dict.fromkeys(out))


def all_requests(save_folder: str | Path | None = None) -> list[Path]:
    """Request folders, newest first."""
    found = []
    for d in request_dirs(save_folder):
        if d.is_dir():
            found += [p for p in d.iterdir() if (p / REQUEST_JSON).is_file()]
    return sorted(found, key=lambda p: p.name, reverse=True)


def load(folder: str | Path) -> Request:
    d = json.loads((Path(folder) / REQUEST_JSON).read_text(encoding="utf-8"))
    return Request(**{k: v for k, v in d.items() if k in Request.__dataclass_fields__})


def requests_for_log(log: str | Path, save_folder: str | Path | None = None) -> list[Path]:
    log = str(Path(log))
    out = []
    for p in all_requests(save_folder):
        try:
            if str(Path(load(p).log)) == log:
                out.append(p)
        except (OSError, ValueError, TypeError):
            continue
    return out


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_")[:40] or "log"


def parse_time(s: str) -> float | None:
    """'1:45', '1:45.5', '105' or '-0:05' -> seconds; '' / bad -> None."""
    s = (s or "").strip()
    if not s:
        return None
    neg = s.startswith("-")
    s = s.lstrip("-")
    try:
        if ":" in s:
            m, sec = s.split(":", 1)
            v = int(m) * 60 + float(sec)
        else:
            v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def fmt_time(s: float) -> str:
    sign = "-" if s < 0 else ""
    s = abs(s)
    return f"{sign}{int(s // 60)}:{s % 60:05.2f}"


_TIME_IN_TEXT = re.compile(r"\b(\d{1,2}):(\d\d)\b")


def near(text: str, t: float, window: float = NEAR_S) -> bool:
    return any(abs(int(m) * 60 + int(s) - t) <= window for m, s in _TIME_IN_TEXT.findall(text))


def create(
    log: str | Path,
    out_dir: str | Path,
    problem: str,
    phase: str,
    when: str,
    part: str,
    seen: str,
    tried: str,
    code_folders: str = "",
    analysis: la.Analysis | None = None,
    now: datetime | None = None,
) -> Path:
    """Make a request folder for one match log. Reads the logs (about 15 s for a match when
    the offline analysis isn't saved yet): run it in a Job."""
    from hotwire import __version__

    log = Path(log)
    a = analysis or la.analyze_and_save(log)
    ds = Path(a.ds_log) if a.ds_log else None
    now = now or datetime.now()
    match = la.title_for(log).split(" · ")[0] if " · " in la.title_for(log) else "practice"
    rid = f"{now:%Y%m%d_%H%M%S}_{_safe(match)}"
    folder = Path(out_dir) / rid
    folder.mkdir(parents=True, exist_ok=False)

    def copy(src: Path | None, name: str) -> str:
        if src is None or not src.is_file() or src.stat().st_size > COPY_MAX_BYTES:
            return ""
        shutil.copy2(src, folder / name)
        return name

    build = read_build(log)
    repos = git_repos(code_roots(code_folders))
    robot_repo = find_commit(repos, build.sha, build.repo) if build else None
    hv = find_named(repos, "HOTVision")
    req = Request(
        id=rid,
        created=now.strftime("%Y-%m-%d %H:%M:%S"),
        title=a.title,
        log=str(log),
        ds_log=str(ds) if ds else "",
        robot_copy=copy(log, ROBOT_COPY),
        ds_copy=copy(ds, DS_COPY),
        problem=problem,
        phase=phase,
        when=when.strip(),
        part=part.strip(),
        seen=seen.strip(),
        tried=tried.strip(),
        build=asdict(build) if build else {},
        robot_repo=str(robot_repo or ""),
        hotvision_repo=str(hv or ""),
        enabled=a.enabled,
        findings=[asdict(f) for f in a.findings],
        hotwire_version=__version__,
        jetson_journal=[copy(t, f"jetson_{t.name}") for t in sorted((log.parent / "jetson").glob("boot_*.txt"))],
    )
    (folder / REQUEST_JSON).write_text(json.dumps(asdict(req), indent=1), encoding="utf-8")
    (folder / REQUEST_MD).write_text(request_text(req), encoding="utf-8")
    return folder


def problem_label(key: str) -> str:
    return dict(PROBLEMS).get(key, key)


def request_text(r: Request) -> str:
    t = parse_time(r.when)
    lines = [
        f"# Ask Chat: {r.title}",
        "",
        f"- Request: {r.id} (made {r.created}, HOTWire {r.hotwire_version})",
        f"- Robot log: {r.log}" + (f" (copy: {r.robot_copy})" if r.robot_copy else ""),
        f"- Driver Station log: {r.ds_log or 'none'}" + (f" (copy: {r.ds_copy})" if r.ds_copy else ""),
        f"- Robot enabled: {r.enabled}",
        f"- Jetson journal (kernel + HOTVision, times = seconds since the Jetson booted): "
        + (", ".join(j for j in r.jetson_journal if j) or "none"),
        "",
        "## What the students reported",
        "",
        f"- What went wrong: {problem_label(r.problem)}",
        f"- When: {r.phase}" + (f", about {r.when} into the match" if r.when else ""),
        f"- Which part: {r.part or 'not sure'}",
        f"- What they saw: {r.seen or '-'}",
        f"- Already checked / tried: {r.tried or '-'}",
        f"- Look first at: {FOCUS.get(r.problem, FOCUS['other'])}",
        "",
        "## Code that ran",
        "",
    ]
    b = r.build
    if b:
        lines.append(f"- Build: {b.get('raw', '')}")
        if b.get("dirty"):
            lines.append("- WARNING: the robot ran UNCOMMITTED changes; the commit is only the closest code.")
        lines.append(f"- Robot repo with that commit: {r.robot_repo or 'not found on the laptop that made the request'}")
    else:
        lines.append(f"- The log has no {BUILD_TOPIC}: the code that ran is unknown (the working copy may differ).")
    lines.append(f"- HOTVision repo: {r.hotvision_repo or 'not found'}")
    lines += ["", "## Offline findings (times are m:ss from the first enable)", ""]
    fs = sorted(r.findings, key=lambda f: (not (t is not None and near(" ".join(f.get("details", [])), t)),
                                           la.ORDER.get(f.get("status", ""), 9)))
    for f in fs:
        tag = "  (near the reported time)" if t is not None and near(" ".join(f.get("details", [])), t) else ""
        lines.append(f"- {f.get('status', '').upper()} {f.get('check', '')}: {f.get('summary', '')}{tag}")
        lines += [f"  - {d}" for d in f.get("details", [])]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ reading the logs
def resolve(arg: str, save_folder: str | Path | None = None) -> Path:
    """A request folder from 'latest', an id, or a path."""
    if arg in ("", "latest"):
        found = all_requests(save_folder)
        if not found:
            raise SystemExit("No Ask Chat requests yet. Click 'Ask Chat' on HOTWire's Analysis tab first.")
        return found[0]
    p = Path(arg)
    if (p / REQUEST_JSON).is_file():
        return p
    if p.is_file() and p.name == REQUEST_JSON:
        return p.parent
    for q in all_requests(save_folder):
        if q.name == arg or q.name.startswith(arg):
            return q
    raise SystemExit(f"No request '{arg}'. Run: python -m hotwire.askchat list")


def logs_of(folder: Path, r: Request) -> tuple[Path, Path | None]:
    robot = folder / r.robot_copy if r.robot_copy else Path(r.log)
    ds = folder / r.ds_copy if r.ds_copy else (Path(r.ds_log) if r.ds_log else None)
    if not robot.is_file():
        raise SystemExit(f"The robot log isn't here: {robot}")
    return robot, ds if ds is not None and ds.is_file() else None


def entries(path: str | Path) -> dict[str, str]:
    """{topic: type} for every entry in a .wpilog (control records only)."""
    import struct

    data = Path(path).read_bytes()
    if data[:6] != b"WPILOG":
        raise ValueError("not a .wpilog file")
    (extra,) = struct.unpack_from("<I", data, 8)
    pos, n = 12 + extra, len(data)
    out: dict[str, str] = {}
    while pos < n:
        bits = data[pos]
        id_len, size_len, ts_len = (bits & 3) + 1, ((bits >> 2) & 3) + 1, ((bits >> 4) & 7) + 1
        p = pos + 1
        eid = int.from_bytes(data[p : p + id_len], "little")
        p += id_len
        size = int.from_bytes(data[p : p + size_len], "little")
        p += size_len + ts_len
        if eid == 0 and p < n and data[p] == 0 and size >= 9:
            try:
                q = p + 5
                (ln,) = struct.unpack_from("<I", data, q)
                name = data[q + 4 : q + 4 + ln].decode("utf-8", "replace")
                q += 4 + ln
                (ln,) = struct.unpack_from("<I", data, q)
                typ = data[q + 4 : q + 4 + ln].decode("utf-8", "replace")
                out[norm(name[3:]) if name.startswith("NT:") else norm(name)] = typ
            except struct.error:
                break
        pos = p + size
    return out


NOT_PARTS = {"driverstation", "energy", "epilogue", "ntconnection", "messages", "systemtime", ".schema",
             "build", "robot", "can", "pit", "hot", "loopms"}
CONTAINERS = {"HOT", "Robot"}  # /HOT/<part>/..., /Robot/<part>/... (Epilogue @Logged fields)


def parts_in(topics: list[str]) -> list[str]:
    """Subsystem-ish names for the form: tables with children, e.g. /Drive/..., /Vision/...,
    /HOT/<X>/... and Epilogue's /Robot/intake/... ("Intake")."""
    out: dict[str, str] = {}
    for t in topics:
        bits = t.strip("/").split("/")
        if ":" in bits[0] or len(bits) < 2:
            continue
        name = bits[1] if bits[0] in CONTAINERS and len(bits) >= 3 else (bits[0] if bits[0] not in CONTAINERS else "")
        if name and name.lower() not in NOT_PARTS:
            out.setdefault(name.lower(), name[0].upper() + name[1:])
    return sorted(out.values(), key=str.lower)


class MatchClock:
    """Match time (s from the first enable) <-> log time, for one log."""

    def __init__(self, spans, t_start: float):
        self.t0 = spans[0][0] if spans else t_start
        self.spans = spans
        self.from_enable = bool(spans)

    def m(self, t: float) -> float:
        return t - self.t0

    def log_t(self, m: float) -> float:
        return m + self.t0

    def label(self, t: float) -> str:
        s = fmt_time(self.m(t))
        if self.spans and not any(a <= t <= b for a, b, _ in self.spans):
            s += " (disabled)"
        return s


def robot_clock(robot: Path) -> MatchClock:
    rec, _ = read_wpilog(robot, wanted_topics=NO_NUMBERS, raw_topics=[energy.CONTROL_WORD])
    cw = rec.get(energy.CONTROL_WORD, [])
    t_end = cw[-1][0] if cw else 0.0
    return MatchClock(energy.enabled_spans(cw, t_end), cw[0][0] if cw else 0.0)


def ds_clock(ds: Path) -> MatchClock:
    rec, _ = read_wpilog(ds, wanted_topics=NO_NUMBERS, raw_topics=[la.DS_CONTROL])
    c = rec.get(la.DS_CONTROL, [])
    return MatchClock(la.ds_enabled_spans(c), c[0][0] if c else 0.0)


def match_topics(all_topics: list[str], wanted: list[str]) -> list[str]:
    """Exact topic names, or words that must all appear (any order, any case) in the topic."""
    out: list[str] = []
    for w in wanted:
        if re.match(r"^[A-Za-z]:[/\\]", w):  # Git Bash turned "/HOT/x" into "C:/Program Files/Git/HOT/x"
            ends = [t for t in all_topics if w.replace("\\", "/").endswith(t)]
            if ends:
                out.append(max(ends, key=len))
                continue
        if w.startswith("/") and w in all_topics:
            out.append(w)
            continue
        words = w.lower().split()
        out += [t for t in all_topics if all(x in t.lower() for x in words)]
    return list(dict.fromkeys(out))


def _window(args, r: Request, default_span: float = 10.0) -> tuple[float | None, float | None]:
    a, b = parse_time(args.start), parse_time(args.end)
    if a is None and b is None:
        t = parse_time(r.when)
        if t is not None:
            return t - default_span, t + default_span
    return a, b


# ------------------------------------------------------------------ commands
def cmd_list(args) -> None:
    found = all_requests(args.save)
    if not found:
        print("No Ask Chat requests yet.")
        return
    for p in found:
        try:
            r = load(p)
        except (OSError, ValueError, TypeError) as e:
            print(f"{p}  (can't read: {e})")
            continue
        done = "report written" if (p / REPORT_MD).exists() else "no report yet"
        print(f"{r.id}  {r.title}  {problem_label(r.problem)}  [{done}]\n    {p}")


def cmd_show(args) -> None:
    folder = resolve(args.request, args.save)
    r = load(folder)
    print(f"Request folder: {folder}")
    print(f"Write the report to: {folder / REPORT_MD}\n")
    print(request_text(r))
    cmd_code(args, folder=folder, r=r)


def cmd_code(args, folder: Path | None = None, r: Request | None = None) -> None:
    folder = folder or resolve(args.request, args.save)
    r = r or load(folder)
    repos = git_repos(code_roots(args.code_folders))
    b = parse_build(r.build.get("raw", "")) if r.build else None
    print("## Reading the code")
    if b is None:
        print(f"No build info in the log ({BUILD_TOPIC}). Ask which robot repo and branch ran; "
              "read its working copy and say in the report that the code may have changed since the match.")
    else:
        repo = find_commit(repos, b.sha, b.repo)
        print(f"Robot code: branch {b.branch}, commit {b.sha}" + (" + UNCOMMITTED changes" if b.dirty else "")
              + (f", built {b.built}" if b.built else ""))
        if repo is None:
            print(f"That commit isn't in any repo under {', '.join(map(str, code_roots(args.code_folders))) or '(no code folders)'}.\n"
                  "Pull the robot repo (git fetch) or add its folder to Settings > Code folders, then run this again.")
        else:
            head = repo_head(repo)
            print(f"Repo: {repo}" + ("  (working copy is at that commit)" if head.startswith(b.sha) else
                                     f"  (working copy is at {head[:10]}: read the match's code with git, not the files)"))
            print("Read-only git commands for the code as it was in the match:")
            print(f"  git -C \"{repo}\" ls-tree -r --name-only {b.sha[:12]}")
            print(f"  git -C \"{repo}\" show {b.sha[:12]}:<path/in/repo>")
            print(f"  git -C \"{repo}\" grep -n \"<pattern>\" {b.sha[:12]}")
            print(f"  git -C \"{repo}\" log --oneline -10 {b.sha[:12]}")
    hv = find_named(repos, "HOTVision")
    if hv is not None:
        print(f"HOTVision (vision code on the Jetson): {hv} (its working copy; the Jetson's version isn't in the log)")


def cmd_topics(args) -> None:
    folder = resolve(args.request, args.save)
    r = load(folder)
    robot, ds = logs_of(folder, r)
    for name, path in (("Robot log", robot), ("Driver Station log", ds)):
        if path is None:
            continue
        ents = entries(path)
        shown = match_topics(sorted(ents), [" ".join(args.words)]) if args.words else sorted(ents)
        print(f"## {name}: {path.name} ({len(shown)} of {len(ents)} entries)")
        for t in shown[: args.limit]:
            print(f"{t}  [{ents[t]}]")
        if len(shown) > args.limit:
            print(f"... {len(shown) - args.limit} more: add words to narrow it down")


def _series_lines(name: str, typ: str, series, clock: MatchClock, a, b, points: int) -> list[str]:
    lo = clock.log_t(a) if a is not None else float("-inf")
    hi = clock.log_t(b) if b is not None else float("inf")
    before = [p for p in series if p[0] < lo]
    inside = [p for p in series if lo <= p[0] <= hi]
    if before:
        inside = [(lo if lo != float("-inf") else before[-1][0], before[-1][1])] + inside  # value held at the start
    head = f"### {name}  [{typ}, {len(inside)} samples]"
    if not inside:
        return [head, "  (no samples in this window)"]
    out = [head]
    nums = [v for _, v in inside if isinstance(v, float)]
    if nums:
        out.append(f"  min {min(nums):.4g}  max {max(nums):.4g}  mean {sum(nums) / len(nums):.4g}")
    if not nums or len(inside) <= points:
        last = object()
        for t, v in inside:
            if not nums and v == last:
                continue
            last = v
            out.append(f"  {clock.label(t)}  {v if not isinstance(v, float) else f'{v:.4g}'}")
        return out
    t_a, t_b = inside[0][0], inside[-1][0]
    step = (t_b - t_a) / points or 1.0
    out.append(f"  (bucketed: {points} buckets of {step:.2f} s, min / max / last)")
    i = 0
    for k in range(points):
        end = t_a + (k + 1) * step
        bucket = []
        while i < len(inside) and (inside[i][0] <= end or k == points - 1):
            bucket.append(inside[i][1])
            i += 1
        if bucket:
            out.append(f"  {clock.label(t_a + k * step)}  {min(bucket):.4g} / {max(bucket):.4g} / {bucket[-1]:.4g}")
    return out


def cmd_signals(args) -> None:
    folder = resolve(args.request, args.save)
    r = load(folder)
    robot, ds = logs_of(folder, r)
    a, b = _window(args, r)
    print(f"Window: {fmt_time(a) if a is not None else 'start'} to {fmt_time(b) if b is not None else 'end'} "
          "(m:ss from the first enable)")
    shown = 0
    for name, path, clock_of in (("Robot log", robot, robot_clock), ("Driver Station log", ds, ds_clock)):
        if path is None:
            continue
        ents = entries(path)
        topics = match_topics(sorted(ents), args.topics)
        readable = [t for t in topics if ents[t] in ("double", "float", "int64", "boolean", "string")]
        other = [t for t in topics if t not in readable]
        if other:
            print(f"({name}: skipped {len(other)} entries of other types, e.g. {other[0]} [{ents[other[0]]}])")
        if not readable:
            continue
        shown += len(readable)
        if len(readable) > MAX_SIGNALS:
            print(f"({len(readable)} topics match in the {name.lower()}; showing the first {MAX_SIGNALS}: use more exact names)")
            readable = readable[:MAX_SIGNALS]
        clock = clock_of(path)
        strings = [t for t in readable if ents[t] == "string"]
        rec, _ = read_wpilog(path, wanted_topics=[t for t in readable if t not in strings] or NO_NUMBERS, string_topics=strings)
        print(f"\n## {name}: {path.name}")
        for t in readable:
            print("\n".join(_series_lines(t, ents[t], rec.get(t, []), clock, a, b, args.points)))
    if not shown:
        print(f"No numeric, boolean or string entries match {args.topics}. "
              "Find the names with: python -m hotwire.askchat topics <request> <words>")


def cmd_events(args) -> None:
    folder = resolve(args.request, args.save)
    r = load(folder)
    robot, ds = logs_of(folder, r)
    a, b = _window(args, r, default_span=30.0)

    def inside(clock: MatchClock, t: float) -> bool:
        m = clock.m(t)
        return (a is None or m >= a) and (b is None or m <= b)

    lines: list[tuple[str, float, str]] = []
    clock = robot_clock(robot)
    for s, e, mode in clock.spans:
        for t, what in ((s, f"ENABLED ({mode})"), (e, "disabled")):
            if inside(clock, t):
                lines.append(("robot", t, what))
    ents = entries(robot)
    strings = [t for t, typ in ents.items() if typ == "string" and t != norm(BUILD_TOPIC)]
    rec, _ = read_wpilog(robot, wanted_topics=NO_NUMBERS, string_topics=strings)
    for topic, series in rec.items():
        last = None
        for t, v in series:
            if v != last and inside(clock, t):
                lines.append(("robot", t, f"{topic} = {la._one_line(v, 160)}"))
            last = v
    out = [f"## Robot log ({robot.name}): enable changes and string values that changed"]
    out += [f"{clock.label(t)}  {w}" for _, t, w in sorted(lines, key=lambda x: x[1])]
    if ds is not None:
        dc = ds_clock(ds)
        drec, _ = read_wpilog(ds, wanted_topics=[la.DS_TCP, la.DS_USER_CODE, la.DS_WATCHDOG, la.DS_NOT_UPDATING],
                              string_prefixes=[la.DS_ALERTS], raw_topics=[la.DS_ERRORS, la.DS_CRASH])
        dl: list[tuple[float, str]] = []
        for t, raw in drec.get(la.DS_ERRORS, []):
            if inside(dc, t):
                is_err, text, n = la.decode_error_info(raw)
                dl.append((t, f"{'ERROR' if is_err else 'warning'}{f' x{n}' if n > 1 else ''}: {la._one_line(text, 200)}"))
        for t, raw in drec.get(la.DS_CRASH, []):
            if inside(dc, t):
                dl.append((t, f"CRASH: {la._one_line(la.decode_crash(raw), 300)}"))
        for topic in (la.DS_TCP, la.DS_USER_CODE, la.DS_WATCHDOG, la.DS_NOT_UPDATING):
            last = None
            for t, v in drec.get(topic, []):
                if v != last and inside(dc, t):
                    dl.append((t, f"{topic.removeprefix(la.DS)} = {v:g}"))
                last = v
        for topic, series in drec.items():
            if topic.startswith(la.DS_ALERTS):
                last = None
                for t, v in series:
                    if v != last and inside(dc, t) and isinstance(v, str):
                        dl.append((t, f"alert {topic.removeprefix(la.DS_ALERTS)}: {la._one_line(v, 160)}"))
                    last = v
        out.append(f"\n## Driver Station log ({ds.name}): errors, crashes, link and code status, alerts")
        out += [f"{dc.label(t)}  {w}" for t, w in sorted(dl)]
    shown = out[: MAX_EVENTS + 2]
    print("\n".join(shown))
    if len(out) > len(shown):
        print(f"... {len(out) - len(shown)} more lines: use --from / --to for a shorter window")


def main(argv: list[str] | None = None) -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    from hotwire.settings import Settings

    s = Settings.load()
    ap = argparse.ArgumentParser(prog="python -m hotwire.askchat", description="Ask Chat requests (for Claude Code's /analyze-match)")
    ap.add_argument("--save", default=s.save_folder, help=argparse.SUPPRESS)
    ap.add_argument("--code-folders", default=s.code_folders, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="the requests, newest first")
    for name, h in (("show", "the request, findings and code to read"), ("code", "which repo and commit ran")):
        p = sub.add_parser(name, help=h)
        p.add_argument("request", nargs="?", default="latest")
    p = sub.add_parser("topics", help="entries in the logs, filtered by words")
    p.add_argument("request")
    p.add_argument("words", nargs="*")
    p.add_argument("--limit", type=int, default=150)
    p = sub.add_parser("signals", help="values over a time window")
    p.add_argument("request")
    p.add_argument("topics", nargs="+", help="exact topic names, or words that must all appear")
    p.add_argument("--from", dest="start", default="")
    p.add_argument("--to", dest="end", default="")
    p.add_argument("--points", type=int, default=120)
    p = sub.add_parser("events", help="enable changes, state strings, DS errors and alerts")
    p.add_argument("request")
    p.add_argument("--from", dest="start", default="")
    p.add_argument("--to", dest="end", default="")
    args = ap.parse_args(argv)
    {"list": cmd_list, "show": cmd_show, "code": cmd_code, "topics": cmd_topics, "signals": cmd_signals,
     "events": cmd_events}[args.cmd](args)


# ------------------------------------------------------------------ VS Code
def find_vscode() -> Path | None:
    """code.cmd: on PATH, else the newest WPILib VS Code, else a normal install."""
    w = shutil.which("code")
    if w:
        return Path(w)
    cands = sorted(Path(r"C:\Users\Public\wpilib").glob("*/vscode/bin/code.cmd"), reverse=True)
    cands += [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Microsoft VS Code/bin/code.cmd",
              Path(r"C:\Program Files\Microsoft VS Code\bin\code.cmd")]
    return next((p for p in cands if p.is_file()), None)


def _code_exe(code_cmd: Path) -> tuple[Path, Path] | None:
    """(Code.exe, cli.js) from code.cmd, so no cmd.exe has to parse a URL with '%' in it."""
    try:
        text = code_cmd.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'"%~dp0\.\.\\([^"]*?cli\.js)"', text)
    exe = code_cmd.parent.parent / "Code.exe"
    if not m or not exe.is_file():
        return None
    cli = code_cmd.parent.parent / m.group(1)
    return (exe, cli) if cli.is_file() else None


def claude_uri(prompt: str) -> str:
    from urllib.parse import quote

    return "vscode://anthropic.claude-code/open?prompt=" + quote(prompt, safe="")


def open_in_vscode(folder: Path, prompt: str) -> str:
    """Opens <folder> in VS Code and a Claude Code tab with <prompt> typed in (not sent).
    Returns "" or why it couldn't."""
    code = find_vscode()
    if code is None:
        return "VS Code wasn't found"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    direct = _code_exe(code)
    try:
        if direct is not None:
            exe, cli = direct
            env = dict(os.environ, ELECTRON_RUN_AS_NODE="1")
            env.pop("VSCODE_DEV", None)
            subprocess.Popen([str(exe), str(cli), str(folder)], env=env, creationflags=flags)
            subprocess.Popen([str(exe), str(cli), "--open-url", claude_uri(prompt)], env=env, creationflags=flags)
        else:
            subprocess.Popen([str(code), str(folder)], creationflags=flags)
            return "VS Code opened, but the Claude tab couldn't be opened for you: paste the command"
    except OSError as e:
        return f"Couldn't start VS Code: {e}"
    return ""


if __name__ == "__main__":
    main()
