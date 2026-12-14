---
name: analyze-match
description: Work through an Ask Chat request from HOTWire - a student's problem report for one FRC match - using the robot log, the Driver Station log and the robot code that ran, and write a plain-language report of what went wrong and what to check in the pits. Use when the user runs /analyze-match or asks to analyze a HOTWire request or match.
---

# Analyze a match (HOTWire Ask Chat request)

Students on FRC Team 67 clicked **Ask Chat** in HOTWire after a match and described a problem.
HOTWire saved a request folder: their answers, the offline findings and the match's logs.
Your job: find what most likely happened, with evidence, and tell the drive team and pit crew
what to check. They are high school students: be plain and specific.

Request to work on: `$ARGUMENTS` (empty or not substituted = the newest one: `latest`).

## Rules

- **Read-only.** Don't edit, commit, check out, stash or reset anything in any repo, and don't
  change the logs. Read old code with `git show` / `git grep` at the commit (below), never by
  checking it out. The only file you write is the request's `report.md`.
- **No robot connection.** Don't SSH, ping or connect to the robot, the SystemCore or the Jetson.
  Everything you need is in the request folder and the repos on this laptop.
- **Evidence first.** Every claim about what happened needs a log value and a match time
  ("battery 6.8 V at 1:52"), or a code reference (`path/File.java:123` at the commit). Say how sure
  you are. If the logs can't settle it, say what data would.
- Times are **m:ss from the first enable** (auto starts at 0:00), the same as HOTWire's Analysis tab.

## Tools

Run from the HOTWire folder (this repo) with its Python:

```bash
.venv/Scripts/python -m hotwire.askchat show   latest      # the report, the findings, which code ran
.venv/Scripts/python -m hotwire.askchat topics latest shooter velocity   # entries matching all words
.venv/Scripts/python -m hotwire.askchat signals latest "shooter velocity" "/HOT/Robot/BatteryVolts" --from 1:35 --to 1:55
.venv/Scripts/python -m hotwire.askchat events latest --from 1:30 --to 2:00   # enables, state strings, DS errors, alerts
.venv/Scripts/python -m hotwire.askchat code   latest      # repo + commit that ran, and git commands to read it
.venv/Scripts/python -m hotwire.askchat list               # all requests
```

Use the request id from `show` instead of `latest` once you have it. Give topic names **without
the leading `/`** (`HOT/Pit/Intake/RollerAmps`): Git Bash turns arguments that start with `/` into
Windows paths. Names are matched as words too, so `"intake roller amps"` works. Without `--from/--to`,
`signals` and `events` use a window around the time the students reported. `signals` takes up
to 12 topics; long windows come back bucketed (min / max / last).

## Steps

1. **Read the request**: `show`. Note what they reported (what, when, which part, what they saw,
   what they tried), the "Look first at" hint, the build, and the offline findings, especially
   those marked *near the reported time*.
2. **Find the moment.** `events` around the reported time (widen it if nothing's there: students'
   times are rough). Enable/disable changes, robot code restarts, errors, crashes, state strings.
3. **Pull the signals** for the part and the problem: `topics` to find names, then `signals`.
   Typical sets:
   - stopped / died: battery, DS link and robot code status, enable changes, errors, CAN use
   - brownout / power: battery, then the currents of every big motor at that moment (what drew it?)
   - mechanism: that subsystem's supply current, velocity, position, faults and state strings;
     compare against what the command should have done
   - comms: DS `HasTcpConn`, lost packets, `ControlDataNotUpdating`, robot code restarts
   - vision: `/HOTVision/<cam>/...` connected, fps, frame age; heartbeat; HOTVision events.
     If the request folder has `jetson_boot_*.txt` (the Jetson's journal for that match: kernel
     and HOTVision lines), read it for camera disconnects (USB resets), crashes and restarts. Its
     times are seconds since the Jetson booted; line them up with `heartbeat/jetson_uptime_s`.
   - auto: the opmode, enable times, drive velocities and pose, mechanism states during auto
4. **Read the code that ran.** `code` prints the repo and commit (found by the commit in the log,
   so it works whichever repo the robot used). List files with `git ls-tree`, read with
   `git show <sha>:<path>`, search with `git grep`. Find the subsystem, the commands and the
   limits involved (current limits, setpoints, timeouts, state machine transitions). If the build
   says **uncommitted changes**, or there's no build info, say that the code you read may not be
   exactly what ran. For camera problems, the HOTVision repo is listed too (its working copy).
5. **Decide.** The most likely cause, other possibilities you couldn't rule out, and how sure you
   are. Prefer a mechanical / electrical explanation when the data points there; robot code when
   the code plus the signals show it.
6. **Write the report** to the request folder's `report.md` (path printed by `show`) and give the
   same content in the chat.

## Report format (report.md)

```markdown
# <match title>: <one-line answer>

**What the students reported:** <one or two lines>
**Most likely cause:** <plain words> (confidence: high / medium / low)

## What the logs show
- <m:ss> <what happened, with values>
- ...

## Why we think so
<short paragraphs: signals, code references at the commit, what rules other causes out>

## What to check in the pits
1. <specific, physical or code check, in order of likelihood>

## Other possibilities
- <cause> - <what would confirm or rule it out>

## Notes
- Code: <repo> @ <short sha> (<branch>)<, uncommitted changes / build unknown warning>
- Data that would help next time: <only if something important was missing>
```

Keep it short enough to read in the pits: about one screen. No jargon without a short explanation.
