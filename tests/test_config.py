import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_downloader.config import Settings, load_settings, validate_url
from video_downloader.errors import CorruptState, DownloadFailure, engine_failure, quarantine, redact
from video_downloader.intake import IntakeStore


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def config(self, value):
        path = self.root / "settings.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_precedence_and_most_specific_profile(self):
        path = self.config({"global": {"retries": 1, "output_dir": "media", "max_height": 1080}, "profiles": [
            {"hosts": ["example.test"], "settings": {"retries": 2, "max_height": 720}},
            {"hosts": ["media.example.test"], "settings": {"retries": 3, "max_height": 480}},
        ]})
        s = load_settings("https://media.example.test/watch/1", path, {"retries": 4})
        self.assertEqual((s.retries, s.max_height, s.output_dir), (4, 480, self.root / "media"))
        self.assertEqual(load_settings("https://example.test/a", path).max_height, 720)
        self.assertEqual(load_settings("https://notexample.test/a", path).max_height, 1080)
        self.assertEqual(load_settings("https://example.test.evil.test/a", path).retries, 1)

    def test_unknown_host_keeps_global_settings(self):
        path = self.config({"global": {"container": "mkv"}, "profiles": [{"hosts": ["example.test"], "settings": {"container": "webm"}}]})
        self.assertEqual(load_settings("https://other.test/a", path).container, "mkv")

    def test_duplicate_normalized_profiles_rejected(self):
        path = self.config({"profiles": [{"hosts": ["EXAMPLE.test", "example.test."], "settings": {}}]})
        with self.assertRaises(DownloadFailure):
            load_settings("https://example.test/a", path)

    def test_bad_config_and_unknown_options_rejected(self):
        cases = [[], {"exec": "ignored"}, {"global": {"exec": "bad"}}, {"global": {"container": []}},
                 {"global": {"retries": True}}, {"global": {"timeout": 0}}, {"global": {"max_height": -1}},
                 {"global": {"verify_decode": "yes"}}, {"global": {"output_dir": ""}},
                 {"global": {"audio_format": "wav"}}, {"global": {"audio_format": True}},
                 {"global": {"audio_format": []}}, {"global": {"audio_format": {}}},
                 {"profiles": [{"hosts": [2], "settings": {}}]}, {"profiles": [{"hosts": ["https://example.test"], "settings": {}}]}]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(DownloadFailure):
                load_settings("https://example.test/a", self.config(data))

    def test_mp3_ignores_a_height_cap(self):
        path = self.config({"global": {"max_height": 720}})
        self.assertEqual(load_settings("https://example.test/a", path).max_height, 720)
        settings = load_settings("https://example.test/a", path, {"audio_format": "mp3"})
        self.assertEqual((settings.audio_format, settings.max_height), ("mp3", None))
        # A host profile that switches back to video keeps the cap it inherits.
        path = self.config({"global": {"max_height": 720, "audio_format": "mp3"},
                            "profiles": [{"hosts": ["example.test"], "settings": {"audio_format": None}}]})
        self.assertEqual(load_settings("https://example.test/a", path).max_height, 720)
        self.assertEqual(load_settings("https://other.test/a", path).max_height, None)

    def test_url_validation_and_exact_host_parsing(self):
        for url in ["https://example.test/a?next=evil.test", "http://127.0.0.1:8080/movie.mp4", "http://[::1]:8080/video"]:
            self.assertTrue(validate_url(url).hostname)
        for url in ["file:///x", "ftp://example.test/a", "https:///x", "https://user:secret@example.test/a", "https://a.test:0/x", "https://a.test:99999/x", "https://a.test/a\nCookie:x", "https://a.test\\@evil.test/a"]:
            with self.subTest(url=url), self.assertRaises(DownloadFailure):
                validate_url(url)

    def test_cli_output_override_is_relative_to_current_directory(self):
        path = self.config({"global": {"output_dir": "config-media"}})
        self.assertEqual(load_settings("https://a.test/a", path, {"output_dir": "chosen"}).output_dir, (Path.cwd() / "chosen").resolve())

    def test_diagnostic_secrets_redacted(self):
        value = redact("https://user:secret@a.test/private/secret?token=TOKEN Cookie: session=COOKIE\nacctoken=ABC")
        for secret in ["user", "secret", "TOKEN", "COOKIE", "ABC"]:
            self.assertNotIn(secret, value)
        self.assertIn("https://a.test/[redacted]", value)
        value = redact('"token": "PRIVATE VALUE", "Cookie": "session=COOKIE"')
        for secret in ["PRIVATE", "VALUE", "COOKIE"]:
            self.assertNotIn(secret, value)

    def test_failures_are_not_all_treated_as_extraction_errors(self):
        for text, category in [("Unsupported URL", "unsupported"), ("No video formats found", "extraction"),
                               ("HTTP Error 429", "access"), ("HTTP Error 503", "network"),
                               ("Sign in with cookies", "authentication"), ("DRM protected", "protected"),
                               ("Permission denied", "filesystem"), ("Connection timed out", "network")]:
            self.assertEqual(engine_failure(Exception(text)).category, category)
        self.assertFalse(engine_failure(Exception("format error"), "download").can_fallback)

    def test_words_inside_addresses_do_not_decide_the_category(self):
        for text in ["[generic] Unable to extract https://ssl.example.test/login/cookies/video?network=1",
                     "No video formats found at https://example.test/drm-free/connection-timeout/"]:
            self.assertEqual(engine_failure(Exception(text)).category, "extraction", text)
        self.assertEqual(engine_failure(Exception("HTTP Error 403: Forbidden for https://a.test/login")).category, "access")

    def test_default_output_folder_is_the_downloads_known_folder(self):
        self.assertEqual(Settings().output_dir.name, "VideoDownloader")
        self.assertTrue(Settings().output_dir.parent.is_absolute())

    def test_unreadable_state_is_moved_aside_never_overwritten(self):
        path = self.root / "analysis.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(CorruptState) as caught:
            IntakeStore(path)
        self.assertEqual((caught.exception.category, caught.exception.path), ("config", path))
        first = quarantine(path)
        path.write_text("{broken again", encoding="utf-8")
        second = quarantine(path)
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(second.read_text(encoding="utf-8"), "{broken again")
        self.assertFalse(path.exists())
        self.assertEqual(IntakeStore(path).entries, [])


if __name__ == "__main__":
    unittest.main()
