import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from video_downloader import updates


class UpdateTests(unittest.TestCase):
    def release(self, tag="v0.1.6"):
        return {"tag_name": tag, "html_url": updates.RELEASES_URL + "/tag/" + tag,
                "draft": False, "prerelease": False}

    def test_stable_numeric_comparison(self):
        self.assertEqual(updates.parse_release(self.release("v0.1.10"), "0.1.9")["status"], "available")
        self.assertEqual(updates.parse_release(self.release(), "0.1.6")["status"], "current")
        self.assertEqual(updates.parse_release(self.release(), "0.2.0")["status"], "current")

    def test_rejects_foreign_links_nonstable_and_malformed_metadata(self):
        candidates = [[], {}, self.release("v01.2.3"), self.release("0.2.0-rc1")]
        for key, value in (("draft", True), ("prerelease", True), ("html_url", "https://evil.test/download"),
                           ("html_url", "file:///program.exe"), ("tag_name", [])):
            data = self.release()
            data[key] = value
            candidates.append(data)
        for data in candidates:
            with self.subTest(data=data), self.assertRaises(ValueError):
                updates.parse_release(data)

    def test_api_is_fixed_anonymous_and_response_is_bounded(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(self.release()).encode())
        with patch.object(updates, "build_opener", return_value=opener):
            self.assertIn(updates.check_update()["status"], {"available", "current"})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, updates.API_URL)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIsNone(request.data)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 12)
        opener.open.return_value = io.BytesIO(b"x" * (256 * 1024 + 1))
        with patch.object(updates, "build_opener", return_value=opener):
            self.assertEqual(updates.check_update()["status"], "unavailable")

    def test_offline_rate_limit_unpublished_and_redirect_are_nonfatal(self):
        for error, reason in [(HTTPError(updates.API_URL, 404, "", {}, None), "not_published"),
                              (HTTPError(updates.API_URL, 429, "", {}, None), "rate_limit"),
                              (URLError("private network detail"), "network"), (TimeoutError(), "network")]:
            opener = Mock()
            opener.open.side_effect = error
            with patch.object(updates, "build_opener", return_value=opener):
                self.assertEqual(updates.check_update(), {"status": "unavailable", "reason": reason})
        with self.assertRaises(ValueError):
            updates.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test/")


if __name__ == "__main__":
    unittest.main()
