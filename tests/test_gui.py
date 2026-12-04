"""Analyzed-candidate admission failures and compact layouts in isolated state."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit
from video_downloader.gui import MainWindow, style
from video_downloader.queue import QueueController
from video_downloader.intake import Candidate


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        style(cls.app)
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.window = MainWindow(self.root / "state")
        self.window.controller.timer.stop()
        self.window.destination.setText(str(self.root / "media"))
        self.window.urls.setPlainText("https://example.test/new")

    def tearDown(self):
        # Never close/save a synthetic active job or leave callbacks for shutdown.
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def pump(self):
        for _ in range(3):
            self.app.processEvents()

    def admit_new(self):
        # Analysis/dialog behavior is exercised in test_intake; these checks focus
        # on the queue commit boundary and main-window reactions.
        return self.window.commit_candidates([Candidate("fixture", "https://example.test/new",
                                                        self.window.destination.text(), status="ready")])

    def seed(self):
        controller = self.window.controller
        controller.add(["https://example.test/finished", "https://example.test/partial"],
                       {"output_dir": self.window.destination.text()})
        controller.jobs[0].state = "completed"
        controller.jobs[1].state = "cancelled"
        controller.save()
        self.window.refresh()
        self.window.table.selectRow(1)
        return controller

    def test_failed_first_write_never_starts_worker(self):
        controller = self.window.controller
        controller.running = True
        changes, observations = [], []
        controller.changed.connect(lambda: changes.append(True))
        controller.problem.connect(lambda _: observations.append(len(controller.jobs)))
        with patch.object(Path, "write_text", side_effect=PermissionError("read only")), \
                patch.object(controller, "_next") as start:
            self.admit_new()
            start.assert_not_called()
        self.assertEqual(controller.jobs, [])
        self.assertIsNone(controller.process)
        self.assertEqual(changes, [])
        self.assertEqual(observations, [0])
        self.assertFalse((controller.root / "queue.json").exists())
        self.assertFalse(self.window.preferences.exists())
        self.assertEqual(self.window.urls.toPlainText(), "https://example.test/new")
        self.assertIn("대기열 저장 실패", self.window.statusBar().currentMessage())
        self.assertNotIn("추가됨", self.window.statusBar().currentMessage())

    def test_failed_replace_preserves_queue_selection_media_and_restart(self):
        controller = self.seed()
        original = controller.jobs
        selected = self.window.selected_ids()
        queue_before = (controller.root / "queue.json").read_bytes()
        media = self.root / "media"
        media.mkdir()
        files = [media / name for name in ("complete.mp4", "partial.mp4.part", "partial.mp4.ytdl")]
        for path in files:
            path.write_bytes(b"existing media and resume state")
        snapshots = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
        controller.running = True
        controller.active = original[1]
        seen = []
        controller.problem.connect(lambda _: seen.append(controller.jobs is original))
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")), \
                patch.object(controller, "_next") as start:
            self.admit_new()
            start.assert_not_called()
        self.assertIs(controller.jobs, original)
        self.assertIs(controller.active, original[1])
        self.assertEqual(seen, [True])
        self.assertEqual((controller.root / "queue.json").read_bytes(), queue_before)
        self.assertEqual(self.window.selected_ids(), selected)
        self.assertEqual(self.window.table.rowCount(), 2)
        self.assertEqual(self.window.urls.toPlainText(), "https://example.test/new")
        self.assertIn("대기열 저장 실패", self.window.statusBar().currentMessage())
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in files], snapshots)
        restored = QueueController(controller.root)
        restored.timer.stop()
        self.addCleanup(restored.deleteLater)
        self.assertEqual([j.id for j in restored.jobs], [j.id for j in original])

    def test_success_commits_before_ui_signal_and_worker_start(self):
        controller = self.window.controller
        controller.running = True
        observations = []

        def observe():
            saved = json.loads((controller.root / "queue.json").read_text(encoding="utf-8"))
            observations.append(([j.id for j in controller.jobs], [j["id"] for j in saved["jobs"]]))

        controller.changed.connect(observe)
        with patch.object(controller, "_next", side_effect=observe) as start:
            self.admit_new()
            start.assert_called_once()
        self.assertEqual(len(observations), 2)
        self.assertTrue(all(memory == disk and len(disk) == 1 for memory, disk in observations))
        self.assertIn("1개 추가됨", self.window.statusBar().currentMessage())

    def test_failed_add_can_be_retried_without_duplicate(self):
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")):
            self.admit_new()
        self.admit_new()
        self.assertEqual(len(self.window.controller.jobs), 1)
        saved = json.loads((self.window.controller.root / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved["jobs"]), 1)
        self.assertIn("1개 추가됨", self.window.statusBar().currentMessage())

    def test_duplicate_add_does_not_write_or_launch(self):
        self.admit_new()
        controller = self.window.controller
        controller.running = True
        with patch.object(controller, "save") as save, patch.object(controller, "_next") as start:
            self.assertEqual(controller.add(["https://example.test/new"],
                                           {"output_dir": self.window.destination.text()}), 0)
            save.assert_not_called()
            start.assert_not_called()

    def test_preferences_failure_does_not_hide_committed_queue(self):
        original_write = Path.write_text

        def write(path, *args, **kwargs):
            if path == self.window.preferences:
                raise PermissionError("preferences locked")
            return original_write(path, *args, **kwargs)

        with patch.object(Path, "write_text", new=write):
            self.admit_new()
        self.assertEqual(len(self.window.controller.jobs), 1)
        self.assertIn("1개 추가됨", self.window.statusBar().currentMessage())
        self.assertIn("기본 설정 저장 실패", self.window.statusBar().currentMessage())
        saved = json.loads((self.window.controller.root / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][0]["url"], "https://example.test/new")

    def test_failed_retry_preserves_disk_and_does_not_schedule(self):
        controller = self.seed()
        before = (controller.root / "queue.json").read_bytes()
        original = controller.jobs
        controller.running = True
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")), \
                patch.object(controller, "_next") as start:
            self.assertIsNone(controller.retry({original[1].id}))
            start.assert_not_called()
        self.assertIs(controller.jobs, original)
        self.assertEqual(original[1].state, "cancelled")
        self.assertEqual((controller.root / "queue.json").read_bytes(), before)
        controller.running = False
        self.assertEqual(controller.retry({original[1].id}), 1)
        self.assertEqual(controller.jobs[1].state, "queued")

    def test_failed_waiting_cancel_preserves_record_and_pauses(self):
        self.admit_new()
        controller = self.window.controller
        original = controller.jobs
        before = (controller.root / "queue.json").read_bytes()
        controller.running = True
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")):
            controller.cancel({original[0].id})
        self.assertIs(controller.jobs, original)
        self.assertEqual(original[0].state, "queued")
        self.assertFalse(controller.running)
        self.assertIsNone(controller.process)
        self.assertEqual((controller.root / "queue.json").read_bytes(), before)

    def test_failed_start_save_never_launches_worker(self):
        self.admit_new()
        controller = self.window.controller
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")), \
                patch("video_downloader.queue.QProcess") as process:
            controller.start()
            process.assert_not_called()
        self.assertFalse(controller.running)
        self.assertIsNone(controller.active)
        self.assertEqual(controller.jobs[0].state, "queued")

    def test_save_failure_does_not_prevent_active_cancellation(self):
        controller = self.seed()
        controller.active = controller.jobs[0]
        controller.active.state = "downloading"
        controller.jobs[1].state = "queued"
        controller.directory = self.root / "owned-worker"
        controller.directory.mkdir()
        controller.running = True
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")):
            controller.cancel({j.id for j in controller.jobs})
        self.assertTrue((controller.directory / "cancel").is_file())
        self.assertEqual(controller.active.state, "cancelling")
        self.assertIsNotNone(controller.cancel_time)
        self.assertEqual(controller.jobs[1].state, "queued")
        self.assertFalse(controller.running)

    def test_failed_terminal_save_stops_next_job_and_keeps_media(self):
        self.admit_new()
        controller = self.window.controller
        output = self.root / "finished.mp4"
        output.write_bytes(b"verified synthetic output")
        controller.active = controller.jobs[0]
        controller.result = {"state": "completed", "path": str(output),
                             "media": {"width": 640, "height": 360}, "route": "native"}
        controller.running = True
        with patch.object(Path, "replace", side_effect=PermissionError("queue locked")), \
                patch.object(controller, "_poll"), patch("video_downloader.queue.QTimer.singleShot"):
            controller._finished(0, None)
        self.assertFalse(controller.running)
        self.assertIsNone(controller.active)
        self.assertEqual(controller.jobs[0].state, "completed")
        self.assertEqual(output.read_bytes(), b"verified synthetic output")

    def test_about_is_available_in_small_window_and_contains_license(self):
        self.window.show()
        self.window.resize(760, 440)
        self.pump()
        self.assertTrue(self.window.about_button.isVisible())
        observed = []

        def inspect_dialog():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QDialog):
                observed.append(dialog.findChild(QPlainTextEdit).toPlainText())
                dialog.accept()

        QTimer.singleShot(10, inspect_dialog)
        self.window.about_button.click()
        self.assertEqual(len(observed), 1)
        self.assertIn("GNU GENERAL PUBLIC LICENSE", observed[0])
        self.assertIn("Version 3, 29 June 2007", observed[0])
        self.assertIn("Microsoft WebView2 SDK", observed[0])

    def assert_usable(self, width, height):
        self.pump()
        window = self.window
        self.assertLessEqual(window.width(), width)
        self.assertLessEqual(window.height(), height)
        self.assertGreaterEqual(window.table.viewport().height(), 2 * window.table.rowHeight(0))
        widgets = [window.composer_toggle, window.add_button, window.start_button, window.pause_button,
                   window.cancel_button, window.retry_button, window.remove_selected_button,
                   window.clear_completed_button, window.details_toggle, window.about_button, window.table]
        if window.composer_toggle.isChecked():
            widgets += [window.urls, window.destination, window.analysis_button]
        if window.details_toggle.isChecked():
            widgets.append(window.details)
        for widget in widgets:
            with self.subTest(widget=widget.accessibleName() or widget.objectName() or type(widget).__name__):
                self.assertTrue(widget.isVisible())
                top_left = widget.mapTo(window, QPoint(0, 0))
                self.assertTrue(window.rect().contains(top_left))
                self.assertTrue(window.rect().contains(top_left + QPoint(widget.width() - 1, widget.height() - 1)))

    def test_small_windows_keep_multiple_rows_and_controls_visible(self):
        self.seed()
        self.window.show()
        for width, height in ((1120, 800), (880, 650), (800, 520), (760, 440)):
            with self.subTest(size=(width, height)):
                self.window.resize(width, height)
                self.assert_usable(width, height)

    def test_compact_details_and_input_toggle_preserve_content_and_selection(self):
        controller = self.seed()
        before = (controller.root / "queue.json").read_bytes()
        selected = self.window.selected_ids()
        self.window.resize(760, 440)
        self.window.show()
        self.pump()
        self.window.details_toggle.click()
        self.assertFalse(self.window.composer_toggle.isChecked())
        self.assertTrue(self.window.details.toPlainText())
        self.assert_usable(760, 440)
        self.window.composer_toggle.click()
        self.assertFalse(self.window.details_toggle.isChecked())
        self.assert_usable(760, 440)
        self.assertEqual(self.window.urls.toPlainText(), "https://example.test/new")
        self.assertEqual(self.window.selected_ids(), selected)
        self.assertEqual((controller.root / "queue.json").read_bytes(), before)

    def test_resize_from_expanded_details_keeps_compact_table_usable(self):
        self.seed()
        self.window.resize(1120, 800)
        self.window.show()
        self.window.details_toggle.click()
        self.assertTrue(self.window.composer_toggle.isChecked())
        self.window.resize(760, 440)
        self.assert_usable(760, 440)
        self.assertTrue(self.window.details_toggle.isChecked())
        self.assertFalse(self.window.composer_toggle.isChecked())

    def test_empty_state_disappears_on_add(self):
        self.window.show()
        self.pump()
        self.assertTrue(self.window.empty_state.isVisible())
        self.admit_new()
        self.assertFalse(self.window.empty_state.isVisible())
        self.assertEqual(self.window.table.rowCount(), 1)

    def test_unreadable_analysis_is_moved_aside_only_after_confirmation(self):
        from PySide6.QtWidgets import QMessageBox
        from video_downloader.errors import CorruptState
        path = self.root / "state" / "analysis.json"
        path.write_text("{broken", encoding="utf-8")
        with patch("video_downloader.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            with self.assertRaises(CorruptState):
                self.window._analysis_store()
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")
        with patch("video_downloader.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            store = self.window._analysis_store()
        self.assertEqual(store.entries, [])
        backups = list(path.parent.glob("analysis.unreadable-*.json"))
        self.assertEqual([b.read_text(encoding="utf-8") for b in backups], ["{broken"])

    def test_silent_media_is_described_without_claiming_audio(self):
        controller = self.window.controller
        controller.add(["https://example.test/silent"], {"output_dir": str(self.root / "media")})
        job = controller.jobs[0]
        job.state, job.path = "completed", str(self.root / "media" / "silent.mp4")
        job.media = {"width": 160, "height": 90, "duration": 1.0, "size": 1024, "container": "mov,mp4", "audio": False}
        self.window.refresh()
        self.window.table.selectRow(0)
        self.pump()
        self.window.show_detail()
        self.assertIn("음성 없는 영상", self.window.details.toPlainText())


if __name__ == "__main__":
    unittest.main()
