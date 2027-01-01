"""Analysis tab: what went wrong in a match, from the saved logs (hotwire/loganalysis.py).

Left: the robot logs in the save folder (or a folder picked with "List another folder…"), newest first,
with their saved result (PASS / WARN / FAIL, or "not analyzed"). Right: the selected log (the
newest by default): the overall result, one row per check (battery, Driver Station link, robot
code, errors, CAN, alerts, each camera, Jetson / HOTVision) and, under each, what was found with
the match time. A log is analyzed when it's shown and has no saved result (about 15 s for a
full match log); "Analyze all" does the listed ones that aren't done yet. Each result is saved
next to its log (<log>.analysis.txt / .json). Local files only: no robot connection, no gate.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hotwire import energy as en
from hotwire import loganalysis as la
from hotwire.ui.askchat_dialog import AskChatDialog, ReportButton
from hotwire.ui.common import STATUS_COLORS, Job, badge_style, status_color

LOG_COLS = ["When", "Match", "Result", "Problems"]
DEFAULT_RANGE = "10"
STATUS_TEXT = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "info": "INFO", "no data": "NO DATA"}


def _match(p: Path) -> str:
    t = la.title_for(p)
    return t.split(" · ")[0] if " · " in t else "practice"


def _problems(a: la.Analysis) -> str:
    c = a.counts()
    bits = [f"{c[s]} {s}" for s in ("fail", "warn") if c.get(s)]
    return ", ".join(bits) or "none"


class AnalysisTab(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.folder: Path | None = None  # None = the save folder
        self.logs: list[Path] = []
        self.current: Path | None = None
        self.results: dict[Path, la.Analysis] = {}
        self.queue: list[tuple[Path, bool]] = []  # (log, force) waiting to be analyzed
        self.busy: Path | None = None  # being analyzed now
        self._job: Job | None = None
        self._scan_job: Job | None = None
        self._rescan = False
        self._stopped = False

        # --- top bar
        top = QHBoxLayout()
        top.addWidget(QLabel("Show:"))
        self.range = QComboBox()
        for text, key in en.RANGES:
            self.range.addItem(text, key)
        self.range.setCurrentIndex(self.range.findData(DEFAULT_RANGE))
        self.range.setToolTip("Which robot logs to list. Days are calendar days on this laptop.")
        self.range.currentIndexChanged.connect(self.scan)
        top.addWidget(self.range)
        b_latest = QPushButton("Latest log")
        b_latest.setToolTip("Look for new logs and show the newest one")
        b_latest.clicked.connect(self.show_latest)
        b_folder = QPushButton("List another folder…")
        b_folder.setToolTip("List the robot logs in another folder (and the folders inside it)")
        b_folder.clicked.connect(self.open_folder)
        b_log = QPushButton("Open log…")
        b_log.clicked.connect(self.open_log)
        self.b_save = QPushButton("Back to save folder")
        self.b_save.setToolTip("Go back to the logs in the save folder")
        self.b_save.clicked.connect(lambda: self.set_folder(None))
        self.b_all = QPushButton("Analyze all")
        self.b_all.setToolTip("Analyze every listed log that has no saved result yet (about 15 s each)")
        self.b_all.clicked.connect(self.analyze_all)
        for b in (b_latest, b_folder, b_log, self.b_save, self.b_all):
            top.addWidget(b)
        self.count = QLabel("")
        top.addWidget(self.count)
        top.addSpacing(12)
        self.where = QLabel("")
        self.where.setStyleSheet("color:palette(placeholder-text);")
        top.addWidget(self.where, 1)

        # --- left: logs
        self.log_table = QTableWidget(0, len(LOG_COLS))
        self.log_table.setHorizontalHeaderLabels(LOG_COLS)
        self.log_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.log_table.itemSelectionChanged.connect(self._log_selected)

        # --- right: one log
        head = QHBoxLayout()
        self.badge = QLabel("")
        self.badge.setVisible(False)
        self.header = QLabel("No log yet")
        f = self.header.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.header.setFont(f)
        self.header.setWordWrap(True)
        head.addWidget(self.badge)
        head.addWidget(self.header, 1)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Result", "Check", "What was found"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setWordWrap(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setStretchLastSection(True)

        btns = QHBoxLayout()
        self.b_again = QPushButton("Analyze again")
        self.b_again.setToolTip("Read the log again (after a HOTWire update, or to check the saved result)")
        self.b_again.clicked.connect(lambda: self.current and self.analyze(self.current, force=True, first=True))
        self.b_report = QPushButton("Open report")
        self.b_report.setToolTip("The short text report saved next to the log")
        self.b_report.clicked.connect(self.open_report)
        self.b_where = QPushButton("Open log folder")
        self.b_where.clicked.connect(self.open_log_folder)
        self.b_ask = QPushButton("Ask Chat…")
        self.b_ask.setToolTip(
            "Describe what went wrong in this match. HOTWire saves a request that a mentor\n"
            "opens with Claude (Chat) in VS Code, which reads the logs and the robot code that ran."
        )
        self.b_ask.clicked.connect(self.ask_chat)
        self.b_chat_report = ReportButton()
        self.b_chat_report.setVisible(False)
        for b in (self.b_again, self.b_report, self.b_where):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.b_chat_report)
        btns.addWidget(self.b_ask)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addLayout(head)
        rv.addWidget(self.sub)
        rv.addWidget(self.tree, 1)
        rv.addLayout(btns)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.log_table)
        split.addWidget(right)
        split.setSizes([380, 950])
        split.setStretchFactor(1, 1)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        ctx.settings_changed.connect(lambda: self.scan() if self.folder is None and self.logs else None)
        self._buttons()

    def shutdown(self):
        """Quitting: drop the queue. A log being read finishes in its (daemon) thread; nothing on the robot."""
        self._stopped = True
        self.queue.clear()
        self._rescan = False
        if self._scan_job is not None:
            self._scan_job.cancel.set()

    # ------------------------------------------------------------ logs list
    def showEvent(self, e):
        super().showEvent(e)
        self.scan()  # new logs may have been pulled since last time

    def root(self) -> Path:
        return self.folder or Path(self.ctx.settings.save_folder)

    def set_folder(self, folder: Path | None):
        self.folder = folder
        self.current = None
        self.scan()

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Robot logs in this folder", str(self.root()))
        if path:
            self.set_folder(Path(path))

    def open_log(self):
        start = str(self.current.parent if self.current else self.root())
        path, _ = QFileDialog.getOpenFileName(self, "Open a robot log", start, "Robot logs (*.wpilog)")
        if path:
            self.show_log(Path(path))

    def show_latest(self):
        self.current = None  # the scan then selects the newest
        self.scan()

    def scan(self, *_):
        if self._scan_job is not None:
            self._rescan = True
            self._scan_job.cancel.set()
            return
        root, rng = self.root(), self.range.currentData()
        self.where.setText(f"Folder: {root}" + ("" if self.folder else " (save folder)"))

        def work(job):
            found = la.logs_in(root)
            logs = en.pick_logs(found, rng)
            saved = {}
            for p in logs:
                if job.cancel.is_set():
                    break
                a = la.cached(p)
                if a is not None:
                    saved[p] = a
            return logs, len(found), saved

        def done(res):
            self._scan_job = None
            if self._rescan:
                self._rescan = False
                self.scan()
                return
            logs, found, saved = res
            self.results.update(saved)
            self._fill(logs, found)

        def failed(err):
            self._scan_job = None
            self._rescan = False
            self.where.setText(f"Couldn't list the logs: {err.splitlines()[0]}")

        self._scan_job = Job(work).start(done, failed)

    def _fill(self, logs: list[Path], found: int):
        self.logs = logs
        self.count.setText(f"{len(logs)} of {found} logs")
        self.log_table.blockSignals(True)
        self.log_table.setRowCount(len(logs))
        for r, p in enumerate(logs):
            it = QTableWidgetItem(en.log_time(p).strftime("%b %d %H:%M"))
            it.setToolTip(str(p))
            self.log_table.setItem(r, 0, it)
            self.log_table.setItem(r, 1, QTableWidgetItem(_match(p)))
            self._fill_result(p)
        self.log_table.blockSignals(False)
        self._buttons()
        if not logs:
            if self.current is None:
                self._clear("No robot logs here" if not found else f"No robot logs from {self.range.currentText().lower()}")
                self.sub.setText(
                    f"There are {found} older ones: pick a longer range next to Show." if found
                    else f"Folder: {self.root()}. Pull logs on the Logs tab, or use List another folder…"
                )
            return
        if self.current is None:
            self.current = logs[0]  # the newest log by default
        if self.current in logs:
            self.log_table.blockSignals(True)
            self.log_table.selectRow(logs.index(self.current))
            self.log_table.blockSignals(False)
            self.show_log(self.current)

    def _row_of(self, p: Path) -> int:
        try:
            return self.logs.index(p)
        except ValueError:
            return -1

    def _fill_result(self, p: Path):
        r = self._row_of(p)
        if r < 0:
            return
        a = self.results.get(p)
        if p == self.busy:
            res, prob, color = "analyzing…", "", None
        elif any(q == p for q, _ in self.queue):
            res, prob, color = "waiting", "", None
        elif a is None:
            res, prob, color = "not analyzed", "", None
        else:
            res, prob, color = STATUS_TEXT.get(a.status, a.status), _problems(a), status_color(a.status)
        it = QTableWidgetItem(res)
        if color is not None:
            it.setForeground(color)
            fnt = it.font()
            fnt.setBold(True)
            it.setFont(fnt)
        self.log_table.setItem(r, 2, it)
        self.log_table.setItem(r, 3, QTableWidgetItem(prob))

    def _log_selected(self):
        rows = {i.row() for i in self.log_table.selectedItems()}
        if rows:
            r = min(rows)
            if 0 <= r < len(self.logs):
                self.show_log(self.logs[r])

    def select_log(self, p: Path):
        """Show this log (the Energy sub-tab had it selected)."""
        if p == self.current:
            return
        if p in self.logs:
            self.log_table.selectRow(self.logs.index(p))
        else:
            self.show_log(p)

    # ------------------------------------------------------------ analyzing
    def show_log(self, p: Path):
        self.current = p
        if p not in self.results:
            a = la.cached(p)
            if a is not None:
                self.results[p] = a
        if p in self.results:
            self._show(p)
        else:
            self.analyze(p, first=True)

    def analyze_all(self):
        for p in self.logs:
            if p not in self.results:
                self.analyze(p)

    def analyze(self, p: Path, force: bool = False, first: bool = False):
        if p == self.busy and not force:
            self._show(p)
            return
        self.queue = [(q, f) for q, f in self.queue if q != p]
        if first:
            self.queue.insert(0, (p, force))
        else:
            self.queue.append((p, force))
        if force:
            self.results.pop(p, None)
        self._fill_result(p)
        if p == self.current:
            self._show(p)
        self._next()

    def _next(self):
        if self._job is not None or not self.queue or self._stopped:
            self._buttons()
            return
        p, force = self.queue.pop(0)
        self.busy = p
        self._fill_result(p)
        if p == self.current:
            self._show(p)

        def done(a):
            self._job, self.busy = None, None
            self.results[p] = a
            self._fill_result(p)
            if p == self.current:
                self._show(p)
            self.ctx.log(f"Analysis: {p.name}: {a.status.upper()} ({_problems(a)}), saved {la.report_path(p).name}")
            self._next()

        def failed(err):
            self._job, self.busy = None, None
            self._fill_result(p)
            r = self._row_of(p)
            if r >= 0:
                it = QTableWidgetItem("can't read")
                it.setToolTip(err)
                self.log_table.setItem(r, 2, it)
            if p == self.current:
                self._clear(f"Can't read {p.name}")
                self.sub.setText(err.splitlines()[0])
            self._next()

        self._job = Job(lambda job: la.analyze_and_save(p, force=force)).start(done, failed)
        self._buttons()

    # ------------------------------------------------------------ one log
    def _clear(self, text: str):
        self.b_chat_report.setVisible(False)
        self.header.setText(text)
        self.badge.setVisible(False)
        self.sub.setText("")
        self.tree.clear()
        self._buttons()

    def _show(self, p: Path):
        a = self.results.get(p)
        if a is None:
            waiting = p != self.busy
            self._clear(f"{'Waiting to analyze' if waiting else 'Analyzing'} {p.name}…")
            self.sub.setText("Reading the robot log and the Driver Station log next to it (about 15 s for a match).")
            return
        self.header.setText(a.title)
        self.badge.setText(STATUS_TEXT.get(a.status, a.status))
        self.badge.setStyleSheet(badge_style(STATUS_COLORS.get(a.status, "#5b6b7a")))
        self.badge.setVisible(True)
        ds = Path(a.ds_log).name if a.ds_log else "not found (only the robot log was checked)"
        self.sub.setText(
            f"{Path(a.log).name}  ·  enabled {a.enabled}  ·  Driver Station log: {ds}  ·  analyzed {a.analyzed}"
            "\nTimes are minutes:seconds from the first enable."
        )
        self.tree.clear()
        for f in sorted(a.findings, key=lambda f: la.ORDER.get(f.status, 9)):
            it = QTreeWidgetItem([STATUS_TEXT.get(f.status, f.status), f.check, f.summary])
            it.setForeground(0, status_color(f.status))
            fnt = it.font(0)
            fnt.setBold(True)
            it.setFont(0, fnt)
            for d in f.details:
                child = QTreeWidgetItem(["", "", d])
                child.setToolTip(2, d)
                it.addChild(child)
            self.tree.addTopLevelItem(it)
            it.setExpanded(f.status in ("fail", "warn"))
        self.b_chat_report.update_for(p, self.ctx.settings.save_folder)
        self._buttons()

    def _buttons(self):
        have = self.current is not None and self.current in self.results
        self.b_again.setEnabled(self.current is not None and self.current != self.busy)
        self.b_report.setEnabled(have and la.report_path(self.current).exists())
        self.b_where.setEnabled(self.current is not None)
        self.b_ask.setEnabled(have)
        self.b_save.setVisible(self.folder is not None)
        waiting = {q for q, _ in self.queue} | {self.busy}
        todo = sum(1 for p in self.logs if p not in self.results and p not in waiting)
        self.b_all.setEnabled(todo > 0)
        self.b_all.setText(f"Analyze all ({todo})" if todo else "Analyze all")

    def open_report(self):
        if self.current is not None:
            os.startfile(str(la.report_path(self.current)))  # noqa: S606 (Windows only)

    def ask_chat(self):
        if self.current is None or self.current not in self.results:
            return
        AskChatDialog(self.ctx, self.current, self.results[self.current], self).exec()
        self.b_chat_report.update_for(self.current, self.ctx.settings.save_folder)

    def open_log_folder(self):
        if self.current is not None:
            os.startfile(str(self.current.parent))  # noqa: S606 (Windows only)
