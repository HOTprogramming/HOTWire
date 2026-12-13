# HOTWire

Pit laptop tool for FRC Team 67. Plug into the robot and HOTWire:

- **Logs**: downloads the robot's `.wpilog` / `.hoot` logs, checks each copy against the robot's SHA-256, then deletes it from the robot. Match logs go to `<save>/<device>/<EVENT>/<MATCH>/` with their `.hoot`, Driver Station log and the last pit test. Tick **Event folder** at a competition to save everything under `<save>/<event>/`.
- **Pit Test**: records robot signals while the robot runs its pit test and grades each step from a YAML checks file (current, charge, speed, position). Also checks cameras, the Jetson, motor faults (CTRE alerts) and CAN buses. **Learn limits from this run** suggests limits from a good robot.
- **Energy**: battery energy per subsystem in a match, from the robot's `Energy/*` meters.
- **Signals**: live plots of robot NetworkTables, or a `.wpilog` / recording file.
- **Cameras**: HOTVision streams with picture checks, and camera tuning (one spot or several spots on the field) with Keep / Undo and backups.
- **Jetson**: health, HOTVision heartbeat, snapshots.
- **Header**: robot state, battery, motor faults, SystemCore status (works without robot code).

## Field safety

| Robot state | HOTWire |
|---|---|
| FMS attached | Nothing but reading the robot state |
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
3. **Pit Test → Checks file**: `examples/pit_checks_2027.yaml` for the 2027 robot. Run a healthy robot, then **Learn limits from this run…**.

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
