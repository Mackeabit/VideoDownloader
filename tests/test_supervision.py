"""Persistence and Windows process ownership regressions."""
import ctypes
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PySide6.QtWidgets import QApplication
from video_downloader.errors import CorruptState, DownloadFailure, quarantine
from video_downloader.gui import MainWindow
from video_downloader.queue import STALL_SECONDS, QueueController
from video_downloader.windows_job import WindowsJob


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.controller = QueueController(self.root)
        self.addCleanup(self.controller.timer.stop)
        self.options = {'output_dir': str(self.root / 'media')}

    def test_invalid_batch_does_not_partially_add(self):
        with self.assertRaises(DownloadFailure):
            self.controller.add(['https://example.test/first', 'file:///bad'], self.options)
        self.assertEqual(self.controller.jobs, [])

    def test_duplicate_youtube_alias_does_not_create_second_output_job(self):
        self.assertEqual(self.controller.add(['https://youtu.be/BaW_jenozKc', 'https://www.youtube.com/watch?v=BaW_jenozKc'], self.options), 1)
        self.assertEqual(self.controller.add(['https://youtu.be/BaW_jenozKc'], self.options), 0)

    def test_restart_marks_active_interrupted_and_keeps_success(self):
        self.controller.add(['https://example.test/first', 'https://example.test/second'], self.options)
        first, second = self.controller.jobs
        first.state, first.path = 'completed', 'existing.mp4'
        second.state = 'downloading'
        self.controller.save()
        restored = QueueController(self.root)
        self.addCleanup(lambda: restored.timer.stop())
        self.assertEqual([j.state for j in restored.jobs], ['completed', 'interrupted'])
        self.assertFalse(restored.running)
        self.assertIsNone(restored.active)
        restored.retry({first.id, second.id})
        self.assertEqual([j.state for j in restored.jobs], ['completed', 'queued'])
        self.assertEqual(restored.jobs[0].path, 'existing.mp4')

    def test_corrupt_queue_is_preserved(self):
        path = self.root / 'queue.json'
        path.write_bytes(b'broken record')
        with self.assertRaises(DownloadFailure):
            QueueController(self.root)
        self.assertEqual(path.read_bytes(), b'broken record')

    def test_corrupt_queue_can_be_moved_aside_and_started_empty(self):
        path = self.root / 'queue.json'
        path.write_bytes(b'broken record')
        with self.assertRaises(CorruptState) as caught:
            QueueController(self.root)
        backup = quarantine(caught.exception.path)
        self.assertEqual(backup.read_bytes(), b'broken record')
        restored = QueueController(self.root)
        self.addCleanup(lambda: restored.timer.stop())
        self.assertEqual(restored.jobs, [])

    def test_stale_worker_folders_are_removed_on_start_but_nothing_else(self):
        stale = self.root / 'jobs' / 'old'
        stale.mkdir(parents=True)
        (stale / 'events.jsonl').write_text('{}', encoding='utf-8')
        media = self.root / 'media'
        media.mkdir()
        (media / 'kept.mp4').write_bytes(b'media')
        restored = QueueController(self.root)
        self.addCleanup(lambda: restored.timer.stop())
        self.assertFalse(stale.exists())
        self.assertEqual((media / 'kept.mp4').read_bytes(), b'media')

    def test_finished_job_folder_is_removed(self):
        from PySide6.QtCore import QProcess
        self.controller.add(['https://example.test/first'], self.options)
        job = self.controller.jobs[0]
        directory = self.root / 'jobs' / 'current'
        directory.mkdir(parents=True)
        (directory / 'events.jsonl').write_text('', encoding='utf-8')
        self.controller.active, self.controller.directory = job, directory
        self.controller.result = {'state': 'failed', 'category': 'network', 'detail': 'fixture'}
        self.controller._finished(1, QProcess.ExitStatus.NormalExit)
        self.assertFalse(directory.exists())
        self.assertEqual(job.state, 'failed')

    def test_silent_worker_is_stopped_after_the_stall_limit(self):
        self.controller.add(['https://example.test/first'], self.options)
        job = self.controller.jobs[0]
        directory = self.root / 'jobs' / 'current'
        directory.mkdir(parents=True)
        self.controller.active, self.controller.directory = job, directory
        self.controller.last_event_at = time.monotonic() - STALL_SECONDS + 60
        self.controller._poll()
        self.assertIsNone(self.controller.result)
        self.controller.last_event_at = time.monotonic() - STALL_SECONDS - 1
        self.controller._poll()
        self.assertEqual((self.controller.result['state'], self.controller.result['category']), ('failed', 'download'))
        self.controller.active = None

    def test_media_request_phase_and_browser_retry_reach_the_diagnostic(self):
        from video_downloader.diagnostics import failure_context
        self.controller.add(['https://example.test/first'], self.options)
        job = self.controller.jobs[0]
        job.diagnostic = {'phase': 'starting'}
        self.controller.active = job
        self.addCleanup(setattr, self.controller, 'active', None)
        for event in ({'type': 'mode', 'browser': True},
                      {'type': 'phase', 'phase': 'downloading', 'route': 'native', 'detail': 'fixture'}):
            self.controller._event(event)
        context = failure_context(job)
        self.assertEqual((context['phase'], context['route'], context['browser_retry']), ('downloading', 'native', True))

    def test_cancel_waiting_job_never_spawns_process(self):
        self.controller.add(['https://example.test/first'], self.options)
        self.controller.cancel({self.controller.jobs[0].id})
        self.controller.start()
        self.assertIsNone(self.controller.process)
        self.assertEqual(self.controller.jobs[0].state, 'cancelled')

    def test_clear_completed_preserves_files_other_jobs_and_restart(self):
        states = ['completed', 'queued', 'downloading', 'failed', 'cancelled', 'interrupted', 'completed']
        self.controller.add([f'https://example.test/{i}' for i in range(len(states))], self.options)
        media = self.root / 'media'
        media.mkdir()
        files = [media / 'finished.mp4', media / 'unfinished.mp4.part']
        for path in files:
            path.write_bytes(b'preserve existing media')
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
        original = self.controller.jobs.copy()
        for job, state in zip(original, states):
            job.state = state
            job.path = str(files[0])
        self.controller.active = original[2]
        self.controller.running = True
        self.controller.save()
        self.assertEqual(self.controller.clear_completed(), 2)
        retained = original[1:6]
        self.assertEqual(self.controller.jobs, retained)
        self.assertIs(self.controller.active, original[2])
        self.assertTrue(self.controller.running)
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in files], before)
        restored = QueueController(self.root)
        self.addCleanup(lambda: restored.timer.stop())
        self.assertEqual([j.id for j in restored.jobs], [j.id for j in retained])
        self.assertEqual([j.state for j in restored.jobs], ['queued', 'interrupted', 'failed', 'cancelled', 'interrupted'])

    def test_clear_completed_rolls_back_when_persistence_fails(self):
        self.controller.add(['https://example.test/first'], self.options)
        self.controller.jobs[0].state = 'completed'
        self.controller.save()
        original = self.controller.jobs
        before = (self.root / 'queue.json').read_bytes()
        errors, changes = [], []
        self.controller.problem.connect(errors.append)
        self.controller.changed.connect(lambda: changes.append(True))
        with patch.object(Path, 'replace', side_effect=PermissionError('queue locked')):
            self.assertIsNone(self.controller.clear_completed())
        self.assertIs(self.controller.jobs, original)
        self.assertEqual((self.root / 'queue.json').read_bytes(), before)
        self.assertEqual(len(errors), 1)
        self.assertEqual(changes, [])

    def test_clear_completed_is_noop_without_removable_jobs(self):
        with patch.object(self.controller, 'save') as save:
            self.assertEqual(self.controller.clear_completed(), 0)
            save.assert_not_called()
        self.controller.add(['https://example.test/first'], self.options)
        job = self.controller.jobs[0]
        job.state = 'completed'
        self.controller.active = job
        with patch.object(self.controller, 'save') as save:
            self.assertEqual(self.controller.clear_completed(), 0)
            save.assert_not_called()
        self.assertEqual(self.controller.jobs, [job])

    def test_remove_selected_preserves_files_active_unselected_and_restart(self):
        states = ['completed', 'queued', 'downloading', 'failed', 'cancelled', 'interrupted', 'failed']
        self.controller.add([f'https://example.test/{i}' for i in range(len(states))], self.options)
        media = self.root / 'media'
        media.mkdir()
        files = [media / 'finished.mp4', media / 'unfinished.mp4.part', media / 'unfinished.mp4.ytdl']
        for path in files:
            path.write_bytes(b'existing media or resume information')
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
        original = self.controller.jobs.copy()
        for job, state in zip(original, states):
            job.state = state
            job.path = str(files[0])
        self.controller.active = original[2]
        self.controller.running = True
        self.controller.save()
        with patch.object(self.controller, '_next') as start, patch.object(self.controller, '_terminate') as stop:
            self.assertEqual(self.controller.remove_selected({j.id for j in original[:6]}), 5)
            start.assert_not_called()
            stop.assert_not_called()
        self.assertEqual(self.controller.jobs, [original[2], original[6]])
        self.assertIs(self.controller.active, original[2])
        self.assertTrue(self.controller.running)
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in files], before)
        restored = QueueController(self.root)
        self.addCleanup(lambda: restored.timer.stop())
        self.assertEqual([j.id for j in restored.jobs], [original[2].id, original[6].id])
        self.assertEqual([j.state for j in restored.jobs], ['interrupted', 'failed'])

    def test_remove_selected_noop_for_empty_unknown_or_active_selection(self):
        self.controller.add(['https://example.test/active'], self.options)
        active = self.controller.jobs[0]
        self.controller.active = active
        for state in ('starting', 'extracting', 'downloading', 'processing', 'verifying', 'cancelling', 'completed'):
            with self.subTest(state=state):
                active.state = state
                with patch.object(self.controller, 'save') as save:
                    for ids in (set(), {'missing-id'}, {active.id}):
                        self.assertEqual(self.controller.remove_selected(ids), 0)
                    save.assert_not_called()
                self.assertEqual(self.controller.jobs, [active])


class CleanupGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.window = MainWindow(self.root)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.controller.timer.stop)
        self.assertFalse(self.window.clear_completed_button.isEnabled())
        self.window.controller.add(['https://example.test/first', 'https://example.test/second', 'https://example.test/third'],
                                   {'output_dir': str(self.root / 'media')})
        first, second, third = self.window.controller.jobs
        first.state = third.state = 'completed'
        second.state = 'failed'
        second.detail = 'Retained failure'
        self.window.refresh()
        self.assertTrue(self.window.clear_completed_button.isEnabled())

    def test_clear_button_preserves_selected_survivor_by_id(self):
        survivor = self.window.controller.jobs[1]
        self.window.select_jobs({self.window.controller.jobs[2].id, survivor.id})
        self.window.clear_completed_button.click()
        self.assertEqual(self.window.controller.jobs, [survivor])
        self.assertEqual(self.window.selected_ids(), {survivor.id})
        self.assertIn(survivor.detail, self.window.row('job', survivor.id).detail.full)
        self.assertEqual(self.window.list.count(), 1)
        self.assertFalse(self.window.clear_completed_button.isEnabled())

    def test_clear_button_clears_removed_selection_and_row(self):
        removed = self.window.controller.jobs[2]
        self.window.select_jobs({removed.id})
        self.assertIsNotNone(self.window.row('job', removed.id))
        self.window.clear_completed_button.click()
        self.assertEqual(self.window.selected_ids(), set())
        self.assertIsNone(self.window.row('job', removed.id))
        self.assertIn('완료된 2개', self.window.statusBar().currentMessage())

    def test_remove_button_deletes_only_selected_failed_and_cancelled_rows(self):
        first, survivor, third = self.window.controller.jobs
        first.state, survivor.state, third.state = 'failed', 'completed', 'cancelled'
        self.window.refresh()
        self.assertFalse(self.window.remove_selected_button.isEnabled())
        self.window.select_jobs({first.id, third.id})
        self.assertTrue(self.window.remove_selected_button.isEnabled())
        self.window.remove_selected_button.click()
        self.assertEqual(self.window.controller.jobs, [survivor])
        self.assertEqual(self.window.list.count(), 1)
        self.assertEqual(self.window.selected_ids(), set())
        self.assertFalse(self.window.remove_selected_button.isEnabled())
        self.assertTrue(self.window.clear_completed_button.isEnabled())
        self.assertIn('2개 항목을 목록에서 지웠습니다', self.window.statusBar().currentMessage())

    def test_remove_button_protects_active_selection_and_enables_after_cancel(self):
        active, failed, completed = self.window.controller.jobs
        active.state = 'cancelling'
        self.window.controller.active = active
        self.window.refresh()
        self.window.select_jobs({active.id})
        self.assertFalse(self.window.remove_selected_button.isEnabled())
        self.window.select_jobs({active.id, failed.id})
        self.assertTrue(self.window.remove_selected_button.isEnabled())
        self.window.remove_selected_button.click()
        self.assertEqual(self.window.controller.jobs, [active, completed])
        self.assertEqual(self.window.selected_ids(), {active.id})
        self.assertFalse(self.window.remove_selected_button.isEnabled())
        self.assertIn('진행 중인 항목은 남겨', self.window.statusBar().currentMessage())
        self.window.controller.active = None
        active.state = 'cancelled'
        self.window.refresh()
        self.assertTrue(self.window.remove_selected_button.isEnabled())
        self.window.remove_selected_button.click()
        self.assertEqual(self.window.controller.jobs, [completed])

    def test_remove_button_keeps_rows_selection_and_error_when_save_fails(self):
        original = self.window.controller.jobs.copy()
        self.window.select_jobs({original[1].id})
        self.window.controller.save()
        before = (self.root / 'queue.json').read_bytes()
        with patch.object(Path, 'replace', side_effect=PermissionError('queue locked')):
            self.window.remove_selected_button.click()
        self.assertEqual(self.window.controller.jobs, original)
        self.assertEqual((self.root / 'queue.json').read_bytes(), before)
        self.assertEqual(self.window.list.count(), 3)
        self.assertEqual(self.window.selected_ids(), {original[1].id})
        self.assertIn('대기열 저장 실패', self.window.statusBar().currentMessage())
        self.assertTrue(self.window.remove_selected_button.isEnabled())


@unittest.skipUnless(sys.platform == 'win32', 'Windows job ownership')
class WindowsJobTests(unittest.TestCase):
    def test_job_closure_stops_worker_and_descendant_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            gate, pidfile = root / 'go', root / 'pid'
            script = root / 'parent.py'
            script.write_text('import subprocess,sys,time\nfrom pathlib import Path\n'
                              'while not Path(sys.argv[1]).exists(): time.sleep(0.01)\n'
                              'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])\n'
                              'Path(sys.argv[2]).write_text(str(child.pid))\ntime.sleep(30)\n', encoding='utf-8')
            parent = subprocess.Popen([sys.executable, '-B', str(script), str(gate), str(pidfile)], creationflags=subprocess.CREATE_NO_WINDOW)
            unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], creationflags=subprocess.CREATE_NO_WINDOW)
            group = None
            handle = None
            api = ctypes.WinDLL('kernel32', use_last_error=True)
            api.OpenProcess.argtypes, api.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
            api.WaitForSingleObject.argtypes, api.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
            api.CloseHandle.argtypes = [w.HANDLE]
            try:
                group = WindowsJob(parent.pid)
                gate.touch()
                deadline = time.monotonic() + 5
                # write_text creates the file before writing the number: wait for the content.
                while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(pidfile.read_text().strip())
                handle = api.OpenProcess(0x00100000, False, int(pidfile.read_text()))
                self.assertTrue(handle)
                group.close()
                parent.wait(timeout=5)
                self.assertEqual(api.WaitForSingleObject(handle, 5000), 0)
                self.assertIsNone(unrelated.poll())
            finally:
                if group:
                    group.close()
                if parent.poll() is None:
                    parent.kill()
                    parent.wait()
                unrelated.terminate()
                unrelated.wait(timeout=5)
                if handle:
                    api.CloseHandle(handle)


if __name__ == '__main__':
    unittest.main()
