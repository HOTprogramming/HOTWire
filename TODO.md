# HOTWire TODO

Open items only.

- [ ] **CAN diagnostics from the SystemCore**: read `/diagnostics/canbusutil`, `canbusfps`, `canbuserr`, `canbushealth` and `canbusinfo` on port 6810 (work out the array layouts). They cover every bus, including the SystemCore's built-in `can_s0`, which robot code's `/HOT/CAN/...` doesn't publish. Use them in the Pre-match CAN tile and the pit test's CAN row.
- [ ] **A camera on the SystemCore through PhotonVision**: list cameras, stream, settings, score.
- [ ] **Anti-flicker**: `power_line_frequency` is 50 Hz on the Thriftiest. Set every camera to 60 Hz and check it in camera health (HOTVision doesn't set it today: add it there, or use `v4l2-ctl` over SSH). Only matters for exposures under 83.
- [ ] **Camera tuning across spots**: works, but hasn't really been exercised. Run it on the field (tether, no FMS): see margin and reprojection in the report, compare the "own settings again" noise with the first measure, and see whether ~25 s per spot is OK.
- [ ] **Log analyst**:
  - *Offline rules* (`loganalysis.py`, Analysis tab): add `hotvision.log`, the Jetson journal per boot, pipeline `timestamp` frozen while fps is fine, Jetson reboots (`status/boot_id`), kernel USB / under-voltage / GPU (nvgpu) errors, slow boot (`stage_uptime/ready`). Tune the thresholds (battery 12.3 V at start, 50 lost packets, camera 30 fps) on real FMS match logs.
  - *Ask Chat* (`/analyze-match`):
    - [ ] Try it on real match logs; tune the skill's instructions and the default signal windows from what Claude gets wrong.
    - [ ] Add `hotvision.log` and the Jetson journal for that boot to the request when log sync pulled them (`grep` command for the skill).
    - [ ] Robot code: put the repo name in `/HOT/Build/Version` (`BuildConstants.MAVEN_NAME` first) so a laptop without the commit knows which repo to pull.
    - [ ] Follow-up questions in the same case (the chat already allows it; maybe append to report.md).
  - *Bundle export*: a "make bundle" button that zips a match or session (wpilog, DS log, SystemCore `.log`, `hotvision.log`, Jetson journal for that boot, camera config), for our analyst and for Limelight's Ghost CSA. Check whether the SystemCore can make its own support bundle and pull that too.
