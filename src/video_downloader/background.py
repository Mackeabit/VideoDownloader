"""Supervise short support tasks and dispose their owned temporary files."""
import json
from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .runtime import ROOT
from .windows_job import WindowsJob

# Link analysis may end with a hidden-browser pass (support_worker.PROBE_BUDGET_SECONDS).
PROBE_TIMEOUT_MS = 90000


class SupportTask(QObject):
    finished = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = self.group = self.temporary = None
        self.override = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.cancel("timeout"))

    @property
    def running(self):
        return self.process is not None

    def start(self, request, timeout_ms=PROBE_TIMEOUT_MS):
        if self.running:
            return False
        self.override = None
        self.temporary = tempfile.TemporaryDirectory(prefix="VideoDownloader-support-")
        self.directory = Path(self.temporary.name).resolve()
        try:
            (self.directory / "request.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        except OSError:
            self.temporary.cleanup()
            self.temporary = None
            self.finished.emit({"status": "error", "reason": "filesystem"})
            return False
        process = self.process = QProcess(self)
        process.readyReadStandardOutput.connect(lambda: process.readAllStandardOutput())
        process.readyReadStandardError.connect(lambda: process.readAllStandardError())
        process.started.connect(self._started)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._error)
        args = ["--support-worker", str(self.directory)]
        if not getattr(sys, "frozen", False):
            args = ["-B", str(ROOT / "scripts/launch_app.py"), *args]
        self.timer.start(timeout_ms)
        process.start(sys.executable, args)
        return True

    def _started(self):
        try:
            self.group = WindowsJob(int(self.process.processId()))
            (self.directory / "go").touch()
        except OSError:
            self.cancel("isolation")

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finished(-1, None)

    def cancel(self, reason="cancelled"):
        if not self.running:
            return
        self.override = {"status": "error", "reason": reason}
        if self.group:
            self.group.close()  # KILL_ON_JOB_CLOSE applies only to this task.
            self.group = None
        elif self.process:
            self.process.kill()

    def _finished(self, code, status):
        if self.process is None:
            return
        self.timer.stop()
        result = self.override or {"status": "error", "reason": "internal"}
        if self.override is None and code == 0:
            try:
                with (self.directory / "result.json").open("rb") as stream:
                    raw = stream.read(32769)
                value = json.loads(raw) if len(raw) <= 32768 else None
                if isinstance(value, dict):
                    result = value
            except (ValueError, OSError):
                pass
        if self.group:
            self.group.close()
        self.group = None
        self.process.deleteLater()
        self.process = None
        # Only this fresh TemporaryDirectory is disposed, never user media/state.
        if self.temporary and Path(self.temporary.name).resolve() == self.directory:
            self.temporary.cleanup()
            self.temporary = None
        self.finished.emit(result)
