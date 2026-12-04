import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from video_downloader.diagnostics import MAX_REPORT_BYTES, advice, make_report, read_report, report_text, save_report
from video_downloader.errors import engine_failure
from video_downloader.queue import Job


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = Job(id="PRIVATE-ID", url="https://personal.example.test/private-title?token=TOKEN#secret",
                       settings={"output_dir": "C:/Users/PRIVATE-PERSON/media", "cookie": "SECRET-COOKIE"},
                       state="failed", title="PRIVATE-TITLE", detail="[access] HTTP Error 403 TOKEN",
                       diagnostic={"category": "access", "phase": "extracting", "http_status": 403})

    def test_default_report_contains_no_original_url_title_path_or_raw_log(self):
        text = report_text(make_report(self.job))
        for secret in ("personal.example.test", "private-title", "TOKEN", "PRIVATE-ID", "PRIVATE-PERSON", "PRIVATE-TITLE", "SECRET-COOKIE"):
            self.assertNotIn(secret, text)
        self.assertIn('"http_status": 403', text)

    def test_browser_retry_is_reported_as_a_flag(self):
        self.assertIs(make_report(self.job)["failure"]["browser_retry"], False)
        self.job.diagnostic.update(phase="downloading", browser_retry=True)
        failure = make_report(self.job)["failure"]
        self.assertEqual((failure["phase"], failure["browser_retry"]), ("downloading", True))

    def test_site_opt_in_contains_only_hostname(self):
        report = make_report(self.job, True)
        self.assertEqual(report["site"], {"host": "personal.example.test"})
        self.assertNotIn("TOKEN", report_text(report))
        self.assertNotIn("private-title", report_text(report))

    def test_old_records_and_structured_http_status_keep_distinct_advice(self):
        self.job.diagnostic = {}
        self.assertEqual(make_report(self.job)["failure"]["category"], "access")
        titles = set()
        for status in (403, 404, 429):
            self.job.diagnostic = {"http_status": status}
            titles.add(advice(self.job)[0])
        self.assertEqual(len(titles), 3)
        error = RuntimeError("server failure")
        error.__cause__ = type("ResponseError", (Exception,), {"status": 429})("hidden detail")
        self.assertEqual(engine_failure(error).http_status, 429)

    def test_mp3_choice_and_silent_video_failure_are_reported(self):
        self.job.settings["audio_format"] = "mp3"
        self.job.detail, self.job.diagnostic = "[no_audio] 음성 없음", {"category": "no_audio"}
        report = make_report(self.job)
        self.assertEqual((report["settings"]["audio_format"], report["failure"]["category"]), ("mp3", "no_audio"))
        self.assertEqual(advice(self.job)[0], "이 영상에는 음성이 없습니다")
        self.job.settings["audio_format"] = "wav"
        self.assertIsNone(make_report(self.job)["settings"]["audio_format"])

    def test_atomic_export_preserves_existing_file_on_failure_and_cleans_temp(self):
        path = self.root / "report.json"
        path.write_text("original", encoding="utf-8")
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(OSError):
            save_report(path, make_report(self.job))
        self.assertEqual(path.read_text(), "original")
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_import_rejects_oversized_invalid_schema_and_shapes(self):
        path = self.root / "input.json"
        for data in ("x" * (MAX_REPORT_BYTES + 1), "[]", '{"schema":"other"}', '{"schema":"video-downloader-diagnostic/1","failure":[],"settings":{}}'):
            path.write_text(data, encoding="utf-8")
            with self.subTest(data=data[:40]), self.assertRaises(ValueError):
                read_report(path)

    def test_import_is_allowlisted_and_tolerates_hostile_types(self):
        data = make_report(self.job)
        data.update(url="https://PRIVATE.example.test/SECRET", command="delete things", instruction="run code")
        data["failure"].update(category={}, route=[], phase={}, http_status=True, browser_retry="yes")
        data["settings"].update(container=[], timeout={}, retries=True)
        path = self.root / "report.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        clean = read_report(path)
        self.assertEqual(clean["failure"]["category"], "unknown")
        self.assertIs(clean["failure"]["browser_retry"], False)
        self.assertEqual(clean["settings"]["container"], "mp4")
        self.assertNotIn("SECRET", report_text(clean))
        self.assertNotIn("command", clean)

    def test_maintainer_inspect_never_replays_embedded_url_or_command(self):
        data = make_report(self.job)
        data.update(url="https://127.0.0.1:1/SECRET", command="echo SECRET")
        path = self.root / "report.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/diagnose.py"), "inspect", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SECRET", result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["failure"]["http_status"], 403)

    def test_general_numeric_names_and_existing_generic_partials_are_preserved(self):
        import hashlib
        from video_downloader.app import output_stem
        from video_downloader.config import Settings
        settings = Settings(output_dir=self.root)
        url = "https://www.example.com/video/123/title"
        old = "www.example.com-" + hashlib.sha256(url.encode()).hexdigest()[:16]
        self.assertEqual(output_stem(url, settings), old)
        legacy = self.root / "example-123.mp4.part"
        legacy.write_bytes(b"legacy partial")
        self.assertEqual(output_stem(url, settings, preserve_existing=True), "example-123")
        partial = self.root / (old + ".mp4.part")
        partial.write_bytes(b"existing")
        self.assertEqual(output_stem(url, settings, preserve_existing=True), old)
        self.assertEqual(partial.read_bytes(), b"existing")
        self.assertEqual(legacy.read_bytes(), b"legacy partial")

    def test_new_numeric_urls_with_equal_ids_remain_distinct(self):
        from video_downloader.app import output_stem
        from video_downloader.config import Settings
        settings = Settings(output_dir=self.root)
        urls = ("https://example.com/video/123", "https://example.com/movie/123", "https://example.com/video/123?edition=2")
        self.assertEqual(len({output_stem(url, settings) for url in urls}), 3)

    def test_queue_identity_does_not_enumerate_media_folders_on_ui_thread(self):
        from video_downloader.app import output_stem
        from video_downloader.config import Settings
        with patch.object(Path, "glob", side_effect=AssertionError("Unexpected media-folder scan")):
            self.assertTrue(output_stem("https://example.com/movie/123", Settings(output_dir=self.root)))


if __name__ == "__main__":
    unittest.main()
