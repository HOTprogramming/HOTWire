# HOTWire TODO

Open items only.

## Check on the real robot
Most features have only run against `tools/fake_robot.py`.

- [ ] NetworkTables: connects to `10.0.67.2:5810`, reconnects after a tether unplug or reboot, and robot code runs normally with HOTWire connected. Try both backends (pyntcore and built-in).
- [ ] Robot state badge follows the Driver Station (`/DriverStation` vs `/FMSInfo`, 2027 control word). Stop robot code: the badge should say "no robot code" and still follow enable/disable. Enabled blocks downloads and deletes but not streams.
- [ ] Auto log pull (untick "only FMS match logs" to test in the pits): skips the file being written, verifies SHA-256 on the robot, then deletes. `sha256sum`, `date +%s` and `df -k` work on the SystemCore. Enabling mid-download stops it. Note the download speed.
- [ ] FMS match logs: names are recognized and saved to `<EVENT>/<MATCH>/`; `.hoot` names with a real FMS.
- [ ] Manual logs: select, download, delete; "are you in the pits?" when the state is unknown.
- [ ] Signals live: values update, plotted signals have no gaps, CPU with ~5 and ~20 plotted signals.
- [ ] Hold-to-run pit test with the real robot code (State, Steps, Held, ...), then update the instructions in `examples/pit_checks_2027.yaml`.
- [ ] Motor faults from CTRE alerts: a real active fault, an unplugged device (`IsConnected`), and clear the old sticky faults in Tuner X (every Talon has StickyFault_Hardware, so the row warns until then).
- [ ] CAN bus row: the real `State` strings (assumed `ErrorActive`), whether `ErrorCount` creeps up on a healthy bus (then raise `max_errors`), and each bus's normal use.
- [ ] Camera pit checks: what `status/` publishes, set `cameras: expect:` and `min_fps`, and whether a still scene looks "frozen".
- [ ] Jetson setup in each pit run: `git`, `v4l2-ctl` and the `.config` path work on the Jetson.
- [ ] Cameras tab: streams, fps; hiding the tab or minimizing stops them. Leave it streaming 15+ min and watch memory.
- [ ] Camera tuning: Tune all (about 25 s), v4l2-ctl ranges read over SSH, same settings measured twice score the same.
- [ ] Tune across spots: deploy HOTVision's `jetson-heartbeat` branch, see margin and reprojection in the report, compare the "own settings again" noise with the first measure, and see whether ~25 s per spot is OK on the field (tether, no FMS).
- [ ] Jetson: "via" SystemCore forwarding, health polling, snapshots, heartbeat section, USB error count after a clean boot.
- [ ] Jetson journal copy: SSH user in `adm` / `systemd-journal`, setup_journal.sh run, boots copied once and numbered, `.journal.gz` opens with `journalctl --file`.
- [ ] Analysis tab on real FMS match logs: thresholds (battery 12.3 V at start, 50 lost packets, camera 30 fps), and what the DS log's StatusWord bits mean.
- [ ] Pre-match tab on the field: `/DriverStation/OpMode` is the *selected* auto while disabled in Auto, alliance/station from `/FMSInfo`, the joystick count from winmm with the real controllers, and the streams' bandwidth with the field radio (all cameras at full overlay rate).
- [ ] Energy tab on a real FMS match log (auto/teleop split, event and match names).
- [ ] Close the window: nothing keeps running on the robot.

## Features
- [ ] **Motors share the load**: per-motor current for leader/follower pairs (e.g. follower >= 50 % of leader), to catch a motor that runs without a fault but doesn't push.
- [ ] **Faster tuning steps** (~0.5 s): HOTVision's settings POST takes ~0.6 s because it saves its config each time. Add a "don't save" option to HOTVision (save at Keep), or set the camera with `v4l2-ctl` over one SSH session and POST only the final values.
- [ ] **Anti-flicker**: `power_line_frequency` is 50 Hz on the Thriftiest. Set every camera to 60 Hz and check it in camera health (HOTVision doesn't set it today: add it there, or use `v4l2-ctl` over SSH). Only matters for exposures under 83.
- [ ] HOTVision's config still has `BACK_RIGHT_orig` (old camera, not connected): remove it or keep it as a spare on purpose.
- [ ] **One folder per session**: a robot code run's `.wpilog`, `.hoot`, DS log and pit run in one folder outside events; event days' non-match logs still go to date folders.
- [ ] **Jetson logs per day** into `Jetson/<date>/`, plus a "snapshot into this session's folder" action. Check what HOTVision writes on the Jetson first. The Jetson device's `log_dir` setting is wrong for it.
- [ ] **Log analyst ("pit CSA")**: an automated failure analysis of the latest HOTVision / Jetson / robot logs, run locally inside HOTWire (no hosted service). Two layers:
  - *Offline rules (always, no internet):* first version done (`loganalysis.py`, Analysis tab: robot wpilog + DS log). Still to add: `hotvision.log`, the Jetson journal per boot, pipeline `timestamp` frozen while fps is fine, `status/boot_id`, kernel errors, slow boot. Scan what log sync already pulled (`hotvision.log`, the Jetson journal per boot, robot `.wpilog` `HOTVision/*` topics, DS logs) for known signatures, per match on one timeline: pipeline `STUCK` / `pipeline error`, watchdog restarts (`status/app_starts` up), Jetson reboots (`status/boot_id` changes), pipeline `timestamp` frozen while camera `fps` is fine, `frames stopped`, USB disconnects, `vin_min_v` dips, throttling, kernel USB / under-voltage / GPU (nvgpu) errors, slow boot (`stage_uptime/ready`). Output: a report with severity (failure / warning / info), the match time of each finding, and the log lines behind it. Near misses count too (a short error run that recovered).
  - *Claude (when online, opt-in button):* an agent loop on the Anthropic Python SDK's tool runner (`client.beta.messages.tool_runner` + `@beta_tool`), model `claude-opus-5-5`, adaptive thinking. Tools it can call, all local and read-only: list logs/boots/matches, read a time window of a log, read NT topics from a wpilog over a time range, grep the journal, run the offline rules, and (only if the robot is connected and not enabled) pull fresh logs through the existing log sync. It starts from the rules report, digs into the findings, and writes a plain-language summary with likely cause and what to check. Save the report next to the logs.
  - Sign-in: `ant auth login` or an API key kept in Windows Credential Manager, never in settings files or the repo. Show what gets sent (log excerpts go to Anthropic's API) and the estimated cost before running; send excerpts, not whole logs.
  - Borrowed from Limelight's Ghost CSA (hosted; takes a SystemCore/Limelight support bundle `.zip`/`.llsupport` plus `.dslog`/`.dsevents`/`.wpilog`/`.log`, gives a ticket number, allows follow-up questions with more files): keep each analysis as a local "case" (id, inputs, report) that can be reopened; follow-up questions in the same case, adding more files; pick inputs per match or session, including DS log pairs from the DS laptop.
  - **Bundle export**: a "make bundle" button that zips a match/session (wpilog, dslog + dsevents, SystemCore `.log`, `hotvision.log`, Jetson journal for that boot, camera config). Fits our own analyst and Ghost CSA's upload, for SystemCore problems Limelight can help with. Check whether the SystemCore can make its own support bundle and pull that too.
- [ ] **SystemCore health panel**: faults struct, CAN counters (`/diagnostics/can*`, work out the array layouts), console errors (`/Netcomm/Console/...`), other alert groups (WPILib, DataLogManager), opmode list, IMU.
- [ ] More SystemCore addresses after `10.0.67.2`: `robot.local`, `172.26.0.1` (USB), `172.30.0.1` (its Wi-Fi). Check each on the robot.
- [ ] A camera on the SystemCore through PhotonVision (list cameras, stream, settings, score).
- [ ] Energy: battery health per battery, Ah / energy between Signals cursors, CSV export, energy groups in YAML for robots without `Energy/*` meters.
- [ ] Delete old copied DS logs from the laptop after N days (setting).

## Robot code
- [ ] 2027_Biocore: an `EnergyMeter` for every motor subsystem (today Drive, Intake, Total).
- [ ] Publish setpoints and units (`"unit"` topic property, or the WPILib Telemetry API), so pit checks can use real targets and Signals can show units.
- [ ] Pit Test "Turn slowly" reaches ~40 % of the asked rate (open-loop `driveRobotRelative`): learn limits, or switch to closed-loop velocity.

## Notes
- Download speed: ~0.7 MB/s through the VH-109 practice access point; much faster on Ethernet.
