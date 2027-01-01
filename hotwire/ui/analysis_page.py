"""The Analysis tab: one match log seen two ways, Problems (analysis_tab) and Energy (energy_tab).

Both sub-tabs list the robot logs; switching sub-tabs keeps the same log selected.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from hotwire.ui.analysis_tab import AnalysisTab
from hotwire.ui.energy_tab import EnergyTab


class AnalysisPage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.problems = AnalysisTab(ctx)
        self.energy = EnergyTab(ctx)
        self.sub = QTabWidget()
        self.sub.setDocumentMode(True)
        self.sub.addTab(self.problems, "Problems")
        self.sub.addTab(self.energy, "Energy")
        self.sub.currentChanged.connect(self._switched)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.sub)

    def _switched(self, i: int):
        src, dst = (self.energy, self.problems) if i == 0 else (self.problems, self.energy)
        if src.current is not None:
            dst.select_log(src.current)

    def select_log(self, p: Path):
        self.sub.currentWidget().select_log(p)

    def shutdown(self):
        self.problems.shutdown()
        self.energy.shutdown()
