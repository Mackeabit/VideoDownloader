"""Durable mixed analysis results and atomic per-URL admission."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QObject, Signal, QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QComboBox
from video_downloader.errors import DownloadFailure
from video_downloader.gui import MainWindow, style
from video_downloader.intake import IntakeStore
from video_downloader.intake_ui import IntakeDialog
from video_downloader.queue import QueueController


class FakeTask(QObject):
    finished = Signal(dict)

    def __init__(self):
        super().__init__()
        self.running = False
        self.requests = []

    def start(self, request, timeout_ms=0):
        assert not self.running
        self.requests.append(request)
        self.running = True
        return True

    def finish(self, result):
        self.running = False
        self.finished.emit(result)

    def cancel(self):
        self.finish({"status": "error", "reason": "cancelled"})


class IntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        style(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = IntakeStore(self.root / "state/analysis.json")
        self.queue = QueueController(self.root / "state")
        self.task = FakeTask()
        self.dialog = IntakeDialog(self.store, lambda entries: self.queue.add_batch([
            (e.url, {"output_dir": e.output_dir, "max_height": e.max_height}) for e in entries]), task=self.task)

    def tearDown(self):
        self.dialog.reject()
        self.dialog.deleteLater()
        self.queue.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def pump(self):
        for _ in range(3):
            self.app.processEvents()

    def append(self, *names):
        self.store.append(["https://example.test/" + name for name in names], str(self.root / "media"))
        self.dialog.refresh()

    def mixed(self):
        self.append("known", "unknown", "failed")
        self.dialog.analyze_pending()
        self.assertEqual(len(self.task.requests), 1)
        self.assertEqual(self.task.requests[0]["mode"], "analyze")
        self.task.finish({"status": "found", "title": "Known", "heights": [720, 480]})
        self.pump()
        self.task.finish({"status": "found", "title": "Unknown", "heights": []})
        self.pump()
        self.task.finish({"status": "failed", "category": "access", "http_status": 403})
        self.pump()

    def test_mixed_results_quality_choices_atomic_admission_and_reanalysis(self):
        self.mixed()
        known = self.dialog.table.cellWidget(0, 3)
        self.assertIsInstance(known, QComboBox)
        known.setCurrentIndex(known.findData(480))
        unknown = self.dialog.table.cellWidget(1, 3)
        self.assertEqual(unknown.count(), 1)
        self.assertIsNone(unknown.currentData())
        self.assertIsNone(self.dialog.table.cellWidget(2, 3))
        self.assertIn("403", self.store.entries[2].reason)
        observed = []
        self.queue.changed.connect(lambda: observed.append(json.loads((self.root / "state/queue.json").read_text())))
        self.dialog.add_button.click()
        self.assertEqual([j.settings["max_height"] for j in self.queue.jobs], [480, None])
        self.assertEqual(len(observed), 1)
        self.assertEqual(len(observed[0]["jobs"]), 2)
        self.assertFalse(self.queue.running)
        self.assertEqual([e.status for e in self.store.entries], ["failed"])
        restored = IntakeStore(self.store.path)
        self.assertEqual(restored.entries[0].url, "https://example.test/failed")
        self.assertIn("403", restored.entries[0].reason)
        self.dialog.table.selectRow(0)
        self.dialog.retry_button.click()
        self.task.finish({"status": "found", "title": "Now available", "heights": [360]})
        self.assertEqual(self.store.entries[0].status, "ready")
        self.assertTrue(self.dialog.add_button.isEnabled())

    def test_failed_queue_commit_retains_choices_and_retry_never_duplicates(self):
        self.mixed()
        box = self.dialog.table.cellWidget(0, 3)
        box.setCurrentIndex(box.findData(480))
        before = self.store.path.read_bytes()
        with patch.object(self.queue, "save", return_value=False):
            self.dialog.add_button.click()
        self.assertEqual(self.queue.jobs, [])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertIn("선택은 유지", self.dialog.message.text())
        self.dialog.add_button.click()
        self.assertEqual(len(self.queue.jobs), 2)
        self.assertEqual(len(IntakeStore(self.store.path).entries), 1)

    def test_closing_cancels_active_analysis_and_preserves_every_url(self):
        self.append("first", "second")
        self.dialog.analyze_pending()
        self.dialog.reject()
        self.pump()
        self.assertFalse(self.task.running)
        self.assertEqual(len(self.task.requests), 1)
        restored = IntakeStore(self.store.path)
        self.assertEqual([e.status for e in restored.entries], ["cancelled", "pending"])
        self.assertEqual(len(restored.entries), 2)

    def test_transient_failure_is_not_permanent_unavailability(self):
        self.append("network")
        self.dialog.analyze_pending()
        self.task.finish({"status": "error", "reason": "timeout"})
        self.assertIn("불가로 확정된 것은 아닙니다", self.store.entries[0].reason)
        self.assertFalse(self.dialog.add_button.isEnabled())

    def test_inbox_write_failure_preserves_previous_file_and_memory(self):
        self.append("existing")
        before = self.store.path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(DownloadFailure):
                self.store.append(["https://example.test/new"], str(self.root / "media"))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(len(self.store.entries), 1)

    def test_interrupted_and_corrupt_inbox_are_not_silently_lost(self):
        self.append("existing")
        self.store.update(self.store.entries[0].id, status="analyzing")
        self.assertEqual(IntakeStore(self.store.path).entries[0].status, "cancelled")
        self.store.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(DownloadFailure):
            IntakeStore(self.store.path)
        self.assertEqual(self.store.path.read_text(), "broken")

    def test_main_has_no_quality_selector_and_failed_staging_keeps_input(self):
        window = MainWindow(self.root / "main")
        window.urls.setPlainText("https://example.test/new")
        self.assertFalse(window.findChildren(QComboBox))
        with patch.object(Path, "replace", side_effect=PermissionError("locked")), \
                patch("video_downloader.gui.QMessageBox.warning"):
            window.add_button.click()
        self.assertEqual(window.urls.toPlainText(), "https://example.test/new")
        self.assertEqual(window.controller.jobs, [])
        self.assertIsNone(window.intake_dialog)
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_invalid_url_does_not_prevent_other_rows_from_being_analyzed(self):
        self.store.append(["file:///private", "https://example.test/valid"], str(self.root / "media"))
        self.dialog.analyze_pending()
        self.assertEqual(self.store.entries[0].status, "failed")
        self.assertEqual(self.task.requests[0]["url"], "https://example.test/valid")
        self.task.finish({"status": "found", "heights": []})
        self.assertEqual(self.store.entries[1].status, "ready")

    def test_invalid_later_quality_cannot_partially_admit_batch(self):
        with self.assertRaises(DownloadFailure):
            self.queue.add_batch([("https://example.test/first", {"max_height": 360}),
                                  ("https://example.test/second", {"max_height": -1})])
        self.assertEqual(self.queue.jobs, [])
        self.assertFalse((self.queue.root / "queue.json").exists())

    def test_inbox_cleanup_failure_after_commit_is_visible_and_safe_to_retry(self):
        self.mixed()
        with patch.object(self.store, "remove", side_effect=DownloadFailure("filesystem", "locked")):
            self.dialog.add_button.click()
        self.assertEqual(len(self.queue.jobs), 2)
        self.assertIn("대기열에 2개 반영", self.dialog.message.text())
        self.dialog.add_button.click()
        self.assertEqual(len(self.queue.jobs), 2)
        self.assertEqual([e.status for e in self.store.entries], ["failed"])

    def test_analysis_worker_ignores_legacy_global_height_cap(self):
        from video_downloader import support_worker
        directory = self.root / "worker"
        directory.mkdir()
        (directory / "go").touch()
        (directory / "request.json").write_text(json.dumps({"mode": "analyze", "url": "https://example.test/video",
                                                          "settings": {"max_height": 480}}))
        with patch.object(support_worker, "probe_url", return_value={"status": "found", "heights": [1080]}) as probe:
            self.assertEqual(support_worker.main(directory), 0)
        self.assertEqual(probe.call_args.args[1], {"max_height": None})

    def test_restart_keeps_failed_rows_and_explicit_quality_choice(self):
        self.mixed()
        known = self.store.entries[0]
        self.store.update(known.id, max_height=480)
        restored = IntakeStore(self.store.path)
        self.assertEqual(restored.entries[0].max_height, 480)
        self.assertEqual(restored.entries[2].status, "failed")

    def test_unchecked_success_is_retained_alongside_failures(self):
        self.mixed()
        self.store.update(self.store.entries[0].id, checked=False, max_height=480)
        self.dialog.refresh()
        self.dialog.add_button.click()
        self.assertEqual([j.url for j in self.queue.jobs], ["https://example.test/unknown"])
        self.assertEqual([e.status for e in self.store.entries], ["ready", "failed"])
        self.assertEqual(IntakeStore(self.store.path).entries[0].max_height, 480)


if __name__ == "__main__":
    unittest.main()
