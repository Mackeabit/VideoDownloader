"""Durable mixed analysis results, quality choices and atomic per-URL admission."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QObject, Signal, QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from video_downloader.errors import DownloadFailure
from video_downloader.gui import MainWindow, style
from video_downloader.intake import IntakeStore, download_options
from video_downloader.intake_ui import IntakeController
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
        self.queue.timer.stop()
        self.task = FakeTask()
        self.intake = IntakeController(self.store, lambda entries: self.queue.add_batch([
            (e.url, download_options(e)) for e in entries]), task=self.task)

    def tearDown(self):
        self.intake.shutdown()
        self.intake.deleteLater()
        self.queue.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def pump(self):
        for _ in range(3):
            self.app.processEvents()

    def append(self, *names):
        self.store.append(["https://example.test/" + name for name in names], str(self.root / "media"))

    def ready_ids(self):
        return {e.id for e in self.store.entries if e.status == "ready"}

    def mixed(self):
        self.append("known", "unknown", "failed")
        self.intake.analyze_pending()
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
        known, unknown, failed = self.store.entries
        self.assertEqual((known.status, known.heights, known.max_height), ("ready", [480, 720], None))
        self.assertEqual((unknown.status, unknown.heights), ("ready", []))
        self.assertIn("403", failed.reason)
        self.intake.choose(known.id, 480)
        observed = []
        self.queue.changed.connect(lambda: observed.append(json.loads((self.root / "state/queue.json").read_text(encoding="utf-8"))))
        self.assertEqual(self.intake.admit_ids(self.ready_ids()), 2)
        self.assertEqual([j.settings["max_height"] for j in self.queue.jobs], [480, None])
        self.assertEqual(len(observed), 1)
        self.assertEqual(len(observed[0]["jobs"]), 2)
        self.assertFalse(self.queue.running)
        self.assertEqual([e.status for e in self.store.entries], ["failed"])
        restored = IntakeStore(self.store.path)
        self.assertEqual(restored.entries[0].url, "https://example.test/failed")
        self.assertIn("403", restored.entries[0].reason)
        self.intake.retry({restored.entries[0].id})
        self.task.finish({"status": "found", "title": "Now available", "heights": [360]})
        self.assertEqual(self.store.entries[0].status, "ready")

    def test_failed_queue_commit_retains_choices_and_retry_never_duplicates(self):
        self.mixed()
        self.intake.choose(self.store.entries[0].id, 480)
        before = self.store.path.read_bytes()
        with patch.object(self.queue, "save", return_value=False):
            self.assertIsNone(self.intake.admit_ids(self.ready_ids()))
        self.assertEqual(self.queue.jobs, [])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertIn("선택은 유지", self.intake.last_message)
        self.assertEqual(self.intake.admit_ids(self.ready_ids()), 2)
        self.assertEqual(len(self.queue.jobs), 2)
        self.assertEqual(len(IntakeStore(self.store.path).entries), 1)

    def test_closing_cancels_active_analysis_and_preserves_every_url(self):
        self.append("first", "second")
        self.intake.analyze_pending()
        self.intake.shutdown()
        self.pump()
        self.assertFalse(self.task.running)
        self.assertEqual(len(self.task.requests), 1)
        restored = IntakeStore(self.store.path)
        self.assertEqual([e.status for e in restored.entries], ["cancelled", "pending"])
        self.assertEqual(len(restored.entries), 2)

    def test_mp3_choice_is_kept_through_analysis_unless_the_video_is_silent(self):
        self.append("song", "silent", "unknown")
        self.intake.choose_all(True)
        self.assertEqual([e.mp3 for e in self.store.entries], [True, True, True])
        self.intake.analyze_pending()
        self.task.finish({"status": "found", "title": "Song", "heights": [720], "audio": True})
        self.pump()
        self.task.finish({"status": "found", "title": "Silent", "heights": [720], "audio": False})
        self.pump()
        self.task.finish({"status": "found", "title": "Plain file", "heights": [], "audio": None})
        self.pump()
        self.assertEqual([(e.audio, e.mp3) for e in self.store.entries], [(True, True), (False, False), (None, True)])
        # Choice and analysis survive a restart.
        self.assertEqual([(e.audio, e.mp3) for e in IntakeStore(self.store.path).entries],
                         [(True, True), (False, False), (None, True)])
        self.assertEqual(self.intake.admit_ids(self.ready_ids()), 3)
        self.assertEqual([(j.settings.get("audio_format"), j.settings["max_height"]) for j in self.queue.jobs],
                         [("mp3", None), (None, None), ("mp3", None)])

    def test_choosing_mp3_keeps_the_height_for_switching_back(self):
        self.append("song")
        identity = self.store.entries[0].id
        self.store.update(identity, status="ready", heights=[1080, 720], audio=True)
        self.intake.choose(identity, 720)
        self.intake.choose(identity, "mp3")
        self.assertEqual((self.store.entries[0].mp3, self.store.entries[0].max_height), (True, 720))
        self.intake.choose(identity, None)
        self.assertEqual((self.store.entries[0].mp3, self.store.entries[0].max_height), (False, None))

    def test_analysis_files_from_1_1_0_load_and_invalid_audio_fields_are_refused(self):
        self.append("old")
        record = json.loads(self.store.path.read_text(encoding="utf-8"))
        for key in ("audio", "mp3"):
            del record["entries"][0][key]
        self.store.path.write_text(json.dumps(record), encoding="utf-8")
        entry = IntakeStore(self.store.path).entries[0]
        self.assertEqual((entry.audio, entry.mp3), (None, False))
        for bad in ({"audio": 1}, {"mp3": "yes"}, {"audio": False, "mp3": True}):
            record["entries"][0].update({"audio": None, "mp3": False, **bad})
            self.store.path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(DownloadFailure, msg=bad):
                IntakeStore(self.store.path)

    def test_transient_failure_is_not_permanent_unavailability(self):
        self.append("network")
        self.intake.analyze_pending()
        self.task.finish({"status": "error", "reason": "timeout"})
        self.assertIn("불가로 확정된 것은 아닙니다", self.store.entries[0].reason)
        self.assertEqual(self.ready_ids(), set())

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
        self.assertEqual(self.store.path.read_text(encoding="utf-8"), "broken")

    def test_main_failed_staging_keeps_input_and_starts_nothing(self):
        window = MainWindow(self.root / "main")
        window.controller.timer.stop()
        window.urls.setPlainText("https://example.test/new")
        with patch.object(Path, "replace", side_effect=PermissionError("locked")), \
                patch("video_downloader.gui.QMessageBox.warning") as warning:
            window.add_button.click()
            warning.assert_called_once()
        self.assertEqual(window.urls.toPlainText(), "https://example.test/new")
        self.assertEqual(window.controller.jobs, [])
        self.assertEqual(window.intake_store.entries, [])
        self.assertFalse(window.intake.busy)
        self.assertFalse(window.intake_dialog.isVisible())
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_invalid_url_does_not_prevent_other_rows_from_being_analyzed(self):
        self.store.append(["file:///private", "https://example.test/valid"], str(self.root / "media"))
        self.intake.analyze_pending()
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
            self.assertEqual(self.intake.admit_ids(self.ready_ids()), 2)
        self.assertEqual(len(self.queue.jobs), 2)
        self.assertIn("대기열에 2개 반영", self.intake.last_message)
        self.intake.admit_ids(self.ready_ids())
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

    def test_admitting_one_row_keeps_other_ready_rows_and_their_choice(self):
        self.mixed()
        known, unknown, _ = self.store.entries
        self.intake.choose(known.id, 480)
        self.assertEqual(self.intake.admit_ids({unknown.id}), 1)
        self.assertEqual([j.url for j in self.queue.jobs], ["https://example.test/unknown"])
        self.assertEqual([e.status for e in self.store.entries], ["ready", "failed"])
        self.assertEqual(IntakeStore(self.store.path).entries[0].max_height, 480)

    def test_analysis_never_downloads_by_itself_and_preselects_the_best(self):
        self.append("first")
        self.intake.analyze_pending()
        self.task.finish({"status": "found", "heights": [1080, 720, 480]})
        self.assertEqual(self.queue.jobs, [])
        self.assertEqual((self.store.entries[0].status, self.store.entries[0].max_height), ("ready", None))

    def test_reanalysis_keeps_a_choice_that_is_still_offered(self):
        self.append("first")
        self.intake.analyze_pending()
        self.task.finish({"status": "found", "heights": [1080, 720, 480]})
        self.intake.choose(self.store.entries[0].id, 720)
        self.intake.retry({self.store.entries[0].id})
        self.task.finish({"status": "found", "heights": [1080, 720]})
        self.assertEqual(self.store.entries[0].max_height, 720)
        self.intake.retry({self.store.entries[0].id})
        self.task.finish({"status": "found", "heights": [1080]})
        self.assertIsNone(self.store.entries[0].max_height)

    def test_retry_while_busy_waits_for_current_analysis(self):
        self.append("first", "second")
        self.intake.analyze_pending()
        self.task.finish({"status": "failed", "category": "network"})
        self.pump()
        self.assertEqual(self.store.entries[0].status, "failed")
        self.assertTrue(self.task.running)
        self.intake.retry({self.store.entries[0].id})
        self.assertEqual(self.store.entries[0].status, "pending")
        self.task.finish({"status": "found", "heights": []})
        self.pump()
        self.assertEqual([r["url"] for r in self.task.requests],
                         ["https://example.test/first", "https://example.test/second", "https://example.test/first"])

    def test_failed_removal_keeps_the_row_scheduled(self):
        self.append("first", "second")
        self.intake.analyze_pending()
        second = self.store.entries[1]
        with patch.object(self.store, "commit", side_effect=DownloadFailure("filesystem", "locked")):
            self.assertIsNone(self.intake.remove({second.id}))
        self.assertIn(second.id, [e.id for e in self.store.entries])
        self.task.finish({"status": "found", "heights": []})
        self.pump()
        self.assertEqual([r["url"] for r in self.task.requests],
                         ["https://example.test/first", "https://example.test/second"])

    def test_result_that_could_not_be_saved_leaves_a_row_that_can_be_retried(self):
        from video_downloader.intake_ui import IntakeDialog
        dialog = IntakeDialog(self.intake, self.intake.admit_ids)
        self.append("first")
        self.intake.analyze_pending()
        identity = self.store.entries[0].id
        with patch.object(self.store, "commit", side_effect=DownloadFailure("filesystem", "locked")):
            self.task.finish({"status": "found", "heights": [720]})
        self.assertEqual(self.store.entries[0].status, "analyzing")
        self.assertFalse(self.intake.busy)
        row = dialog.row(identity)
        self.assertEqual(set(row.buttons), {"retry", "remove"})
        self.assertIn("저장하지 못해", row.detail.full)
        self.assertIn("실패·중단 1", dialog.counts.text())
        row.button("retry").click()
        self.assertTrue(self.task.running)
        self.task.finish({"status": "found", "heights": [720]})
        self.assertEqual(self.store.entries[0].status, "ready")
        dialog.deleteLater()

    def test_a_cap_at_the_best_height_downloads_the_best(self):
        # 1.0.0 offered the best height itself as a cap; the analysis window shows that as "best".
        self.append("legacy")
        self.store.update(self.store.entries[0].id, status="ready", heights=[720, 1080], max_height=1080)
        self.assertEqual(self.intake.admit_ids(self.ready_ids()), 1)
        self.assertIsNone(self.queue.jobs[0].settings["max_height"])
        # A lower choice that becomes the best after re-analysis also means "best".
        self.append("again")
        self.intake.analyze_pending()
        self.task.finish({"status": "found", "heights": [1080, 720, 480]})
        self.intake.choose(self.store.entries[0].id, 720)
        self.intake.retry({self.store.entries[0].id})
        self.task.finish({"status": "found", "heights": [720, 480]})
        self.assertIsNone(self.store.entries[0].max_height)

    def test_row_being_analyzed_is_not_removed(self):
        self.append("first", "second")
        self.intake.analyze_pending()
        first, second = self.store.entries
        self.assertEqual(self.intake.remove({first.id, second.id}), 1)
        self.assertEqual([e.id for e in self.store.entries], [first.id])


if __name__ == "__main__":
    unittest.main()
