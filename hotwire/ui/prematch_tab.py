"""Pre-match tab: green / red tiles for everything that must be right before a match, live camera
views, and a big READY box that closes HOTWire once everything is green.

HOTWire runs on the Driver Station laptop. This tab is the one exception to the field gate
(AGENTS.md rule 1): while it's visible it keeps reading NetworkTables (read-only, robot code's
server and the SystemCore's) and streams every camera's overlay stream, also with the FMS attached.
No SSH: a Jetson address reached "via" the SystemCore is skipped. The cameras come from
HOTVision's NT topics, or from HOTVision's own list (GET /api/cameras) when robot code isn't running. The moment a match starts
(enabled with the FMS attached) it stops everything and stays idle until the FMS is gone.
Hiding the tab, minimizing the window and quitting also stop it. Grading: hotwire/prematch.py.
"""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from hotwire import joysticks, prematch
from hotwire.pitcheck import cameras as camcheck
from hotwire.streams import StreamReader, http_get_json
from hotwire.ui.common import STATUS_COLORS, Job

TILE_COLS = 2  # status tiles: left half
CAM_COLS = 2  # camera spots: right half, 2 x 2
API_POLL_S = 5.0  # without HOTVision on NT: ask HOTVision for its cameras this often
TILE_COLORS = {**STATUS_COLORS, "waiting": "#8a8f98", "info": "#2f74c0"}
STATUS_WORD = {"pass": "OK", "warn": "CHECK", "fail": "FIX", "waiting": "WAIT", "info": ""}


class Tile(QFrame):
    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(92)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(2)
        self.title = QLabel("")
        self.value = QLabel("")
        f = self.value.font()
        f.setPointSize(f.pointSize() + 5)
        f.setBold(True)
        self.value.setFont(f)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        for w in (self.title, self.value, self.detail):
            w.setStyleSheet("color:white; background:transparent;")
            lay.addWidget(w)
        lay.addStretch(1)

    def show_item(self, it: prematch.Item):
        word = STATUS_WORD.get(it.status, "")
        self.title.setText(f"<b>{it.name}</b>" + (f"  ·  {word}" if word else ""))
        self.value.setText(it.value)
        first = it.detail.splitlines()[0] if it.detail else ""
        self.detail.setText(first)
        self.setToolTip(it.detail)
        self.setStyleSheet(f"Tile {{ background:{TILE_COLORS.get(it.status, '#5b6b7a')}; border-radius:8px; }}")


class CamSpot(QFrame):
    """One of the CAM_SLOTS fixed camera spots. Without a picture it shows why, in big text."""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("CamSpot")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.label = QLabel(title)
        self.label.setStyleSheet("font-weight:600;")
        self.img = QLabel("")
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setWordWrap(True)
        self.img.setMinimumSize(220, 150)
        self.img.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        f = self.img.font()
        f.setPointSize(f.pointSize() + 3)
        self.img.setFont(f)
        self.img.setStyleSheet("background:#111; color:#ccc;")
        lay.addWidget(self.label)
        lay.addWidget(self.img, 1)
        self._border("#5b6b7a")

    def _border(self, color: str):
        self.setStyleSheet(f"QFrame#CamSpot {{ border:3px solid {color}; border-radius:6px; }}")

    def show_text(self, text: str):
        self.img.setPixmap(QPixmap())
        self.img.setText(text)


class EmptySpot(CamSpot):
    """A spot with no camera assigned: shown, never blocks READY."""

    def __init__(self, n: int):
        super().__init__(f"Camera spot {n}")
        self.show_text("no camera set\n(Settings → Pre-match cameras)")


class CamView(CamSpot):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = name
        self.reader: StreamReader | None = None
        self.started = 0.0
        self.has_frame = False
        self.why = ""  # why there's no stream
        self.show_idle()

    def start(self, device, settings, pipeline: str):
        self.stop()
        self.reader = StreamReader(device, settings, self.name, pipeline)
        self.reader.frame.connect(self._frame)
        self.reader.start()
        self.started = time.time()

    def stop(self):
        if self.reader is not None:
            self.reader.stop()
            try:
                self.reader.frame.disconnect(self._frame)
            except (RuntimeError, TypeError):
                pass
            self.reader = None
        self.started = 0.0
        self.has_frame = False

    def show_idle(self):
        self.label.setText(f"<b>{self.name}</b>")
        self._border("#5b6b7a")
        self.show_text("not checking")

    def show_status(self, it: prematch.Item):
        """The camera's grade: border color and title; the reason in the picture area until frames come."""
        word = STATUS_WORD.get(it.status, "")
        self.label.setText(f"<b>{self.name}</b>" + (f"  ·  {word}" if word else "") + f"  ·  {it.value}")
        self._border(TILE_COLORS.get(it.status, "#5b6b7a"))
        if not self.has_frame:
            first = it.detail.splitlines()[0] if it.detail else ""
            self.show_text(f"{it.value.upper()}\n{first}".strip())

    def _frame(self, img: QImage):
        if self.reader is None:
            return
        self.has_frame = True
        self.img.setPixmap(
            QPixmap.fromImage(img).scaled(
                self.img.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
            )
        )
        self.reader.frame_shown()

    def live(self, nt_connected, capture_fps) -> prematch.CamLive:
        st = self.reader.st if self.reader is not None else None
        return prematch.CamLive(
            nt_connected=nt_connected,
            capture_fps=capture_fps,
            streaming_s=time.time() - self.started if self.started else 0.0,
            stream_fps=st.fps if st else 0.0,
            stalled=bool(st and st.stalled),
            frozen=bool(st and st.frozen),
            error=st.error if st else self.why,
        )


class PrematchTab(QWidget):
    close_requested = Signal()  # READY clicked: quit HOTWire

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.active = False
        self.match_running = False  # latched from a match start until the FMS is gone
        self.minimized = False
        self.items: list[prematch.Item] = []
        self._robot_uid = None
        self._sys_uid = None
        self._hb_seq = None
        self._hb_changed: float | None = None
        self._ds_store: tuple[float, dict] = (0.0, {})  # (mtime, DriverStationStorage.json)
        self._seen_teleop: str | None = None  # teleop opmode seen while the DS was in Teleop
        self.tiles: dict[str, Tile] = {}
        self.cams: dict[str, CamView] = {}
        self._cam_order: list[str] | None = None  # cameras in spot order, as placed in the grid
        self.empty = [EmptySpot(i + 1) for i in range(prematch.CAM_SLOTS)]
        self._api: dict[str, dict] = {}  # HOTVision's own camera list (prematch.api_cameras)
        self._api_job: Job | None = None
        self._api_at = 0.0

        self.ready = QPushButton("NOT READY")
        self.ready.setMinimumHeight(84)
        f = self.ready.font()
        f.setPointSize(f.pointSize() + 12)
        f.setBold(True)
        self.ready.setFont(f)
        self.ready.clicked.connect(self._ready_clicked)
        self.why = QLabel("")
        self.why.setWordWrap(True)
        self.note = QLabel(
            "Live, also with the FMS attached (read-only; camera streams count against the field bandwidth). "
            "Stops by itself when the match starts."
        )
        self.note.setStyleSheet("color:palette(placeholder-text);")
        self.note.setWordWrap(True)

        self.tile_grid = QGridLayout()
        self.tile_grid.setSpacing(8)
        self.cam_grid = QGridLayout()
        self.cam_grid.setSpacing(6)
        for c in range(CAM_COLS):
            self.cam_grid.setColumnStretch(c, 1)
        for r in range((prematch.CAM_SLOTS + CAM_COLS - 1) // CAM_COLS):
            self.cam_grid.setRowStretch(r, 1)
        for c in range(TILE_COLS):
            self.tile_grid.setColumnStretch(c, 1)

        # left half: status tiles; right half: the camera spots (each shows its own status)
        body = QHBoxLayout()
        body.addLayout(self.tile_grid, 1)
        body.addLayout(self.cam_grid, 1)

        lay = QVBoxLayout(self)
        lay.addWidget(self.ready)
        lay.addWidget(self.why)
        lay.addLayout(body, 1)
        lay.addWidget(self.note)
        ctx.tick.connect(self._tick)
        # the listed cameras have their spots from the start, before anything is checked
        self._sync_cams(prematch.cameras_wanted([], ctx.settings.prematch_cameras), {}, stream=False)
        self._show_ready()

    # ------------------------------------------------------------ lifecycle
    def showEvent(self, e):
        super().showEvent(e)
        self._update_active()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._update_active()

    def window_minimized(self, minimized: bool):
        self.minimized = minimized
        self._update_active()

    def shutdown(self):
        """Quitting: streams and subscriptions off."""
        self.match_running = True  # nothing starts again
        self._stop()

    def _want_active(self) -> bool:
        return self.isVisible() and not self.minimized and not self.match_running

    def _update_active(self):
        if self._want_active() and not self.active:
            self._start()
        elif not self._want_active() and self.active:
            self._stop()

    def _start(self):
        self.active = True
        topics = list(prematch.ROBOT_TOPICS)
        if self.ctx.settings.battery_topic.strip():
            topics.append(self.ctx.settings.battery_topic.strip())
        self._robot_uid = self.ctx.nt.subscribe(topics, prefix=True, periodic=0.25)
        sysr = self.ctx.system
        if sysr is not None:
            self._sys_uid = sysr.nt.subscribe(prematch.SYSTEM_TOPICS, prefix=True, periodic=0.5)
        self._refresh()

    def _stop(self):
        self.active = False
        if self._robot_uid is not None:
            self.ctx.nt.unsubscribe(self._robot_uid)
            self._robot_uid = None
        if self._sys_uid is not None and self.ctx.system is not None:
            self.ctx.system.nt.unsubscribe(self._sys_uid)
        self._sys_uid = None
        for v in self.cams.values():
            v.stop()
            v.show_idle()

    # ------------------------------------------------------------ live
    def _tick(self, st):
        if st.fms_attached and st.enabled and not self.match_running:
            self.match_running = True
            self._stop()
            self.ctx.log("Pre-match: the match started, streams and reading stopped")
        elif self.match_running and not st.fms_attached and st.known:
            self.match_running = False  # off the field again
        self._update_active()
        if self.active:
            self._refresh()
        else:
            self._show_ready()

    def _ds_storage(self) -> dict:
        """The Driver Station's saved settings on this laptop (its choice of opmode per mode),
        re-read when the file changes. {} if it isn't there."""
        p = Path(self.ctx.settings.ds_log_dir).parent / prematch.DS_STORAGE
        try:
            mtime = p.stat().st_mtime
            if mtime != self._ds_store[0]:
                self._ds_store = (mtime, json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self._ds_store = (0.0, {})
        return self._ds_store[1]

    def _jetson(self):
        """The Jetson, direct addresses only (no SSH from this tab)."""
        devs = self.ctx.settings.devices_of("jetson")
        if not devs:
            return None
        hosts = [h for h in devs[0].hosts if not h.via]
        return dataclasses.replace(devs[0], hosts=hosts) if hosts else None

    def _refresh(self):
        ctx, s = self.ctx, self.ctx.settings
        nt = ctx.nt
        robot_topics = [t.name for t in nt.topics()] if nt.connected else []
        sysr = ctx.system
        sys_ok = bool(sysr is not None and sysr.nt.connected)
        sys_topics = [t.name for t in sysr.nt.topics()] if sys_ok else []

        seq = nt.get(prematch.HV + "heartbeat/seq") if nt.connected else None
        now = time.time()
        if seq is not None and seq != self._hb_seq:
            self._hb_seq, self._hb_changed = seq, now
        hb_age = now - self._hb_changed if self._hb_changed is not None else None

        if ctx.state.mode == "teleoperated" and nt.connected:
            op = nt.get("/DriverStation/OpMode")
            if isinstance(op, str):
                self._seen_teleop = op.strip()

        batt = sysr.nt.get("/sys/battery") if sys_ok else None
        if not isinstance(batt, (int, float)) or isinstance(batt, bool):
            b2 = nt.get(s.battery_topic) if s.battery_topic.strip() else None
            batt = b2 if isinstance(b2, (int, float)) and not isinstance(b2, bool) else None

        # cameras: start a stream for each wanted camera HOTVision has. From robot code's NT; when
        # that has none (robot code not running), from HOTVision itself (GET /api/cameras).
        pipes = camcheck.cameras_in_topics(robot_topics)
        if not pipes:
            self._poll_api()
        api = {} if pipes else self._api
        wanted = prematch.cameras_wanted(robot_topics, s.prematch_cameras, api)
        for name, c in api.items():
            pipes.setdefault(name, c["pipelines"])
        self._sync_cams(wanted, pipes)
        hv_up = bool(api) or any(t.startswith(prematch.HV) for t in robot_topics) or (
            hb_age is not None and hb_age <= prematch.HEARTBEAT_MAX_AGE_S)
        cams = {}
        for name in wanted:
            conn = nt.get(f"{prematch.HV}{name}/connected")
            fps = nt.get(f"{prematch.HV}{name}/capture_fps")
            conn = conn if isinstance(conn, bool) else api.get(name, {}).get("connected")
            fps = float(fps) if isinstance(fps, (int, float)) and not isinstance(fps, bool) else api.get(name, {}).get("fps")
            cams[name] = self.cams[name].live(conn, fps)

        inp = prematch.Inputs(
            state=ctx.state,
            robot_get=nt.get,
            robot_topics=robot_topics,
            sys_connected=sys_ok,
            sys_get=sysr.nt.get if sysr is not None else (lambda _t: None),
            sys_topics=sys_topics,
            battery=batt,
            joysticks=joysticks.connected(),
            heartbeat_age=hb_age,
            cameras=cams,
            hotvision_up=hv_up,
            want_joysticks=s.prematch_joysticks,
            min_battery_v=s.prematch_battery_v,
            want_teleop=s.prematch_teleop,
            ds_teleop=prematch.ds_teleop_name(self._ds_storage(), prematch.opmode_names(
                sysr.nt.get(prematch.OPMODE_OPTIONS) if sys_ok else None)),
            seen_teleop=self._seen_teleop,
        )
        self.items = prematch.grade(inp)
        self._show_tiles()
        self._show_ready()

    def _poll_api(self):
        dev = self._jetson()
        if dev is None or self._api_job is not None or time.time() - self._api_at < API_POLL_S:
            return
        self._api_at = time.time()

        def done(d):
            self._api_job = None
            if self.active:
                self._api = prematch.api_cameras(d)

        def failed(_err):
            self._api_job = None
            self._api = {}

        self._api_job = Job(lambda job: http_get_json(dev, self.ctx.settings, "/api/cameras")).start(done, failed)

    def _sync_cams(self, wanted: list[str], pipes: dict[str, list[str]], stream: bool = True):
        """One spot per wanted camera (in order), the rest empty; start the streams that can start."""
        for name in [n for n in self.cams if n not in wanted]:
            v = self.cams.pop(name)
            v.stop()
            v.setParent(None)
            v.deleteLater()
        for name in wanted:
            if name not in self.cams:
                self.cams[name] = CamView(name)
        if wanted != self._cam_order:
            self._place_cams(wanted)
        if not stream:
            return
        dev = self._jetson()
        for name in wanted:
            v = self.cams[name]
            pipe = camcheck.stream_pipeline(pipes.get(name, []))
            if dev is None:
                v.why = "No direct Jetson address in Settings → Devices"
            elif pipe is None:
                v.why = "HOTVision has no pipeline (stream) for this camera"
            elif v.reader is None:
                v.start(dev, self.ctx.settings, pipe)

    def _place_cams(self, order: list[str]):
        self._cam_order = list(order)
        for w in [*self.cams.values(), *self.empty]:
            self.cam_grid.removeWidget(w)
        for i in range(prematch.CAM_SLOTS):
            w = self.cams[order[i]] if i < len(order) else self.empty[i]
            self.cam_grid.addWidget(w, i // CAM_COLS, i % CAM_COLS)
            w.show()
        for e in self.empty[: len(order)]:
            e.hide()

    def _show_tiles(self):
        # cameras have no tile: their spot on the right shows the same status
        keys = [it.key for it in self.items if not it.key.startswith("cam:")]
        if list(self.tiles) != keys:
            for t in self.tiles.values():
                t.setParent(None)
                t.deleteLater()
            self.tiles = {k: Tile() for k in keys}
            for i, k in enumerate(keys):
                self.tile_grid.addWidget(self.tiles[k], i // TILE_COLS, i % TILE_COLS)
            for r in range(self.tile_grid.rowCount()):  # the tiles fill the left half's height
                self.tile_grid.setRowStretch(r, 1 if r < (len(keys) + TILE_COLS - 1) // TILE_COLS else 0)
        for it in self.items:
            if it.key in self.tiles:
                self.tiles[it.key].show_item(it)
            if it.key.startswith("cam:") and it.key[4:] in self.cams:
                self.cams[it.key[4:]].show_status(it)

    def is_ready(self) -> bool:
        return self.active and prematch.ready(self.items)

    def _show_ready(self):
        if self.match_running:
            text, color, why = "MATCH RUNNING", "#5b6b7a", "HOTWire is idle. Close it any time."
        elif not self.active:
            text, color, why = "NOT READY", STATUS_COLORS["fail"], "Not checking (tab hidden or window minimized)."
        elif self.is_ready():
            warns = [i.name for i in self.items if i.status == "warn"]
            text, color = "READY  ·  click to close HOTWire", STATUS_COLORS["pass"]
            why = ("To look at, not blocking: " + ", ".join(warns)) if warns else "Everything is green."
        else:
            bad = prematch.not_ready(self.items)
            text, color = "NOT READY", STATUS_COLORS["fail"]
            why = "Still to fix: " + ", ".join(f"{i.name} ({i.value})" for i in bad) if bad else "Checking…"
        self.ready.setText(text)
        self.ready.setStyleSheet(f"QPushButton {{ background:{color}; color:white; border-radius:10px; }}")
        self.why.setText(why)

    def _ready_clicked(self):
        if self.is_ready() or self.match_running:
            self.ctx.log("Pre-match: READY, closing HOTWire")
            self.close_requested.emit()
