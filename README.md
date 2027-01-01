# HOTWire

Pit laptop tool for FRC Team 67. Plug into the robot and HOTWire:

- **Pit Test**: records robot signals while the robot runs its pit test and grades each step from a YAML checks file (current, charge, speed, position). Also checks cameras, the Jetson, motor faults (CTRE alerts) and CAN buses. **More → Learn limits from this run** suggests limits from a good robot; **More** also has Analyze a log file and the checks file (choose, edit, reload).
- **Pre-match**: on the Driver Station laptop, green / red tiles for robot code, Driver Station, the selected opmode (the teleop opmode in Settings → Pre-match → Teleop opmode, red if another one or a test opmode is selected, also while the DS is in Auto: it reads the Driver Station's saved choice on this laptop; with the right teleop and an auto selected it's yellow), battery, motors and encoders (CTRE alerts), CAN, SystemCore, joysticks, Jetson and each camera, plus live views of up to 4 cameras. Each camera listed in Settings → Pre-match → Cameras (default FRONT, LEFT, BACK_LEFT, BACK_RIGHT) has a fixed spot that shows *not seen yet* (HOTVision not reachable) or *missing* until it streams; both block READY. Works with the FMS attached (read-only; the streams count against the field bandwidth) and stops by itself when the match starts. Click the big green READY box to close HOTWire. Settings: joysticks needed, minimum battery, cameras to check.
- **Logs**: **Check robot** lists the robot's files, **Download selected** (or Auto mode) downloads the robot's `.wpilog` / `.hoot` logs, checks each copy against the robot's SHA-256, then deletes it from the robot. Match logs go to `<save>/<device>/<EVENT>/<MATCH>/` with their `.hoot`, Driver Station log and the last pit test. In Auto mode it also copies the Jetson's system journal, one file per finished boot (`<save>/Jetson/journal/`; needs HOTVision's `deploy/setup_journal.sh` once), and puts a copy of each boot in the folder of the match it ran during (`<MATCH>/jetson/`, matched by the Jetson boot id HOTVision publishes, so it shows up there once the robot has been power-cycled after the match). Ask Chat requests include it. **More** copies the Driver Station logs or the Jetson journal right away and deletes files from the robot. Tick **Event folder** at a competition to save everything under `<save>/<event>/`.
- **Analysis**: two sub-tabs for the same log. **Problems**: what went wrong in a match, from the saved robot log and the Driver Station log next to it: battery, radio link, robot code, errors, CAN use, alerts, each camera, Jetson / HOTVision. PASS / WARN / FAIL per check with match times; the report is saved next to the log (`<log>.analysis.txt`). Shows the newest log, or **List another folder…** / **Open log…**. **Ask Chat…** lets students describe the problem; see [Ask Chat](#ask-chat). **Energy**: battery energy per subsystem in a match, from the robot's `Energy/*` meters.
- **Signals**: live plots of robot NetworkTables, or a `.wpilog` / recording file.
- **Jetson**: health, HOTVision heartbeat, snapshots.
- **Cameras**: HOTVision streams with picture checks, and, behind **Settings & tuning ▸**, camera settings and tuning (one spot or several spots on the field) with Keep / Undo and backups.
- **Header**: robot state (hover for the NetworkTables connection), battery, motor faults, SystemCore status (works without robot code). **Activity log** shows or hides the log at the bottom; SSH errors there are in plain words (the full error is in the log file).

Tabs in the order a match day uses them: before the match (Pit Test, Pre-match), after it (Logs, Analysis), tools (Signals, Jetson, Cameras: camera tuning is once per event), then Settings (sections: Saving logs, Pit test, Pre-match, Ask Chat, Robot connection, Advanced).

## Field safety

| Robot state | HOTWire |
|---|---|
| FMS attached | Nothing but reading the robot state, except the Pre-match tab (read-only NT and camera streams until the match starts) |
| Enabled | No downloads or deletes |
| Unknown | Auto waits; manual actions ask "are you in the pits?" |

Robot files are deleted only after a verified copy, and the file being written is never touched. HOTWire never publishes to NetworkTables and leaves nothing running on the robot when it closes. The only exception is camera tuning: the old settings are kept on the laptop and put back on Undo, quit, or the next connection after a crash.

## Install (Windows)

Download `HOTWire.exe` from [Releases](https://github.com/HOTprogramming/HOTWire/releases) and run it (**More info → Run anyway**). If **Smart App Control** blocks it, install from source:

1. Install Python 3.13 from python.org.
2. Clone this repo and double-click `install.bat`.
3. Start HOTWire from the Start menu.

## First-time setup

1. **Settings → Save logs to**: a folder, ideally in the team's Google Drive.
2. **Settings → Devices**: SystemCore `10.0.67.2`, Jetson `10.0.67.7`. **Set up key (password once)…** on each; the password isn't saved.
3. **Pit checks file** (Settings → Pit test, or the Checks file list on the Pit Test tab): `examples/pit_checks_2027.yaml` for the 2027 robot. Run a healthy robot, then **More → Learn limits from this run…**.

## Pit checks file

```yaml
signals:
  vel:  HOT/Shooter/Left Top/ShooterLeft TopVelocity
  amps: HOT/Shooter/Left Top/ShooterLeft TopSupply Current
checks:
  - name: Shooter preset
    start_step: "2/6"        # or start_when: vel > 5
    window: 3.0
    expect:
      vel:  { settle_to: 55, tolerance: 2, within: 1.5 }
      amps: { peak_max: 80, steady: [2, 30] }
```

See the comments in [`examples/pit_checks_2027.yaml`](examples/pit_checks_2027.yaml) for every key and the `cameras:`, `motors:` and `can:` sections.

## Ask Chat

After a match, students click **Analysis → Ask Chat…** and fill in a short form: what went wrong, when, which part, what they saw, what they already tried. HOTWire saves a request folder with their answers, the offline findings and a copy of the match's logs. Nothing is sent anywhere.

A mentor then opens it in **Claude Code in VS Code** on their own Claude plan: **Open in VS Code (mentor)** opens a Claude tab with `/analyze-match <request>` typed in; press Enter. The `/analyze-match` skill (`.claude/skills/analyze-match/SKILL.md`) reads the logs around the reported time, reads the robot code **at the commit that ran in the match**, and writes `report.md` in the request folder (also shown in the chat). The Analysis tab then shows a **Chat report** button.

- **Which code ran**: robot code built with `gversion` publishes `/HOT/Build/Version` at startup (`2027_Biocore_Base` does). HOTWire looks for that commit in every git repo under **Settings → Code folders**: pick (Browse…) the folder that *holds* the team's repos, e.g. `C:/HOT67`, not one repo, so the robot repo can change without a setting. Empty = the folder around the HOTWire checkout (nothing in `HOTWire.exe`). Claude reads old code with read-only `git show` / `git grep`, never by checking it out.
- **Where requests go**: `analysis_requests/` in the HOTWire checkout (git-ignored), or `<save>/AskChat/` when running `HOTWire.exe`. With the exe, HOTWire finds the HOTWire repo under the code folders, so **Open in VS Code** still works on this laptop; otherwise copy the folder to a laptop with the repo.
- **Run it in the HOTWire window**: `/analyze-match` lives in the HOTWire repo (`.claude/skills/`), so run it in VS Code with the HOTWire folder open, not the robot code's window (there it doesn't exist, and Claude just does something else).
- **Needs**: the HOTWire repo with its `.venv` (`install.bat`) and Claude Code in VS Code on the laptop where the mentor runs it.

## New robot

What to set up for the Pre-match, Pit Test and Analysis tabs on a new robot (robot code topics, Settings, the pit checks YAML): [docs/new-robot.md](docs/new-robot.md).

## Development

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python tools\fake_robot.py   # fake robot on 127.0.0.1:5810
.\.venv\Scripts\python -m hotwire
powershell -ExecutionPolicy Bypass -File build_exe.ps1
```

See [AGENTS.md](AGENTS.md) for how the code fits together.
