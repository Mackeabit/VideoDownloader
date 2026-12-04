"""Queue admission failures, the analysis window, row actions, filters and compact layouts in isolated state."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import PropertyMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox, QPlainTextEdit
from video_downloader.gui import MainWindow, describe, style
from video_downloader.intake_ui import IntakeController
from video_downloader.queue import QueueController
from video_downloader.intake import Candidate
from video_downloader.rows import ROW_HEIGHT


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
        # Admission normally starts downloading; these tests never launch workers.
        self.window.start_after_admission = False
        self.window.destination.set_path(str(self.root / "media"))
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
        # Analysis behavior is exercised in test_intake; these checks focus on the
        # queue commit boundary and main-window reactions.
        return self.window.commit_candidates([Candidate("fixture", "https://example.test/new",
                                                        self.window.destination.path(), status="ready")])

    def seed(self):
        controller = self.window.controller
        controller.add(["https://example.test/finished", "https://example.test/partial"],
                       {"output_dir": self.window.destination.path()})
        controller.jobs[0].state = "completed"
        controller.jobs[1].state = "cancelled"
        controller.save()
        self.window.refresh()
        self.window.select_jobs({controller.jobs[1].id})
        return controller

    def test_failed_first_write_never_starts_worker(self):
        controller = self.window.controller
        controller.running = True
        preferences = self.window.preferences.read_bytes()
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
        self.assertEqual(self.window.preferences.read_bytes(), preferences)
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
        self.assertEqual(self.window.list.count(), 2)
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

    def test_admission_starts_downloads_unless_paused_by_user(self):
        self.window.start_after_admission = True
        controller = self.window.controller
        with patch.object(controller, "start") as start:
            self.admit_new()
            start.assert_called_once()
        self.window.pause_downloads()
        with patch.object(controller, "start") as start:
            self.window.commit_candidates([Candidate("second", "https://example.test/second",
                                                     self.window.destination.path(), status="ready")])
            start.assert_not_called()
        self.assertEqual(len(controller.jobs), 2)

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
                                           {"output_dir": self.window.destination.path()}), 0)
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

    def test_preferences_are_saved_on_change_and_restored(self):
        self.window.destination.set_path(str(self.root / "other"))
        saved = json.loads(self.window.preferences.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"output_dir": str(self.root / "other")})
        again = MainWindow(self.root / "state")
        again.controller.timer.stop()
        self.addCleanup(again.deleteLater)
        self.assertEqual(again.destination.path(), str(self.root / "other"))

    def test_invalid_or_old_preferences_fall_back_to_defaults(self):
        # 1.1 drafts stored a default quality and an automatic-download switch; both are ignored now.
        self.window.preferences.write_text(json.dumps({"output_dir": 3, "default_height": 480, "auto_start": True}), encoding="utf-8")
        again = MainWindow(self.root / "state")
        again.controller.timer.stop()
        self.addCleanup(again.deleteLater)
        self.assertTrue(again.destination.path().endswith("VideoDownloader"))
        self.assertFalse(hasattr(again, "auto_start") or hasattr(again, "default_quality"))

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
        self.assertGreaterEqual(window.list.viewport().height(), 2 * ROW_HEIGHT)
        widgets = [window.urls, window.add_button, window.destination, *window.tabs.values(), window.remove_selected_button, window.clear_completed_button,
                   window.open_button, window.update_button, window.about_button, window.list]
        widgets.append(window.pause_button if window.controller.running else window.start_button)
        for widget in widgets:
            with self.subTest(widget=widget.accessibleName() or widget.objectName() or type(widget).__name__):
                self.assertTrue(widget.isVisible())
                top_left = widget.mapTo(window, QPoint(0, 0))
                self.assertTrue(window.rect().contains(top_left))
                self.assertTrue(window.rect().contains(top_left + QPoint(widget.width() - 1, widget.height() - 1)))
        for key in window.order[:2]:
            row = window.row(*key)
            for button in row.buttons.values():
                with self.subTest(row=key, button=button.text()):
                    corner = button.mapTo(window.list.viewport(), QPoint(button.width() - 1, button.height() - 1))
                    self.assertTrue(window.list.viewport().rect().contains(corner))

    def test_small_windows_keep_multiple_rows_and_controls_visible(self):
        controller = self.seed()
        controller.jobs[0].state = "queued"
        self.window.refresh()
        self.window.show()
        for width, height in ((1120, 800), (880, 650), (800, 520), (760, 440)):
            with self.subTest(size=(width, height)):
                self.window.resize(width, height)
                self.assert_usable(width, height)

    def test_filters_show_matching_rows_and_keep_state(self):
        controller = self.seed()
        before = (controller.root / "queue.json").read_bytes()
        self.window.show()
        self.assertEqual(self.window.tabs["all"].text(), "전체 2")
        self.assertEqual(self.window.tabs["done"].text(), "완료 1")
        self.assertEqual(self.window.tabs["problem"].text(), "실패·중단 1")
        self.window.tabs["done"].click()
        self.assertEqual(self.window.order, [("job", controller.jobs[0].id)])
        self.window.tabs["active"].click()
        self.assertEqual(self.window.order, [])
        self.pump()
        self.assertTrue(self.window.empty_state.isVisible())
        self.window.tabs["all"].click()
        self.assertEqual(len(self.window.order), 2)
        self.assertEqual(self.window.urls.toPlainText(), "https://example.test/new")
        self.assertEqual((controller.root / "queue.json").read_bytes(), before)

    def test_row_actions_follow_job_state(self):
        controller = self.seed()
        completed, cancelled = controller.jobs
        self.assertEqual(set(self.window.row("job", completed.id).buttons), {"open", "folder"})
        self.assertEqual(set(self.window.row("job", cancelled.id).buttons), {"retry", "remove"})
        with patch.object(controller, "start") as start:
            self.window.row("job", cancelled.id).button("retry").click()
            start.assert_called_once()
        self.assertEqual(controller.jobs[1].state, "queued")
        self.assertEqual(set(self.window.row("job", cancelled.id).buttons), {"cancel"})
        self.window.row("job", cancelled.id).button("cancel").click()
        self.assertEqual(controller.jobs[1].state, "cancelled")
        controller.jobs[1].state, controller.jobs[1].detail = "failed", "[access] 서버가 거부했습니다."
        self.window.refresh()
        row = self.window.row("job", cancelled.id)
        self.assertEqual(set(row.buttons), {"retry", "support"})
        self.assertEqual(row.detail.full, "서버가 거부했습니다.")
        self.assertIn("[access] 서버가 거부했습니다.", row.toolTip())
        controller.jobs[1].detail = "ERROR: [generic] HTTP Error 404: Not Found"
        controller.jobs[1].diagnostic = {"category": "access", "http_status": 404}
        self.window.refresh()
        self.assertEqual(row.detail.full, "주소에 접근할 수 없습니다 (HTTP 404)")
        controller.jobs[1].diagnostic = {"category": "network"}
        self.window.refresh()
        self.assertEqual(row.detail.full, "네트워크 연결을 확인해 주세요")

    def test_clicking_row_text_selects_the_row(self):
        controller = self.seed()
        self.window.show()
        self.pump()
        row = self.window.row("job", controller.jobs[0].id)
        QTest.mouseClick(row.title, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.selected_ids(), {controller.jobs[0].id})
        QTest.mouseClick(self.window.row("job", controller.jobs[1].id).detail, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.window.selected_ids(), {j.id for j in controller.jobs})

    def test_active_job_cannot_be_removed_by_selection(self):
        controller = self.seed()
        controller.active = controller.jobs[1]
        controller.jobs[1].state = "downloading"
        self.window.refresh()
        self.window.select_jobs({controller.jobs[1].id})
        self.assertFalse(self.window.remove_selected_button.isEnabled())
        self.window.select_jobs({j.id for j in controller.jobs})
        self.assertTrue(self.window.remove_selected_button.isEnabled())
        self.window.remove_selected_button.click()
        self.assertEqual([j.id for j in controller.jobs], [controller.active.id])
        controller.active = None

    def test_enter_adds_links_to_analysis_and_clears_input(self):
        requests = []
        with patch.object(self.window.intake.task, "start", side_effect=lambda request, **_: requests.append(request)):
            self.window.urls.setFocus()
            QTest.keyClick(self.window.urls, Qt.Key.Key_Return)
        self.assertEqual(self.window.urls.toPlainText(), "")
        self.assertEqual([e.url for e in self.window.intake_store.entries], ["https://example.test/new"])
        self.assertEqual(requests, [{"mode": "analyze", "url": "https://example.test/new"}])
        # Analysis happens in its own window; the download list only gets admitted videos.
        dialog = self.window.intake_dialog
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.window.order, [])
        self.assertEqual(set(dialog.row(self.window.intake_store.entries[0].id).buttons), {"cancel"})
        self.assertFalse(dialog.admit_button.isEnabled())

    def test_analysis_window_offers_found_qualities_and_downloads_at_once(self):
        store = self.window.intake_store
        store.append(["https://example.test/clip", "https://example.test/broken"], self.window.destination.path())
        clip, broken = store.entries
        store.update(clip.id, status="ready", title="클립", reason="", heights=[1080, 720, 360], max_height=None)
        store.update(broken.id, status="failed", reason="페이지에서 영상을 찾지 못했습니다.")
        self.window.refresh()
        self.assertTrue(self.window.review_button.isVisibleTo(self.window))
        self.assertIn("준비 1", self.window.review_button.text())
        self.assertEqual(self.window.order, [])
        self.window.review_button.click()
        dialog = self.window.intake_dialog
        self.assertTrue(dialog.isVisible())
        box = dialog.row(clip.id).quality
        # MP3 is the last item, below a separator, while analysis has not said the video is silent.
        self.assertEqual([box.itemText(i) for i in range(box.count())], ["최고 화질 (1080p)", "720p", "360p", "", "MP3 · 음성만"])
        self.assertIsNone(box.currentData())
        box.setCurrentIndex(box.findData(720))
        self.assertEqual(store.entries[0].max_height, 720)
        self.assertEqual(set(dialog.row(broken.id).buttons), {"retry", "remove"})
        self.assertIn("실패·중단 1", dialog.counts.text())
        # Taking a video starts it at once, even after an earlier "stop after this video".
        self.window.start_after_admission = True
        self.window.pause_downloads()
        with patch.object(self.window.controller, "start") as start:
            dialog.admit_button.click()
            start.assert_called_once()
        job = self.window.controller.jobs[0]
        self.assertEqual(job.settings["max_height"], 720)
        self.assertEqual(self.window.order, [("job", job.id)])
        self.assertTrue(dialog.isVisible())
        dialog.row(broken.id).button("remove").click()
        self.assertEqual(store.entries, [])
        self.assertFalse(dialog.isVisible())
        self.assertFalse(self.window.review_button.isVisibleTo(self.window))

    def test_unknown_height_offers_only_the_original(self):
        store = self.window.intake_store
        store.append(["https://example.test/clip"], self.window.destination.path())
        store.update(store.entries[0].id, status="ready", title="클립", reason="", heights=[], max_height=None, audio=False)
        self.window.show_intake()
        box = self.window.intake_dialog.row(store.entries[0].id).quality
        self.assertEqual([box.itemText(i) for i in range(box.count())], ["원본 (해상도 정보 없음)"])
        self.assertFalse(box.isEnabled())
        with patch.object(self.window.controller, "start"):
            self.window.intake_dialog.row(store.entries[0].id).button("admit").click()
        self.assertIsNone(self.window.controller.jobs[0].settings["max_height"])
        self.assertFalse(self.window.intake_dialog.isVisible())

    def test_mp3_is_chosen_in_the_quality_list_and_downloads_audio_only(self):
        store = self.window.intake_store
        store.append(["https://example.test/song"], self.window.destination.path())
        song = store.entries[0]
        store.update(song.id, status="ready", title="노래", reason="", heights=[1080, 720], audio=True)
        self.window.show_intake()
        dialog = self.window.intake_dialog
        row = dialog.row(song.id)
        row.quality.setCurrentIndex(row.quality.findData(720))
        row.quality.setCurrentIndex(row.quality.count() - 1)
        self.assertEqual(row.quality.currentText(), "MP3 · 음성만")
        # Switching to MP3 keeps the height, so switching back restores it.
        self.assertEqual((store.entries[0].mp3, store.entries[0].max_height), (True, 720))
        self.assertIn("MP3", row.detail.full)
        with patch.object(self.window.controller, "start"):
            row.button("admit").click()
        job = self.window.controller.jobs[0]
        self.assertEqual((job.settings["audio_format"], job.settings["max_height"]), ("mp3", None))
        self.assertIn("대기 중 · MP3", self.window.row("job", job.id).detail.full)
        saved = json.loads((self.window.controller.root / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][0]["settings"]["audio_format"], "mp3")
        job.state, job.media = "completed", {"width": 0, "height": 0, "duration": 61, "size": 1474560, "container": "mp3", "audio": True}
        self.window.refresh()
        self.assertEqual(self.window.row("job", job.id).detail.full, "완료 · MP3 · 1.4 MB · 1:01")
        self.assertIn("MP3 (음성만) · 1:01 · 1.4 MB", describe(job))

    def test_a_video_and_its_mp3_are_separate_downloads_and_video_jobs_stay_readable_by_1_1_0(self):
        controller = self.window.controller
        folder = self.window.destination.path()
        self.assertEqual(controller.add(["https://example.test/song"], {"output_dir": folder}), 1)
        self.assertEqual(controller.add(["https://example.test/song"], {"output_dir": folder, "audio_format": "mp3"}), 1)
        self.assertEqual(controller.add(["https://example.test/song"], {"output_dir": folder, "audio_format": "mp3"}), 0)
        saved = json.loads((controller.root / "queue.json").read_text(encoding="utf-8"))["jobs"]
        # 1.1.0 rejects unknown settings: video jobs do not carry the new key.
        self.assertNotIn("audio_format", saved[0]["settings"])
        self.assertEqual(saved[1]["settings"]["audio_format"], "mp3")
        # Same link and title: the rows must still say which job is the MP3, in every state.
        video, audio = controller.jobs
        for state, detail in (("cancelled", "사용자가 취소했습니다."), ("failed", "연결 실패"), ("downloading", "")):
            for job in (video, audio):
                job.state, job.title, job.detail = state, "노래", detail
            self.window.refresh()
            with self.subTest(state=state):
                self.assertNotIn("MP3", self.window.row("job", video.id).detail.full)
                self.assertIn("MP3", self.window.row("job", audio.id).detail.full)
        self.assertIn("받을 형식 · MP3 (음성만)", describe(audio))
        self.assertNotIn("MP3", describe(video))

    def test_silent_video_offers_no_mp3(self):
        store = self.window.intake_store
        store.append(["https://example.test/silent"], self.window.destination.path())
        store.update(store.entries[0].id, status="ready", title="무음", reason="", heights=[720, 360], audio=False)
        self.window.show_intake()
        dialog = self.window.intake_dialog
        row = dialog.row(store.entries[0].id)
        self.assertEqual([row.quality.itemText(i) for i in range(row.quality.count())], ["최고 화질 (720p)", "360p"])
        self.assertIn("음성 없는 영상", row.detail.full)
        self.assertFalse(dialog.mp3_button.isEnabled())

    def test_all_mp3_switches_every_row_and_back(self):
        store = self.window.intake_store
        store.append(["https://example.test/" + name for name in ("song", "waiting", "silent")], self.window.destination.path())
        song, waiting, silent = store.entries
        store.update(song.id, status="ready", title="노래", reason="", heights=[1080, 720], max_height=720, audio=True)
        store.update(silent.id, status="ready", title="무음", reason="", heights=[720], audio=False)
        self.window.show_intake()
        dialog = self.window.intake_dialog
        self.assertEqual(dialog.mp3_button.text(), "모두 MP3로")
        dialog.mp3_button.click()
        # Links still waiting for analysis switch too; a silent video stays a video.
        self.assertEqual([e.mp3 for e in store.entries], [True, True, False])
        self.assertEqual(dialog.row(song.id).quality.currentData(), "mp3")
        self.assertIn("MP3로 받음", dialog.row(waiting.id).detail.full)
        self.assertIn("음성이 없는 영상 1개", dialog.message.text())
        self.assertEqual(dialog.mp3_button.text(), "모두 영상으로")
        dialog.mp3_button.click()
        self.assertEqual([e.mp3 for e in store.entries], [False, False, False])
        self.assertEqual(dialog.row(song.id).quality.currentData(), 720)
        self.assertEqual(dialog.mp3_button.text(), "모두 MP3로")
        self.assertFalse(dialog.mp3_button.autoDefault())

    def test_enter_in_the_analysis_window_downloads_and_never_stops_analysis(self):
        store = self.window.intake_store
        store.append(["https://example.test/clip", "https://example.test/next"], self.window.destination.path())
        clip, waiting = store.entries
        store.update(clip.id, status="ready", title="클립", reason="", heights=[720], max_height=None)
        dialog = self.window.intake_dialog
        stopped = []
        dialog.cancel_button.clicked.connect(lambda: stopped.append(True))
        with patch.object(IntakeController, "busy", new_callable=PropertyMock, return_value=True):
            self.window.show_intake()
            self.assertTrue(dialog.cancel_button.isVisibleTo(dialog))
            self.assertTrue(dialog.admit_button.isDefault())
            self.assertFalse(dialog.cancel_button.isDefault())
            QTest.keyClick(dialog.list, Qt.Key.Key_Return)
        self.assertEqual(stopped, [])
        self.assertEqual([j.url for j in self.window.controller.jobs], ["https://example.test/clip"])
        self.assertEqual([e.id for e in store.entries], [waiting.id])
        self.assertTrue(dialog.isVisible())

    def test_a_saved_cap_at_the_best_height_is_shown_and_downloaded_as_the_best(self):
        # 1.0.0 offered the best height itself as a cap; the analysis window lists it as "best" only.
        store = self.window.intake_store
        store.append(["https://example.test/clip"], self.window.destination.path())
        store.update(store.entries[0].id, status="ready", title="클립", reason="", heights=[720, 1080], max_height=1080)
        self.window.show_intake()
        box = self.window.intake_dialog.row(store.entries[0].id).quality
        self.assertEqual(box.currentText(), "최고 화질 (1080p)")
        self.window.intake_dialog.admit_button.click()
        self.assertIsNone(self.window.controller.jobs[0].settings["max_height"])

    def test_closing_lets_nothing_new_start_while_workers_stop(self):
        controller = self.seed()
        controller.active = controller.jobs[0]
        controller.active.state = "downloading"
        controller.jobs[1].state = "queued"
        controller.directory = self.root / "owned-worker"
        controller.directory.mkdir()
        controller.running = True
        self.window.show()
        self.window.show_intake()
        intake = self.window.intake
        with patch.object(type(intake.task), "running", new_callable=PropertyMock, return_value=True), \
                patch.object(intake.task, "cancel") as stop_analysis, \
                patch("video_downloader.gui.QTimer.singleShot") as again:
            self.window.close()
            stop_analysis.assert_called_once()
            again.assert_called_once()
        # Download and analysis are both told to stop at once, and the window waits for them.
        self.assertTrue(self.window.isVisible())
        self.assertTrue((controller.directory / "cancel").is_file())
        self.assertEqual(controller.active.state, "cancelling")
        self.assertFalse(controller.running)
        self.assertFalse(self.window.intake_dialog.isVisible())
        self.assertFalse(self.window.review_button.isEnabled())
        self.assertFalse(self.window.start_button.isEnabled())
        # The active download ends while the window waits: the next queued one must stay queued.
        controller.active = None
        controller._next()
        self.assertIsNone(controller.active)
        self.assertEqual(controller.jobs[1].state, "queued")

    def test_context_menu_is_released_and_offers_cancel_only_when_it_can_act(self):
        controller = self.seed()
        controller.active = controller.jobs[1]
        controller.active.state = "cancelling"
        self.window.show()
        self.window.refresh()
        self.pump()
        self.window.select_jobs({controller.active.id})
        menus = []

        class RecordedMenu(QMenu):
            # Patching QMenu.exec itself does not reach the overloaded C++ method.
            def exec(self, *_):
                menus.append({a.text(): a.isEnabled() for a in self.actions()})

        with patch("video_downloader.gui.QMenu", RecordedMenu):
            self.window.show_menu(self.window.list.visualItemRect(self.window.list.item(1)).center())
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(menus[0]["취소"])
        self.assertEqual(self.window.findChildren(RecordedMenu), [])
        controller.active = None

    def test_item_info_shows_a_markup_title_as_plain_text(self):
        controller = self.window.controller
        controller.add(["https://example.test/markup"], {"output_dir": self.window.destination.path()})
        controller.jobs[0].title = "<b>Example</b>"
        shown = []
        with patch.object(QMessageBox, "exec", new=lambda box: shown.append((box.textFormat(), box.text()))):
            self.window.show_info(controller.jobs[0].id)
        self.assertEqual(shown[0][0], Qt.TextFormat.PlainText)
        self.assertTrue(shown[0][1].startswith("<b>Example</b>"))

    def test_shift_enter_keeps_multiple_links_in_the_box(self):
        self.window.urls.setFocus()
        self.window.urls.moveCursor(QTextCursor.MoveOperation.End)
        QTest.keyClick(self.window.urls, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClicks(self.window.urls, "https://example.test/second")
        self.assertEqual(self.window.urls.toPlainText().splitlines(), ["https://example.test/new", "https://example.test/second"])
        self.assertEqual(self.window.intake_store.entries, [])

    def test_empty_state_disappears_on_add(self):
        self.window.show()
        self.pump()
        self.assertTrue(self.window.empty_state.isVisible())
        self.admit_new()
        self.pump()
        self.assertFalse(self.window.empty_state.isVisible())
        self.assertEqual(self.window.list.count(), 1)

    def test_unreadable_analysis_keeps_downloads_usable_and_moves_only_after_confirmation(self):
        state = self.root / "broken"
        state.mkdir()
        path = state / "analysis.json"
        path.write_text("{broken", encoding="utf-8")
        # The download list opens without the analysis list; nothing is moved yet.
        window = MainWindow(state)
        window.controller.timer.stop()
        self.addCleanup(window.deleteLater)
        self.assertEqual(window.intake_store.entries, [])
        self.assertIn("analysis.json", window.statusBar().currentMessage())
        window.destination.set_path(str(self.root / "media"))
        window.urls.setPlainText("https://example.test/new")
        with patch("video_downloader.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            window.add_urls()
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(window.urls.toPlainText(), "https://example.test/new")
        self.assertFalse(window.intake_dialog.isVisible())
        with patch("video_downloader.gui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(window.intake.task, "start", return_value=True):
            window.add_urls()
        self.assertIs(window.intake.store, window.intake_store)
        self.assertEqual([e.url for e in window.intake_store.entries], ["https://example.test/new"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["entries"][0]["url"], "https://example.test/new")
        backups = list(state.glob("analysis.unreadable-*.json"))
        self.assertEqual([b.read_text(encoding="utf-8") for b in backups], ["{broken"])
        window.intake_dialog.hide()

    def test_silent_media_is_described_without_claiming_audio(self):
        controller = self.window.controller
        controller.add(["https://example.test/silent"], {"output_dir": str(self.root / "media")})
        job = controller.jobs[0]
        job.state, job.path = "completed", str(self.root / "media" / "silent.mp4")
        job.media = {"width": 160, "height": 90, "duration": 1.0, "size": 1024, "container": "mov,mp4", "audio": False}
        self.window.refresh()
        self.assertIn("음성 없는 영상", describe(job))
        self.assertIn("음성 없음", self.window.row("job", job.id).detail.full)


if __name__ == "__main__":
    unittest.main()
