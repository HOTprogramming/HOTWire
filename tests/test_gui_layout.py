"""Main window layout: tab order by the match day, Analysis with Problems + Energy, plain SSH errors."""

from __future__ import annotations

import os
from pathlib import Path

from hotwire.sshconn import plain_error


def test_plain_ssh_errors():
    raw = ("Jetson journal: SSHError: Could not reach Jetson. 10.0.67.7: NoValidConnectionsError: "
           "[Errno None] Unable to connect to port 22 on 10.0.67.7")
    assert plain_error(raw) == (
        "Jetson journal: can't reach Jetson over SSH: is it on, and is this laptop on the robot network?"
    )
    key = "Could not reach SystemCore. 10.0.67.2: AuthenticationException: Authentication failed."
    assert "didn't accept this laptop's SSH key" in plain_error(key)
    assert plain_error("Pulled 3 file(s), 12 MB ✓") == "Pulled 3 file(s), 12 MB ✓"


def test_tab_order_and_analysis_subtabs(tmp_path, monkeypatch):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("HOTWIRE_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication

    from hotwire.app import MainWindow
    from hotwire.settings import HostEntry, Settings
    from hotwire.ui.context import AppContext

    app = QApplication.instance() or QApplication([])
    s = Settings()
    s.save_folder = str(tmp_path / "save")
    s.nt_port, s.system_port = 15879, 15878  # nothing there
    s.device("SystemCore").hosts = [HostEntry("127.0.0.1")]
    s.device("SystemCore").auto = False
    s.ds_log_dir = str(tmp_path / "ds")
    ctx = AppContext(s)
    w = MainWindow(ctx)
    try:
        names = [w.tabs.tabText(i) for i in range(w.tabs.count())]
        # before the match, after it, tools (camera tuning last: once per event), settings
        assert names == ["Pit Test", "Pre-match", "", "Logs", "Analysis", "", "Signals", "Jetson", "Cameras", "",
                         "Settings"]
        gaps = [i for i, n in enumerate(names) if not n]
        assert all(not w.tabs.isTabEnabled(i) for i in gaps)
        assert w.tabs.currentIndex() == 0  # opens on the Pit Test

        page = w.analysis_tab
        assert [page.sub.tabText(i) for i in range(page.sub.count())] == ["Problems", "Energy"]
        log = Path(tmp_path / "FRC_20261214_190000_MIGA_Q7.wpilog")
        log.write_bytes(b"not a real log")
        page.problems.current = log
        page.sub.setCurrentIndex(1)  # Energy shows the same log
        app.processEvents()
        assert page.energy.current == log
    finally:
        w._shutdown()
        ctx.stop_nt()
