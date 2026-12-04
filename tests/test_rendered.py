"""Rendered (hidden WebView2) discovery: result parsing, candidates and process handling."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_downloader import rendered
from video_downloader.config import Settings
from video_downloader.errors import DownloadFailure
from video_downloader.rendered import (RenderUnavailable, RenderedDiscovery, candidates_from_report,
                                       parse_report, run_probe)

PAGE = "https://example.test/watch/1"
PLAYER = "https://player.example.test/embed/1"
UA = "Mozilla/5.0 Edg/158.0.0.0"


def report(media, **extra):
    return {"v": 1, "status": "ok", "error": "", "http_status": 0, "title": "  Rendered   title ",
            "final_url": PAGE, "user_agent": UA, "frames": [PLAYER], "media": media, **extra}


def item(url, kind="manifest", referer=PLAYER, origin="", cookies=""):
    return {"url": url, "referer": referer, "origin": origin, "content_type": "", "source": "request",
            "cookies": cookies, "kind": kind}


def public(host):
    return not str(host).startswith(("127.", "10.", "192.168."))


class Cancelled(BaseException):
    pass


class ReportTests(unittest.TestCase):
    def test_manifests_come_first_and_carry_browser_headers_and_host_cookies(self):
        data = report([item("https://cdn.example.test/v.mp4", "file"),
                       item("https://cdn.example.test/master.m3u8", origin="https://player.example.test",
                            cookies="cdn=abc; edge=1=2")])
        with patch.object(rendered, "_host_is_public", public):
            candidates = candidates_from_report(parse_report(data), PAGE)
        self.assertEqual([c.url for c in candidates], ["https://cdn.example.test/master.m3u8", "https://cdn.example.test/v.mp4"])
        first = candidates[0]
        self.assertEqual(first.headers, {"Referer": PLAYER, "Origin": "https://player.example.test", "User-Agent": UA})
        self.assertEqual(first.cookies, (("cdn.example.test", "cdn", "abc"), ("cdn.example.test", "edge", "1=2")))
        self.assertEqual(first.title, "Rendered title")
        self.assertEqual(candidates[1].cookies, ())

    def test_private_addresses_are_dropped_for_public_pages(self):
        data = report([item("http://192.168.0.10/a.m3u8"), item("https://cdn.example.test/b.m3u8"), item(PAGE, "file")])
        with patch.object(rendered, "_host_is_public", public):
            candidates = candidates_from_report(parse_report(data), PAGE)
        self.assertEqual([c.url for c in candidates], ["https://cdn.example.test/b.m3u8"])

    def test_missing_referer_falls_back_to_the_final_page(self):
        data = report([item("https://cdn.example.test/b.m3u8", referer="")])
        with patch.object(rendered, "_host_is_public", public):
            candidate = candidates_from_report(parse_report(data), PAGE)[0]
        self.assertEqual(candidate.headers["Referer"], PAGE)

    def test_error_statuses_map_to_categories(self):
        cases = {401: "authentication", 403: "access", 404: "access", 500: "network"}
        for status, category in cases.items():
            with self.subTest(status=status), self.assertRaises(DownloadFailure) as caught:
                parse_report(report([], status="error", error="http_error", http_status=status))
            self.assertEqual(caught.exception.category, category)
        with self.assertRaises(DownloadFailure) as caught:
            parse_report(report([], status="error", error="navigation_failed:7"))
        self.assertEqual(caught.exception.category, "network")
        for error in ("runtime_missing", "environment:0x80070002", "controller:0x80004005"):
            with self.subTest(error=error), self.assertRaises(RenderUnavailable):
                parse_report(report([], status="error", error=error))
        with self.assertRaises(RenderUnavailable):
            parse_report({"v": 2})

    def test_timeout_status_still_returns_what_was_found(self):
        parsed = parse_report(report([item("https://cdn.example.test/b.m3u8")], status="timeout"))
        self.assertEqual(len(parsed.media), 1)

    def test_discovery_passes_timeout_and_cancel_check(self):
        calls = []

        def probe(url, timeout, check_cancel):
            calls.append((url, timeout, check_cancel))
            return parse_report(report([item("https://cdn.example.test/b.m3u8")]))

        check = lambda: None  # noqa: E731
        with patch.object(rendered, "_host_is_public", public):
            found = RenderedDiscovery(probe=probe).discover(PAGE, Settings(), check, timeout=9)
        self.assertEqual(calls, [(PAGE, 9, check)])
        self.assertEqual(found[0].url, "https://cdn.example.test/b.m3u8")


FAKE_HELPER = r"""
import json, sys, time
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
mode = {mode!r}
if mode == "sleep":
    time.sleep(60)
if mode == "write":
    with open(args["--out"], "w", encoding="utf-8") as out:
        json.dump({{"v": 1, "status": "ok", "title": "T", "final_url": args["--url"], "user_agent": "UA",
                   "frames": [], "media": [{{"url": "https://cdn.example.test/a.m3u8", "kind": "manifest"}}]}}, out)
"""


class ProcessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "render"

    def helper(self, mode):
        return [sys.executable, "-I", "-c", FAKE_HELPER.format(mode=mode)]

    def assert_cleaned(self):
        self.assertEqual(list(self.root.glob("probe-*")), [])

    def test_report_is_read_and_the_temporary_profile_removed(self):
        result = run_probe(PAGE, executable=self.helper("write"), work_root=self.root)
        self.assertEqual(result.media[0]["url"], "https://cdn.example.test/a.m3u8")
        self.assert_cleaned()

    def test_cancel_stops_the_helper(self):
        started = time.monotonic()

        def check_cancel():
            if time.monotonic() - started > 0.5:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            run_probe(PAGE, executable=self.helper("sleep"), work_root=self.root, check_cancel=check_cancel)
        self.assertLess(time.monotonic() - started, 15)
        self.assert_cleaned()

    def test_unanswered_helper_is_stopped_at_the_time_limit(self):
        started = time.monotonic()
        with patch.object(rendered, "STARTUP_GRACE_SECONDS", 0), self.assertRaises(DownloadFailure) as caught:
            run_probe(PAGE, timeout=1, executable=self.helper("sleep"), work_root=self.root)
        self.assertEqual(caught.exception.category, "network")
        self.assertLess(time.monotonic() - started, 15)
        self.assert_cleaned()

    def test_helper_without_result_or_missing_helper_skips_the_route(self):
        with self.assertRaises(RenderUnavailable):
            run_probe(PAGE, executable=self.helper("exit"), work_root=self.root)
        self.assert_cleaned()
        with patch.object(rendered.runtime, "tool", side_effect=DownloadFailure("runtime", "missing")):
            with self.assertRaises(RenderUnavailable):
                run_probe(PAGE, work_root=self.root)

    def test_stale_profiles_from_killed_runs_are_removed(self):
        stale = self.root / "probe-old"
        (stale / "profile").mkdir(parents=True)
        old = time.time() - 2 * rendered.STALE_SECONDS
        os.utime(stale, (old, old))
        fresh = self.root / "probe-running"
        fresh.mkdir()
        run_probe(PAGE, executable=self.helper("write"), work_root=self.root)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())


class HelperSourceTests(unittest.TestCase):
    """The helper must stay private and passive; guard the settings that make it so."""

    def test_helper_keeps_private_and_passive_settings(self):
        source = (Path(__file__).resolve().parents[1] / "native/render_probe/render_probe.cpp").read_text(encoding="utf-8")
        for required in ("put_IsInPrivateModeEnabled(TRUE)", "put_AllowSingleSignOnUsingOSPrimaryAccount(FALSE)",
                         "COREWEBVIEW2_PERMISSION_STATE_DENY", "args->put_Cancel(TRUE)", "put_Handled(TRUE)",
                         "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE", "put_IsMuted(TRUE)", "put_IsPasswordAutosaveEnabled(FALSE)"):
            self.assertIn(required, source)


if __name__ == "__main__":
    unittest.main()
