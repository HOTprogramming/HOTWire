"""Ask Chat form (Analysis tab): the students describe the problem, HOTWire saves a request
folder (hotwire/askchat.py) for Claude Code's /analyze-match skill. Nothing is sent anywhere:
a mentor opens the request in VS Code on their own Claude plan."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from hotwire import askchat
from hotwire import loganalysis as la
from hotwire.ui.common import Job

GENERIC_PARTS = ["Not sure", "Whole robot", "Drive"]


class AskChatDialog(QDialog):
    def __init__(self, ctx, log: Path, analysis: la.Analysis | None, parent=None):
        super().__init__(parent)
        self.ctx, self.log, self.analysis = ctx, log, analysis
        self.folder: Path | None = None  # the saved request
        self._job: Job | None = None
        self.setWindowTitle("Ask Chat")
        self.setMinimumWidth(620)

        title = QLabel(f"<b>{la.title_for(log)}</b><br>Tell Chat what went wrong. Short and specific is best.")
        title.setWordWrap(True)

        self.problem = QComboBox()
        for key, text in askchat.PROBLEMS:
            self.problem.addItem(text, key)
        self.phase = QComboBox()
        self.phase.addItems(askchat.PHASES)
        self.when = QLineEdit()
        self.when.setPlaceholderText("m:ss, e.g. 1:45")
        self.when.setMaximumWidth(110)
        self.when.setToolTip("About how far into the match (from the start of auto). Leave empty if you don't know.")
        when_row = QHBoxLayout()
        when_row.addWidget(self.phase)
        when_row.addWidget(QLabel("about"))
        when_row.addWidget(self.when)
        when_row.addWidget(QLabel("into the match"))
        when_row.addStretch(1)
        self.part = QComboBox()
        self.part.setEditable(True)
        self.part.addItems(GENERIC_PARTS)
        self.part.setToolTip("The mechanism or subsystem. The list comes from the robot log; you can also type.")
        self.seen = QPlainTextEdit()
        self.seen.setPlaceholderText(
            "What did the drivers or the pit crew see? e.g. The shooter spun down and the robot stopped "
            "moving for about 3 s, then came back. The controller still worked."
        )
        self.seen.setFixedHeight(90)
        self.tried = QPlainTextEdit()
        self.tried.setPlaceholderText("e.g. Swapped the battery after the match: 12.6 V. Checked the shooter belt.")
        self.tried.setFixedHeight(60)

        form = QFormLayout()
        form.addRow("What went wrong?", self.problem)
        form.addRow("When?", when_row)
        form.addRow("Which part?", self.part)
        form.addRow("What did you see?", self.seen)
        form.addRow("Already checked / tried?", self.tried)

        note = QLabel(
            "This saves a request with the match's logs. A mentor opens it with Claude (Chat). "
            "Don't type names or personal details: the text goes to Claude."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:palette(placeholder-text);")
        self.status = QLabel("")
        self.status.setWordWrap(True)

        self.buttons = QDialogButtonBox()
        self.b_ask = self.buttons.addButton("Ask Chat", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.b_ask.setDefault(True)
        self.buttons.accepted.connect(self.ask)
        self.buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(title)
        lay.addLayout(form)
        lay.addWidget(note)
        lay.addWidget(self.status)
        lay.addWidget(self.buttons)
        self._load_parts()

    def _load_parts(self):
        def done(parts):
            have = {self.part.itemText(i) for i in range(self.part.count())}
            for p in parts:
                if p not in have:
                    self.part.addItem(p)

        Job(lambda job: askchat.parts_in(list(askchat.entries(self.log)))).start(done, lambda _e: None)

    def answers(self) -> dict:
        return dict(
            problem=self.problem.currentData(),
            phase=self.phase.currentText(),
            when=self.when.text().strip(),
            part=self.part.currentText().strip(),
            seen=self.seen.toPlainText().strip(),
            tried=self.tried.toPlainText().strip(),
        )

    def ask(self):
        a = self.answers()
        if len(a["seen"]) < 5:
            self.status.setText("Please describe what you saw (one or two sentences).")
            self.seen.setFocus()
            return
        if a["when"] and askchat.parse_time(a["when"]) is None:
            self.status.setText("'When' should look like 1:45 (minutes:seconds), or leave it empty.")
            self.when.setFocus()
            return
        s = self.ctx.settings
        out = askchat.requests_dir(s.save_folder)
        self.b_ask.setEnabled(False)
        self.status.setText("Saving the request and copying the logs…")

        def work(job):
            return askchat.create(self.log, out, code_folders=s.code_folders, analysis=self.analysis, **a)

        def done(folder: Path):
            self._job = None
            self.folder = folder
            self.ctx.log(f"Ask Chat: request saved: {folder}")
            self.accept()
            show_saved(self.parentWidget(), folder, s.code_folders)

        def failed(err: str):
            self._job = None
            self.b_ask.setEnabled(True)
            self.status.setText(f"Couldn't save the request: {err.splitlines()[0]}")

        self._job = Job(work).start(done, failed)


def command_for(folder: Path) -> str:
    return f"/analyze-match {folder.name}"


def show_saved(parent, folder: Path, code_folders: str = ""):
    """After saving: what happens next, with buttons for the mentor."""
    co = askchat.hotwire_repo(code_folders)
    cmd = command_for(folder)  # the request id: the commands find it in either requests folder
    box = QMessageBox(parent)
    box.setWindowTitle("Ask Chat: request saved")
    box.setIcon(QMessageBox.Icon.Information)
    where = f"the HOTWire folder ({co})" if co is not None else "the HOTWire repo"
    text = (
        f"Saved: {folder}\n\n"
        f"Next, a mentor runs this in Claude Code in VS Code, with {where} open (not the robot code's window):\n"
        f"    {cmd}\n\n"
        "Chat reads the logs and the robot code that ran, then writes report.md in that folder."
    )
    try:
        r = askchat.load(folder)
    except (OSError, ValueError, TypeError, KeyError):
        r = None
    b = askchat.parse_build(r.build.get("raw", "")) if r is not None and r.build else None
    if r is not None and b is None:
        text += "\n\nThe log has no robot code version (/HOT/Build/Version): Chat will read the code as it is now."
    elif b is not None and not r.robot_repo:
        text += (
            f"\n\nThe robot code that ran ({b.branch} {b.sha[:8]}) isn't in any repo under the code folders. "
            "Set Settings → Code folders to the folder that holds the team's repos (e.g. C:\\HOT67), "
            "or git fetch the robot repo. The request works as it is after that (no need to ask again)."
        )
    elif b is not None:
        text += f"\n\nRobot code: {b.branch} {b.sha[:8]} in {r.robot_repo}."
    if co is None:
        text += "\n\nNo HOTWire repo found on this laptop: copy the request folder to a laptop that has it."
    box.setText(text)
    b_open = box.addButton("Open in VS Code (mentor)", QMessageBox.ButtonRole.ActionRole) if co is not None else None
    b_copy = box.addButton("Copy command", QMessageBox.ButtonRole.ActionRole)
    b_folder = box.addButton("Open request folder", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Close)
    if b_open is not None:
        b_open.setToolTip("Opens VS Code with Claude and the command typed in. Press Enter there to start.")
    box.exec()
    clicked = box.clickedButton()
    if clicked is b_copy:
        QGuiApplication.clipboard().setText(cmd)
    elif clicked is b_folder:
        os.startfile(str(folder))  # noqa: S606 (Windows only)
    elif b_open is not None and clicked is b_open:
        QGuiApplication.clipboard().setText(cmd)
        why = askchat.open_in_vscode(co, cmd)
        if why:
            QMessageBox.information(parent, "Ask Chat", f"{why}.\nThe command is on the clipboard: {cmd}")


def open_report(folder: Path):
    os.startfile(str(folder / askchat.REPORT_MD))  # noqa: S606 (Windows only)


class ReportButton(QPushButton):
    """'Chat report' on the Analysis tab: the newest report.md for the shown log."""

    def __init__(self):
        super().__init__("Chat report")
        self.folder: Path | None = None
        self.setToolTip("Claude's report for this match (report.md in the newest Ask Chat request)")
        self.clicked.connect(lambda: self.folder and open_report(self.folder))

    def update_for(self, log: Path | None, save_folder: str):
        self.folder = None
        if log is not None:
            for f in askchat.requests_for_log(log, save_folder):
                if (f / askchat.REPORT_MD).is_file():
                    self.folder = f
                    break
        self.setVisible(self.folder is not None)
