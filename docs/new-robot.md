# Setting up HOTWire for a new robot

What to change when the team builds a new robot (new robot code repo, new CAN ids, new
mechanisms, new cameras). Work through it top to bottom. Most of it is **robot code** publishing
the right topics and a **pit checks YAML**; HOTWire itself only needs a few settings.

Check each step against the real robot: tether in, open HOTWire, and look at the tab.
`tools/nt_topics.py` lists what the robot actually publishes:

```
.venv\Scripts\python tools\nt_topics.py              # robot code's server (port 5810)
.venv\Scripts\python tools\nt_topics.py --port 6810  # the SystemCore's own server
```

## 1. Robot code: what HOTWire reads

Start the new robot from `2027_Biocore_Base`: it already does all of this. If you start from
something else, copy these pieces.

| What | Where in 2027_Biocore_Base | Used by |
|---|---|---|
| DataLogManager logs every NT topic, and the DS data | `first.lib.Logging` (`DataLogManager.start`) | Analysis, Ask Chat, Energy |
| Build version: `/HOT/Build/Version` (gversion) | `build.gradle` (`com.peterabeles.gversion`), `Robot.java` (`Build/Version`) | Ask Chat (finds the code that ran) |
| CTRE alerts on the SystemCore: `AlertableCollection("CTRE")` holding every Talon, CANcoder and Pigeon | `first.lib.subsystems.Kraken.ALERTS` | Pre-match Motors tile, Pit Test motor faults, header badge, Analysis |
| CAN bus health: `/HOT/CAN/<bus>/...` | `first.lib.CanBusStatus`, created in `Robot.java` with **every bus name** | Pre-match CAN tile, Pit Test CAN row |
| Battery voltage: `/HOT/Robot/BatteryVolts` | `Robot.java` (`Robot/BatteryVolts`) | Header and Pre-match, only when the SystemCore's own reading (`/sys/battery`) is missing |
| Energy meters: `Energy/<part>` | `first.lib.EnergyMeter` | Analysis → Energy |
| Hold-to-run pit test: `/HOT/Pit/Step`, `Steps`, `State`, `Held`, ... and the `HOT/Pit/...` readings | `PitTestOpMode` (see `hotwire/pitcheck/steps.py`) | Pit Test |
| Opmodes (`@Teleop`, `@Autonomous`) | `first.robot.opmodes` | Pre-match OpMode tile (`/DriverStation/OpMode`) |

Things to update in robot code for a new robot:

- **CAN buses**: pass every bus to `new CanBusStatus(...)` (e.g. `"RF"`, the drivetrain's bus).
  A bus that isn't listed doesn't show on the Pre-match CAN tile. The SystemCore's built-in
  `can_s0` isn't covered yet (see TODO.md).
- **CTRE devices**: every new Talon, CANcoder and Pigeon goes into the `CTRE` alert collection,
  or its faults never reach HOTWire.
- **Energy meters**: one `EnergyMeter` per subsystem you want in Analysis → Energy.
- **Pit test**: write the new robot's `PitTestOpMode` steps (`"1/6 Intake stow"`, ...) and
  publish each mechanism's target, position or velocity, and supply current under `HOT/Pit/...`.

## 2. HOTWire Settings

| Setting | Set it to |
|---|---|
| **Devices** | SystemCore `10.<TE>.<AM>.2`, Jetson `10.<TE>.<AM>.7` (our team: `10.0.67.x`). Give the Jetson a **direct** address: the Pre-match tab never uses SSH, so a "via" address is skipped there. Then **Set up key (password once)…** on each. |
| **Pit checks file** | The new robot's YAML (section 3). |
| **Battery voltage NT topic** | What robot code publishes (default `/HOT/Robot/BatteryVolts`, as in 2027_Biocore_Base). Only a backup: the SystemCore's own battery reading comes first. |
| **Pre-match cameras** | The robot's HOTVision camera names, in the order you want them on screen (max 4), e.g. `FRONT, LEFT, BACK_LEFT, BACK_RIGHT`. A listed camera that isn't streaming blocks READY. |
| **Pre-match joysticks** | How many controllers the drive team plugs in. |
| **Pre-match battery at least** | Usually 12.5 V. |
| **Code folders (Ask Chat)** | The folder that **holds** the team's repos (e.g. `C:\HOT67`), not one repo. Clone the new robot repo into it. |
| **Driver Station log folder** | Only if the Driver Station writes its logs somewhere else. |

Click **Save settings**.

## 3. Pit Test: a new pit checks YAML

Copy `examples/pit_checks_2027.yaml` to a new file for the robot and change:

1. **`motors: names:`**: one line per CTRE device, `"Talon FX <id> (<bus>)": Subsystem/Name`.
   Get the ids and buses from Phoenix Tuner X, or from the SystemCore alerts (`tools/nt_topics.py
   --port 6810`, under `/Netcomm/Alerts/CTRE/`). Add `expect:` with the devices that must be there.
2. **`can: expect:`**: the robot's buses, e.g. `[RF, DT]`.
3. **`cameras: expect:`** and `min_fps`: the HOTVision cameras.
4. **`signals:`**: short names for the new robot's `HOT/Pit/...` topics.
5. **`checks:`**: one per pit test step, `start_step: "<n>/<count>"` matching the opmode's step
   names, with loose limits to start.
6. Run the pit test on a **healthy** robot, then **More → Learn limits from this run…** and keep the
   suggested limits. Do it again after big mechanical changes.

Pick the file in **Settings → Pit test → Pit checks file**. Commit it next to the examples
(`examples/pit_checks_<year>.yaml`) so the release zip and other laptops get it.

## 4. Pre-match tab

Nothing else to configure beyond section 2. Check on the robot:

- Set **Settings → Pre-match → Teleop opmode** to the teleop opmode's name in robot code
  (`@Teleop(name = "Teleop")`).
- Every tile is green with the robot healthy and that teleop opmode selected on the Driver Station.
- **OpMode** is red with another teleop opmode or a test opmode (e.g. the pit test) selected, also
  while the Driver Station is in Auto (HOTWire reads the DS's saved choice,
  `FIRSTDriverStation\DriverStationStorage.json`, next to its Logs folder). With the right teleop
  and an auto selected it's yellow (on the field the FMS switches to Auto before the match).
- **Motors / encoders** shows the right device count. Clear old sticky faults in Tuner X so the
  tile goes green and a new problem stands out.
- **CAN bus** lists every bus.
- All cameras stream in their spots.

## 5. Analysis tab and Ask Chat

- **Analysis** needs nothing robot-specific: it reads the robot log and the Driver Station log
  next to it. Its limits (battery 12.3 V at the first enable, 50 lost packets, camera 30 fps, ...)
  are constants at the top of `hotwire/loganalysis.py`. Change them there if the new robot is
  different, and bump `ANALYSIS_VERSION` so saved results are redone.
- **Ask Chat** needs the new robot repo cloned under **Code folders** (section 2), and
  `/HOT/Build/Version` published (section 1). Make one test request from a practice log: the
  "request saved" message should name the robot code commit it found.

## 6. HOTVision (Jetson)

- Camera names in HOTVision's config are the names HOTWire shows. Remove cameras that aren't on
  the robot any more (an old one stays "disconnected" forever otherwise).
- Run `deploy/setup_journal.sh` once on a new Jetson (persistent journal for the Jetson journal
  copy), and put the SSH user in group `adm` or `systemd-journal`.

## For coding agents

When asked to set HOTWire up for a new robot: read the new robot repo first (bus names in its
constants and `CanBusStatus`, CAN ids in its subsystems and tuner constants, `PitTestOpMode`
steps and `HOT/Pit/...` topics, `@Autonomous` opmodes, `EnergyMeter`s). Then write the pit
checks YAML from section 3 and list the Settings values from section 2 for the user to enter.
Don't edit the robot repo unless asked; list what it's missing from section 1 instead.
