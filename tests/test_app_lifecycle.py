"""Run the real ordinary entry point in a subprocess with synthetic user state."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = """
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd() / 'src'))
from PySide6.QtCore import QTimer
from video_downloader import gui
show = gui.MainWindow.show
def show_then_close(window):
    show(window)
    QTimer.singleShot(100, window.close)
gui.MainWindow.show = show_then_close
raise SystemExit(gui.main())
"""


class AppLifecycleTests(unittest.TestCase):
    def test_normal_close_exits_cleanly_and_releases_profile_lock(self):
        with tempfile.TemporaryDirectory() as profile:
            env = os.environ.copy()
            env['LOCALAPPDATA'] = profile
            for attempt in range(2):
                with self.subTest(launch=attempt):
                    process = subprocess.run([sys.executable, '-X', 'faulthandler', '-B', '-c', SCRIPT],
                                             cwd=ROOT, env=env, capture_output=True, timeout=20,
                                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    self.assertEqual(process.returncode, 0, process.stderr.decode(errors='replace'))
                    state = Path(profile) / 'VideoDownloaderApp'
                    self.assertEqual(json.loads((state / 'queue.json').read_text()), {'v': 1, 'jobs': []})
                    self.assertFalse((state / 'application.lock').exists())


if __name__ == '__main__':
    unittest.main()
