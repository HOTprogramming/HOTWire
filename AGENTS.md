# AGENTS.md: notes for coding agents working on HOTWire

HOTWire is a PySide6 desktop app for an FRC team's pit laptop (Windows). It talks to:

- **SystemCore** (`10.0.67.2`, SSH user `systemcore`): robot logs in `/home/systemcore/logs`, robot code's NT4 server (port 5810), and the OS's own NT server (port 6810, runs without robot code).
- **Jetson** (`10.0.67.7`, SSH user `hotros`): HOTVision (`hotvision.service`, Flask on port 5800, MJPEG streams), publishing to robot NT under `/HOTVision/<camera>/...`.

See `README.md` for what users see. Module docstrings hold the details.

## Hard rules (don't weaken without the user asking)

1. **Field gate** (`robotstate.gate`, via `ctx.gate(manual, transfer)`) before any SSH, file listing, download, delete, Jetson poll or stream:
   - FMS attached (robot code's control word **or** the SystemCore server's; the server may only add the lock) → nothing. The NT client stays connected, but every subscription except the DS/FMS one is dropped on the app tick and comes back when the FMS is gone.
   - Enabled → no downloads or deletes (`transfer=True`).
   - Unknown → auto does nothing; manual actions ask "are you in the pits?".
   - No manual lock (don't add one back). Long-running work re-checks the gate (`LogsTab._start_sync.still_allowed`).
   - **Exception: the Pre-match tab** (`prematch.py`, `ui/prematch_tab.py`, approved by the user): HOTWire runs on the Driver Station laptop, and while this tab is visible it keeps its own read-only NT subscriptions (robot code's server and the SystemCore's) and streams every camera's overlay stream, also with the FMS attached. No SSH (Jetson "via" addresses are skipped). Cameras come from `/HOTVision/<cam>/connected` on NT, or, when NT has none (robot code not running), from HOTVision's `GET /api/cameras` (plain HTTP, every 5 s). Once a match starts (enabled + FMS attached) it stops everything and stays idle until the FMS is gone. When the FMS attaches, the app switches to this tab. The tech closes HOTWire with the READY box (only when READY) or the X.
2. **Delete only after verification** (`logsync.sync_file`): local SHA-256 must equal `sha256sum` on the robot. No robot hash → never auto-delete. Mismatch → discard the local copy.
3. **Never touch the file being written**: `in_use` = modified within `in_use_seconds` by the **robot's clock** (`date +%s`).
4. **Passwords are never stored**: `sshconn.install_key` uses one once.
5. **Streams stop** when the Cameras tab is hidden, the window is minimized, the gate fails or the app quits (Pre-match tab: hidden, minimized, match started, quit; see rule 1). Use the overlay stream `/stream/<cam>/<pipeline>` (~30 fps cap), never `/raw`. The pit camera check streams for `STREAM_S` (4 s) only.
6. **HOTWire never publishes to NetworkTables.**
7. **Quitting leaves nothing behind**: `MainWindow._shutdown()` stops every stream, subscription, recorder, watcher (`AlertWatch`, `CanWatch`, camera check), SSH session and background loop, then the NT client. Any new one must be stopped there. Robot-side state may only come from connections that disappear with the process.
   **Exception: camera tuning** (`camtune.py`, `camspots.py`): HOTVision saves every settings POST, so the old settings go to `<data dir>/camera_tune_pending.json` first. Undo, Stop, failure, gate failure, hiding the tab, minimizing and quitting (`CamerasTab.shutdown()`) put them back; after a crash `_recovery_check` offers to. Tuning and Apply need `gate(manual=True, transfer=True)`; restoring needs `transfer=False`.

## NetworkTables backends and Smart App Control

Smart App Control blocks unsigned DLLs, so pyntcore may not load. Two clients share one interface (`connected`, `start/stop`, `subscribe/unsubscribe`, `add_listener`, `get`, `get_timestamped`, `topics`, `server_time_us`, ...): `nt_pyntcore.PyntcoreClient` (preferred) and `nt4.NT4Client` (pure Python). `nt4.make_client(settings.nt_backend, port)` picks one (`auto` / `pyntcore` / `builtin`). Both keep subscriptions across `stop()`/`start()`; tests run against both. `.wpilog` reading is pure Python (`pitcheck/wpilog.py`). Before adding a native dependency, keep the app working when it's blocked.

**Shipping**: `build_exe.ps1` builds `dist\HOTWire.exe` (PyInstaller, unsigned) and `dist\HOTWire-<version>.zip` (exe + `examples/pit_checks.yaml` + README.txt). Attach **both** to every GitHub release. Don't exclude `QtOpenGL`, `QtOpenGLWidgets`, `QtSvg`, `QtTest` (pyqtgraph needs them). `install.bat` makes a venv on python.org Python 3.13 for laptops that block the exe. Bundled files are found through `sys._MEIPASS`.

## Layout

```
hotwire/
  app.py            MainWindow: header badges, tabs, activity log, tray, 1 s tick, _shutdown
                    Tabs in match-day order with gaps: Pit Test, Pre-match | Logs, Analysis | Signals,
                    Jetson, Cameras | Settings. ui/analysis_page.py: Analysis = Problems + Energy sub-tabs.
                    Rare actions go in a tab's More menu (ui/common.more_button). On-screen SSH errors go
                    through sshconn.plain_error (the log file keeps the raw text).
  settings.py       settings.json in %APPDATA%\HOTWire (HOTWIRE_HOME overrides)
  nt4.py, nt_pyntcore.py   NT clients (above)
  systemserver.py   SystemReader: read-only client on port 6810 (ControlData, /sys/, CTRE alerts)
  robotstate.py     robot state from /DriverStation and /FMSInfo + gate()
  sshconn.py        paramiko: key/password, host order, "via" jump, TOFU known_hosts
  logsync.py        list, download (.part, speed limit, cancel), verify, delete; Index
  dslogs.py         copy Driver Station logs and pit runs next to robot logs (local only)
  folders.py        save layout, event folder
  jetson.py         snapshots, live health, save_setup (pit run)
  prematch.py       pre-match readiness tiles (Pre-match tab), graded from live NT values
  joysticks.py      controllers on this laptop (Windows winmm, no extra DLL)
  jetsonjournal.py  Jetson system journal, one file per finished boot (read-only on the Jetson)
  loganalysis.py    offline match analysis from a robot .wpilog + its DS log (Analysis tab)
  askchat.py        Ask Chat requests + the CLI the /analyze-match skill runs (python -m hotwire.askchat)
  streams.py        TcpLink, HTTP helpers, StreamReader (MJPEG + picture quality)
  energy.py         per-part energy from Energy/* meters
  camtune.py        one-spot camera tuning (TuneRun, score, PendingStore)
  camspots.py       tuning across field spots (SpotSession, report, field profile)
  signals.py        Signals tab data (buffers, files, layouts)
  pitcheck/         config (YAML), analyze, recorder, wpilog, steps (robot pit status),
                    cameras, motors (config only), ctre_alerts (motor faults), canbus
  ui/               context (AppContext), common (Job), one module per tab
.claude/skills/analyze-match/SKILL.md  Claude Code skill: works through an Ask Chat request
tools/fake_robot.py fake robot NT server (+ --system for port 6810, --web-port for HOTVision)
tools/nt_topics.py  list a server's topics (read-only)
docs/systemcore-diagnostics.md  the SystemCore OS server's topics
docs/new-robot.md  setting HOTWire up for a new robot (robot code, Settings, pit checks YAML)
examples/           pit checks for the 2026 and 2027 robots
```

## Conventions

- **UI threading**: network and disk work runs in a `Job` (background thread, results via Qt signals). Never block the UI thread on SSH or HTTP. Fire-and-forget `Job(...).start(cb)` is safe.
- **Recording**: `dict[topic, list[(t_seconds, value)]]`, sorted, sample-and-hold, topics start with `/` (`nt4.norm()`), robot server timestamps. String[] values are joined with ", ". Saved as `recording.csv`, which can be re-analyzed.
- **Pit checks**: a check starts at the first rising edge of `start_when`, or `start_step: "2/6"` (prefix of `/HOT/Pit/Step`), after the previous check's start. Live mode (`final=False`): incomplete windows are `running`, but a `peak_max` breach fails at once. `learn()` never changes targets. With the hold-to-run pit test (`pitcheck/steps.py`: `State`, `Steps`, `Held`, ...), the **last** attempt of a step is graded; `timed out` fails; after `aborted` the rest is `not run`; Auto starts recording when step 1 runs.
- **Built-in pit rows**, after the file's checks: Motor faults, CAN bus, cameras, Jetson. Each has a watcher started with the recording and stopped on Stop, gate failure and `PitTab.shutdown`. YAML sections `motors:`, `can:`, `cameras:` (or `false`).
  - Motor faults (`ctre_alerts.py`): CTRE alerts on port 6810, `/Netcomm/Alerts/CTRE/<level>/<Device> <id> ("<bus>") <Kind>/{active,text}`. Graded by kind: `IsConnected` (on = not connected) and `Fault_*` fail, the rest warn. `motors: names:` maps `Talon FX 16 (RF)` to robot names. `AlertWatch` timestamps changes with the robot code server's clock.
  - CAN bus (`canbus.py`): `/HOT/CAN/<bus>/...`. Use > 70 %, ErrorCount or BusOffCount rising, State not `ErrorActive` fail; TxFull rising and Status not `OK` warn.
  - Cameras (`pitcheck/cameras.py`): cameras with a `/HOTVision/<cam>/connected` topic; NT values plus 4 s of overlay stream each.
- **Jetson journal** (`jetsonjournal.py`): `journalctl --list-boots`, then each finished boot (never the current one) as `journal/boot_<nnn>_<id8>.journal.gz` (`-o export`) + `.txt`, numbered in boot order (the Jetson clock is wrong). Done boots in `<data dir>/jetson_journal.json`. Downloads, so `gate(transfer=True)`, re-checked during the copy. Never deletes on the Jetson. `place()` (local, no gate, run with the DS log copy) copies each boot into `<match folder>/jetson/` of every FMS match log whose `/HOTVision/status/boot_id` (dashed `/proc` boot id) is that boot; boot ids per log cached in `<data dir>/journal_log_boots.json`. Ask Chat copies the match's `jetson/boot_*.txt` into the request.
- **Log analysis** (`loganalysis.py`): local files only, no gate. Robot log (`NT:/HOTVision/...`, `DS:controlWord`) + `ds/FIRST_DS_*.wpilog` within 30 s (`/DS:/Dscomm/...`: ControlData, Battery, HasTcpConn, LostPackets, WatchdogNotFed, ErrorInfo, CanBusUtilizations, Alerts). Times are from the first enable; problems while enabled fail, while disabled warn. Saved as `<log>.analysis.json` (cache, `ANALYSIS_VERSION`) and `.analysis.txt`. Bump `ANALYSIS_VERSION` when a check changes.
- **Ask Chat** (`askchat.py`, `ui/askchat_dialog.py`, `.claude/skills/analyze-match/`): HOTWire **never calls Claude or any API**: the form saves a request folder (`request.json`, `request.md`, copies `robot.wpilog` / `ds.wpilog` up to 400 MB) in `<checkout>/analysis_requests/` (git-ignored) or `<save>/AskChat/` (exe). A mentor runs `/analyze-match` in Claude Code on their own plan; the VS Code button (`open_in_vscode`: `Code.exe cli.js --open-url vscode://anthropic.claude-code/open?prompt=...`, not `code.cmd`, so cmd.exe never parses the URL) only types the command in, it doesn't send it. The build that ran comes from `/HOT/Build/Version` (`"[repo] <branch> <sha>[ (uncommitted changes)], built <date>"`, gversion); `find_commit` checks every git repo under `settings.code_folders` (or the checkout's parent folder). The skill is read-only: no checkout or edits in any repo, `git show <sha>:<path>`, no robot connection; it writes only the request's `report.md`. CLI topic names: Git Bash rewrites `/HOT/x` to `C:/Program Files/Git/HOT/x`, which `match_topics` undoes. Local files only, no gate.
- **Energy** (`energy.py`): every `Energy/*` amp-hour meter in the log; only enabled time counts (`DS:controlWord`). Summaries cached as `<log>.energy.json`. Local files only, no gate.
- **SystemCore OS server** (port 6810): `/Netcomm/Control/ControlData` field 5 ControlWord: bit 0 enabled, bits 1-2 mode, bit 3 e-stop, bit 4 FMS (not yet seen with a real FMS, so it only adds the lock), bit 5 DS attached. Used when robot code's state is unknown. Battery from `/sys/battery`.
- **Saved files**: FMS match logs (and their `.hoot`, matched by start time, `ds/`, `pit/` and `jetson/`) go to `<save>/<device>/<EVENT>/<MATCH>/`, others to `<save>/<device>/<UTC date>/<relative path>`. With the event folder on, everything goes to `<save>/<event>/` (`<MATCH>/`, `misc/<date>/`, `PitTests/`, `snapshots/`, `camera_settings/`). Pit runs: `PitTests/<stamp>/{recording.csv, report.txt, report.json, pit_checks.yaml, jetson/}`. DS logs are copied, never moved or deleted. Saved files are never moved.
- **Signals tab**: units only from the topic's `"unit"` property, never guessed. Plotted topics keep their send-all subscription while the tab is hidden.
- **HOTVision NT**: `/HOTVision/<cam>/{connected,capture_fps}`, `/HOTVision/<cam>/<pipeline>/...`, `/HOTVision/heartbeat/...`, `/HOTVision/events/...`; `status/` is not a pipeline. `BACK` is a merged entry with no stream.

## Testing

```
.venv\Scripts\python -m pytest
```

No hardware needed. Fixed local ports in the 158xx range. Not provable in tests: the real SystemCore NT server's behavior, the control word layout, BusyBox `sha256sum` / `date` / `df` output, SSH forwarding through the SystemCore, and `.hoot` naming with a real FMS.

## Style

Python 3.13, type hints, dataclasses, small modules. Plain, specific user-facing messages (students read them in the pits). When you change a safety rule or a data format, update this file and `README.md`.
