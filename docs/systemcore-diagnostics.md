# SystemCore diagnostics server (NetworkTables port 6810)

The SystemCore OS runs its own NT4 server on **port 6810**, separate from robot code's (5810). It runs whether or not robot code is running. HOTWire reads it read-only (`hotwire/systemserver.py`). Topics were listed on OS `limelightosr-2027.0.0-alpha17`; list them again after an OS update:

```
.venv\Scripts\python tools\nt_topics.py --port 6810
```

## `/sys/`: SystemCore health

| Topic | Meaning |
|---|---|
| `battery` | Battery voltage (V) |
| `brownout` | Brownout |
| `cpu`, `temp` | CPU use (%), temperature (°C) |
| `ram`, `ramAvail`, `ramtotal`, `ramutil` | Memory (bytes, %) |
| `storage`, `storageavail`, `storagetotal`, `storageutil` | Disk (bytes, %; logs live here) |
| `emmc/status`, `emmc/lifetime_a`/`_b`, `pre_eol` | eMMC health and wear |
| `faults/canbus_down`, `canbus_unavail`, `faultcounts/...` | CAN bus faults now / counts |
| `faults/data` (struct:IOFaults) | brownout, io, rsl, usb, display, imu, ... |
| `osver`, `oshash`, `osslot` | OS version, build, A/B slot |
| `team`, `dsip` | Team number, DS IP |

## `/Netcomm/`: robot state and the DS link

| Topic | Meaning |
|---|---|
| `Control/ControlData` (proto `ProtobufControlData`) | Robot state: `ControlWord` (field 5), match time, joysticks, opmode, game data |
| `Control/MatchInfo` | Event, match number and type (empty without FMS) |
| `Control/HasSetWallClock` | The DS has set the clock (no clock battery) |
| `Status/HasUserCode`, `HasUserCodeReady` | Robot code running / ready |
| `OpModeOptions` | Opmodes robot code offers |
| `Console/ConsoleLine`, `ErrorInfo`, `ProgramCrashInfo` | Last console line, last error, crash details |
| `Reporting/Versions/<bus>/<id>/<device>` | Every CTRE device found |

**ControlWord bits**: 0 enabled; 1-2 mode (1 auto, 2 teleop, 3 utility); 3 e-stop; 4 FMS attached (not yet seen with a real FMS); 5 DS attached; 15 always set. Examples: `0x8024` teleop disabled, `0x8025` teleop enabled, `0x8026`/`0x8027` utility. Schema: `/.schema/proto:MrcComm.proto` (also in every DS log).

## `/Netcomm/Alerts/`

Each alert: `/Netcomm/Alerts/<group>/<level>/<name>/active` (a timestamp while on, 0 when off) and `.../text`. Groups: robot code's `Alert`s, DataLogManager (`lowSpace`, `internalStorage`), Phoenix 6 config and firmware alerts per device, Telemetry, and **CTRE** (robot code's `AlertableCollection`): `CTRE/<level>/<Device> <id> ("<bus>") <Kind>`, with kinds `IsConnected`, `HasReset`, `FirmVersCheck`, `Fault_<Name>`, `StickyFault_<Name>`. HOTWire grades motor faults from the CTRE group (`hotwire/pitcheck/ctre_alerts.py`).

## `/diagnostics/`: network and CAN

| Topic | Meaning |
|---|---|
| `networkInterfaces` | lo, eth0, can0, can1, can_s0-s4, can_d0-d19, usb0/1, wlan0, ... |
| `<interface>` (double[]) | Per-interface counters (layout not worked out) |
| `canbusutil`, `canbusfps`, `canbuserr`, `canbushealth` | Per-bus use (%), frames/s, errors, health |
| `canbusinfo` (struct:CanBusInfoEntry[]) | Bit rates and sample points |

## Other

- `/imu/data` (struct:IMUData): the built-in IMU.
- `/io/0`-`5/dataget` (struct:IOGet): IO ports.
- `/mc/...`, `/pd/...`: motor controller board and power distribution (empty when none attached).
