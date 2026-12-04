from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QPushButton
from video_downloader.background import SupportTask
from video_downloader.gui import MainWindow, style
from video_downloader.queue import Job, QueueController
from video_downloader.support_ui import SupportDialog, UpdateDialog


class SupportUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        style(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.job = Job("fixture", "https://private.example.test/secret?token=SECRET",
                       {"output_dir": str(self.root / "media")}, state="failed", detail="[network] Connection timed out")
        self.dialog = SupportDialog(self.job)

    def tearDown(self):
        if self.dialog.task.running:
            self.dialog.task.cancel()
            self.wait(lambda: not self.dialog.task.running)
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def wait(self, predicate, seconds=12):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate())

    def test_preview_privacy_optin_and_cancel_button_default_reason(self):
        self.assertNotIn("private.example.test", self.dialog.preview.toPlainText())
        self.assertNotIn("SECRET", self.dialog.preview.toPlainText())
        self.dialog.include_site.setChecked(True)
        self.assertIn("private.example.test", self.dialog.preview.toPlainText())
        self.dialog.cancel_button.setEnabled(True)
        with patch.object(self.dialog.task, "cancel") as cancel:
            self.dialog.cancel_button.click()
            cancel.assert_called_once_with()

    def test_probe_diagnosis_never_mutates_original_queue_record(self):
        before = asdict(self.job)
        self.dialog.show_result({"status": "failed", "category": "access", "http_status": 429, "route": "generic"})
        self.assertEqual(asdict(self.job), before)
        self.assertIn("요청이 너무 많", self.dialog.probe_status.text())
        self.assertEqual(json.loads(self.dialog.preview.toPlainText())["failure"]["http_status"], 429)

    def test_export_failures_are_visible_and_do_not_report_success(self):
        path = self.root / "report.json"
        with patch("video_downloader.support_ui.QFileDialog.getSaveFileName", return_value=(str(path), "JSON")), \
             patch("video_downloader.support_ui.save_report", side_effect=PermissionError), \
             patch("video_downloader.support_ui.QMessageBox.warning") as warning:
            self.dialog.export()
            warning.assert_called_once()
        self.assertFalse(path.exists())
        self.assertNotIn("저장했습니다", self.dialog.export_status.text())

    def test_real_support_process_cleanup_and_no_user_state_write(self):
        result = []
        self.dialog.task.finished.connect(result.append)
        self.dialog.task.start({"mode": "unknown"})
        owned = self.dialog.task.directory
        self.wait(lambda: bool(result))
        self.assertEqual(result[0]["status"], "error")
        self.assertFalse(owned.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_closing_active_dialog_cancels_owned_process_and_cleans_temp(self):
        self.dialog.show()
        self.dialog.task.start({"mode": "probe", "url": "http://127.0.0.1:1/sample.mp4"})
        owned = self.dialog.task.directory
        self.dialog.close()
        self.wait(lambda: not self.dialog.task.running)
        self.app.processEvents()
        self.assertFalse(owned.exists())
        self.assertFalse(self.dialog.isVisible())

    def test_task_deadline_stops_process(self):
        result = []
        self.dialog.task.finished.connect(result.append)
        self.dialog.task.start({"mode": "unknown"}, timeout_ms=1)
        owned = self.dialog.task.directory
        self.wait(lambda: bool(result))
        self.assertEqual(result[0]["reason"], "timeout")
        self.assertFalse(owned.exists())

    def test_old_queue_loads_and_main_window_enables_support_only_for_failure(self):
        state = self.root / "state"
        state.mkdir()
        old = asdict(self.job)
        old.pop("diagnostic")
        (state / "queue.json").write_text(json.dumps({"v": 1, "jobs": [old]}), encoding="utf-8")
        window = MainWindow(state)
        window.controller.timer.stop()
        try:
            window.table.selectRow(0)
            window.show_detail()
            self.assertTrue(window.support_button.isEnabled())
            window.controller.jobs[0].state = "completed"
            window.show_detail()
            self.assertFalse(window.support_button.isEnabled())
        finally:
            window.deleteLater()

    def test_compact_dialog_keeps_action_buttons_inside_client_area(self):
        self.dialog.resize(460, 360)
        self.dialog.show()
        self.app.processEvents()
        for button in self.dialog.findChildren(QPushButton):
            self.assertTrue(self.dialog.rect().contains(button.mapTo(self.dialog, button.rect().topLeft())))
            self.assertTrue(self.dialog.rect().contains(button.mapTo(self.dialog, button.rect().bottomRight())))
        self.assertGreater(self.dialog.preview.height(), 20)

    def test_update_status_does_not_start_download_or_install(self):
        dialog = UpdateDialog(auto_start=False)
        try:
            dialog.show_result({"status": "available", "version": "99.1.2"})
            self.assertIn("99.1.2", dialog.message.text())
            self.assertFalse(dialog.task.running)
            dialog.show_result({"status": "unavailable", "reason": "rate_limit"})
            self.assertIn("요청을 제한", dialog.message.text())
        finally:
            dialog.deleteLater()

    def test_maintainer_download_refuses_existing_directory(self):
        sentinel = self.root / "keep.mp4"
        sentinel.write_bytes(b"existing media")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/diagnose.py"), "download", "--url", "http://127.0.0.1:1/video.mp4", "--output", str(self.root)], capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(sentinel.read_bytes(), b"existing media")
        self.assertEqual(list(self.root.iterdir()), [sentinel])


if __name__ == "__main__":
    unittest.main()
