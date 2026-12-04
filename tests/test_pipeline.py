from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_downloader.app import output_stem, run_download
from video_downloader.config import Settings
from video_downloader.engine import Media
from video_downloader.errors import DownloadFailure
from video_downloader.discovery import DiscoveredSource
from video_downloader.rendered import RenderUnavailable


class FakeEngine:
    def __init__(self, settings, url, failures=(), download_error=None, info=None):
        self.path = settings.output_dir / (output_stem(url, settings) + ".mp4")
        self.failures = failures
        self.download_error = download_error
        self.info = info or {"id": "fixture"}
        self.calls, self.downloads, self.cookies = [], 0, []

    @contextmanager
    def open(self, route, headers=None, cookies=()):
        parent = self
        self.cookies.append(cookies)

        class Session:
            def extract(self, source):
                parent.calls.append((route, source, headers))
                for key in (source, route):
                    if key in parent.failures:
                        error = parent.failures[key] if isinstance(parent.failures, dict) else DownloadFailure("extraction", "No formats")
                        raise error
                return dict(parent.info)

            def download(self, info):
                parent.downloads += 1
                if parent.download_error:
                    raise parent.download_error
                parent.path.write_bytes(b"verified fixture")
                return parent.path.resolve()

        yield Session()


FIRST = "https://cdn.example.test/first.m3u8"
SECOND = "https://cdn.example.test/second.mp4"


class FakeDiscovery:
    def __init__(self, urls=(FIRST,), error=None):
        self.urls, self.error, self.calls = urls, error, []

    def discover(self, url, settings):
        self.calls.append(url)
        if self.error:
            raise self.error
        return [DiscoveredSource(item, {"Referer": "https://example.test/player"}, "Page title") for item in self.urls]


RENDERED = "https://media.example.test/api/master.m3u8"
BROWSER_HEADERS = {"Referer": "https://example.test/player", "User-Agent": "Edg/158"}


class FakeRendered:
    def __init__(self, urls=(RENDERED,), error=None):
        self.urls, self.error, self.calls = urls, error, []

    def discover(self, url, settings, check_cancel=None):
        self.calls.append(url)
        if self.error:
            raise self.error
        return [DiscoveredSource(item, dict(BROWSER_HEADERS), "Rendered title", "media",
                                 (("media.example.test", "cdn", "1"),)) for item in self.urls]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(output_dir=Path(directory.name))
        self.url = "https://example.test/video/123?token=private"
        self.media = Media(1920, 1080, 1, 16, "mp4")

    def run_case(self, failures=(), *, discovery=None, rendered=None, download_error=None, verify=None, info=None):
        engine = FakeEngine(self.settings, self.url, failures, download_error, info)
        result = run_download(self.url, self.settings, engine=engine, discovery=discovery or FakeDiscovery(),
                              rendered=rendered or FakeRendered(urls=()),
                              verify=verify or (lambda path, decode, require_audio: self.media), notify=lambda text: None)
        return result, engine

    def failing_case(self, failures, discovery, rendered=None, messages=None):
        engine = FakeEngine(self.settings, self.url, failures)
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.url, self.settings, engine=engine, discovery=discovery,
                         rendered=rendered or FakeRendered(urls=()),
                         notify=(messages.append if messages is not None else lambda text: None))
        return caught.exception, engine

    def test_native_success_does_not_attempt_fallback(self):
        result, engine = self.run_case()
        self.assertEqual(result.route, "native")
        self.assertEqual([c[0] for c in engine.calls], ["native"])

    def test_failed_native_automatically_uses_generic(self):
        result, engine = self.run_case(["native"])
        self.assertEqual(result.route, "generic")
        self.assertEqual([c[0] for c in engine.calls], ["native", "generic"])
        self.assertEqual(engine.downloads, 1)
        self.assertEqual(engine.calls[0][1], engine.calls[1][1])

    def test_both_extractors_fail_then_discovered_address_is_used(self):
        discovery = FakeDiscovery()
        result, engine = self.run_case(["native", "generic"], discovery=discovery)
        self.assertEqual(result.route, "discovered")
        self.assertEqual(discovery.calls, [self.url])
        self.assertEqual(engine.calls[-1], ("discovered", FIRST, {"Referer": "https://example.test/player"}))
        self.assertEqual(engine.downloads, 1)

    def test_page_without_media_stops_after_generic(self):
        error, engine = self.failing_case(["native", "generic"], FakeDiscovery(urls=()))
        self.assertEqual(error.category, "unsupported")
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(engine.downloads, 0)

    def test_failed_candidate_moves_on_to_the_next(self):
        failures = {"native": DownloadFailure("extraction", "x"), "generic": DownloadFailure("unsupported", "x"),
                    FIRST: DownloadFailure("access", "HTTP Error 403")}
        result, engine = self.run_case(failures, discovery=FakeDiscovery(urls=(FIRST, SECOND)))
        self.assertEqual(engine.calls[-1][1], SECOND)
        self.assertEqual(result.route, "discovered")

    def test_most_specific_candidate_failure_is_reported(self):
        failures = {"native": DownloadFailure("extraction", "x"), "generic": DownloadFailure("unsupported", "x"),
                    FIRST: DownloadFailure("unsupported", "x"), SECOND: DownloadFailure("protected", "DRM")}
        error, _ = self.failing_case(failures, FakeDiscovery(urls=(FIRST, SECOND)))
        self.assertEqual(error.category, "protected")

    def test_page_fetch_failure_category_is_reported(self):
        error, engine = self.failing_case(["native", "generic"], FakeDiscovery(error=DownloadFailure("authentication", "login")))
        self.assertEqual(error.category, "authentication")
        self.assertEqual(len(engine.calls), 2)

    def test_runtime_failure_during_discovery_is_not_hidden(self):
        error, _ = self.failing_case(["native", "generic"], FakeDiscovery(error=DownloadFailure("runtime", "requests missing")))
        self.assertEqual(error.category, "runtime")

    def test_candidate_count_is_bounded(self):
        urls = tuple(f"https://cdn.example.test/{n}.mp4" for n in range(6))
        error, engine = self.failing_case({"native": DownloadFailure("extraction", "x"), "generic": DownloadFailure("extraction", "x"),
                                           **{u: DownloadFailure("extraction", "x") for u in urls}}, FakeDiscovery(urls=urls))
        self.assertEqual(len(engine.calls), 2 + 4)

    def test_browser_analysis_runs_after_page_candidates_fail(self):
        failures = {"native": DownloadFailure("extraction", "x"), "generic": DownloadFailure("unsupported", "x"),
                    FIRST: DownloadFailure("access", "HTTP Error 403")}
        rendered = FakeRendered(urls=(FIRST, RENDERED))
        result, engine = self.run_case(failures, discovery=FakeDiscovery(), rendered=rendered)
        self.assertEqual(result.route, "rendered")
        self.assertEqual(rendered.calls, [self.url])
        # The address already tried by page analysis is not repeated.
        self.assertEqual([call[1] for call in engine.calls], [self.url, self.url, FIRST, RENDERED])
        self.assertEqual(engine.calls[-1][2], BROWSER_HEADERS)
        self.assertEqual(engine.cookies[-1], (("media.example.test", "cdn", "1"),))

    def test_browser_analysis_is_not_used_when_page_analysis_succeeds(self):
        rendered = FakeRendered()
        result, _ = self.run_case(["native", "generic"], rendered=rendered)
        self.assertEqual(result.route, "discovered")
        self.assertEqual(rendered.calls, [])

    def test_missing_browser_runtime_keeps_the_earlier_failure(self):
        messages = []
        error, engine = self.failing_case(["native", "generic"], FakeDiscovery(urls=()),
                                          FakeRendered(error=RenderUnavailable("WebView2 Runtime 없음")), messages)
        self.assertEqual(error.category, "unsupported")
        self.assertIn("브라우저 분석: WebView2 Runtime 없음", error.detail)
        self.assertEqual(len(engine.calls), 2)
        self.assertTrue(any("브라우저로 페이지를 열어" in message for message in messages))

    def test_browser_page_error_category_is_reported(self):
        error, _ = self.failing_case(["native", "generic"], FakeDiscovery(urls=()),
                                     FakeRendered(error=DownloadFailure("access", "페이지 HTTP 오류: 403", 403)))
        self.assertEqual(error.category, "access")

    def test_runtime_failure_during_browser_analysis_is_not_hidden(self):
        error, _ = self.failing_case(["native", "generic"], FakeDiscovery(urls=()),
                                     FakeRendered(error=DownloadFailure("runtime", "broken")))
        self.assertEqual(error.category, "runtime")

    def test_browser_candidates_are_bounded(self):
        urls = tuple(f"https://media.example.test/{n}.m3u8" for n in range(6))
        failures = {"native": DownloadFailure("extraction", "x"), "generic": DownloadFailure("extraction", "x"),
                    **{u: DownloadFailure("extraction", "x") for u in urls}}
        error, engine = self.failing_case(failures, FakeDiscovery(urls=()), FakeRendered(urls=urls))
        self.assertEqual(len(engine.calls), 2 + 4)
        self.assertEqual(error.category, "unsupported")

    def test_formats_over_the_height_cap_do_not_fall_through_to_discovery(self):
        settings = Settings(output_dir=self.settings.output_dir, max_height=480)
        capped = DownloadFailure("extraction", "ERROR: [generic] x: Requested format is not available. Use --list-formats")
        engine = FakeEngine(settings, self.url, {"native": capped, "generic": capped})
        discovery, rendered = FakeDiscovery(), FakeRendered()
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.url, settings, engine=engine, discovery=discovery, rendered=rendered, notify=lambda text: None)
        self.assertEqual(caught.exception.category, "config")
        self.assertEqual(discovery.calls, [])
        self.assertEqual(rendered.calls, [])

    def test_audio_is_required_only_when_the_source_advertises_it(self):
        seen = []
        verify = lambda path, decode, require_audio: seen.append(require_audio) or self.media
        self.run_case(verify=verify, info={"formats": [{"vcodec": "avc1", "acodec": "none"}]})
        self.run_case(verify=verify, info={"formats": [{"vcodec": "avc1", "acodec": "none"}, {"vcodec": "none", "acodec": "mp4a.40.2"}]})
        self.assertEqual(seen, [False, True])

    def test_non_extraction_failures_do_not_trigger_fallback(self):
        for category in ["authentication", "access", "runtime", "network", "filesystem", "protected"]:
            engine = FakeEngine(self.settings, self.url, {"native": DownloadFailure(category, "fixture")})
            with self.subTest(category=category), self.assertRaises(DownloadFailure):
                run_download(self.url, self.settings, engine=engine, notify=lambda text: None)
            self.assertEqual(len(engine.calls), 1)

    def test_download_failure_preserves_partial_and_never_switches_extractors(self):
        engine = FakeEngine(self.settings, self.url, download_error=DownloadFailure("extraction", "late error"))
        partial = Path(str(engine.path) + ".part")
        partial.write_bytes(b"resumable bytes")
        with self.assertRaises(DownloadFailure):
            run_download(self.url, self.settings, engine=engine, notify=lambda text: None)
        self.assertEqual([c[0] for c in engine.calls], ["native"])
        self.assertEqual(partial.read_bytes(), b"resumable bytes")

    def test_existing_completed_file_is_preserved_and_verified(self):
        engine = FakeEngine(self.settings, self.url)
        engine.path.write_bytes(b"existing completed media")
        before = engine.path.stat().st_mtime_ns
        checked = []
        result = run_download(self.url, self.settings, engine=engine, verify=lambda p, decode, require_audio: checked.append(p) or self.media, notify=lambda text: None)
        self.assertTrue(result.existing)
        self.assertEqual(engine.downloads, 0)
        self.assertEqual(engine.path.read_bytes(), b"existing completed media")
        self.assertEqual(engine.path.stat().st_mtime_ns, before)
        self.assertEqual(checked, [engine.path.resolve()])

    def test_bad_existing_media_is_not_overwritten_or_retried(self):
        engine = FakeEngine(self.settings, self.url)
        engine.path.write_bytes(b"damaged")
        def verify(path, decode, require_audio):
            raise DownloadFailure("verification", "bad media")
        with self.assertRaises(DownloadFailure):
            run_download(self.url, self.settings, engine=engine, verify=verify, notify=lambda text: None)
        self.assertEqual(engine.downloads, 0)
        self.assertEqual(engine.path.read_bytes(), b"damaged")
        self.assertEqual(len(engine.calls), 1)

    def test_quality_changes_have_distinct_partial_and_final_names(self):
        low = Settings(output_dir=self.settings.output_dir, max_height=720)
        self.assertNotEqual(output_stem(self.url, low), output_stem(self.url, self.settings))
        self.assertNotIn("private", output_stem(self.url, low))
        self.assertNotIn("?", output_stem(self.url, low))

    def test_actual_media_must_respect_requested_height_cap(self):
        settings = Settings(output_dir=self.settings.output_dir, max_height=720)
        engine = FakeEngine(settings, self.url)
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.url, settings, engine=engine, verify=lambda path, decode, require_audio: self.media, notify=lambda text: None)
        self.assertEqual(caught.exception.category, "verification")
        self.assertTrue(engine.path.is_file())
        self.assertEqual([c[0] for c in engine.calls], ["native"])

    def mp3_case(self, failures=(), *, info=None, discovery=None):
        """Audio-only download with conversion and MP3 verification faked; returns calls for inspection."""
        settings = replace(self.settings, audio_format="mp3")
        engine = FakeEngine(settings, self.url, failures, info=info)
        calls = {"convert": [], "verify_audio": []}

        def convert(source, target, title, strict=False):
            calls["convert"].append((Path(source).name, Path(target).name, title))
            Path(target).write_bytes(b"mp3")
            return Path(target)

        def verify_audio(path, decode):
            calls["verify_audio"].append(Path(path).name)
            return Media(0, 0, 1, 3, "mp3")

        result = run_download(self.url, settings, engine=engine, discovery=discovery or FakeDiscovery(urls=()),
                              rendered=FakeRendered(urls=()), notify=lambda text: None,
                              verify=lambda *args, **kwargs: self.fail("video verification in MP3 mode"),
                              convert=convert, verify_audio=verify_audio)
        return result, engine, calls, output_stem(self.url, settings)

    def test_mp3_converts_the_download_and_verifies_audio_only(self):
        result, engine, calls, stem = self.mp3_case(info={"id": "fixture", "title": "Song"})
        self.assertEqual(engine.downloads, 1)
        self.assertEqual(calls["convert"], [(engine.path.name, stem + ".mp3", "Song")])
        self.assertEqual(calls["verify_audio"], [stem + ".mp3"])
        self.assertEqual((result.path.name, result.existing, result.media.container), (stem + ".mp3", False, "mp3"))

    def test_existing_mp3_is_reused_but_a_video_of_the_same_link_is_not(self):
        settings = replace(self.settings, audio_format="mp3")
        stem = output_stem(self.url, settings)
        (self.settings.output_dir / (stem + ".mp4")).write_bytes(b"the video")
        result, engine, calls, _ = self.mp3_case()
        self.assertEqual((engine.downloads, len(calls["convert"])), (1, 1))
        result, engine, calls, _ = self.mp3_case()
        self.assertEqual((engine.downloads, calls["convert"], result.existing), (0, [], True))
        self.assertEqual(calls["verify_audio"], [stem + ".mp3"])

    def test_mp3_of_a_silent_video_fails_before_downloading(self):
        silent = {"id": "fixture", "formats": [{"format_id": "v", "vcodec": "h264", "acodec": "none"}]}
        with self.assertRaises(DownloadFailure) as caught:
            self.mp3_case(info=silent)
        self.assertEqual(caught.exception.category, "no_audio")

    def test_mp3_moves_past_a_discovered_address_without_audio(self):
        silent = {"id": "fixture", "formats": [{"format_id": "v", "vcodec": "h264", "acodec": "none"}]}

        class Engine(FakeEngine):
            def open(self, route, headers=None, cookies=()):
                self.info = silent if len(self.calls) == 2 else {"id": "fixture"}
                return super().open(route, headers, cookies)

        settings = replace(self.settings, audio_format="mp3")
        engine = Engine(settings, self.url, ["native", "generic"])
        result = run_download(self.url, settings, engine=engine, discovery=FakeDiscovery(urls=(FIRST, SECOND)),
                              rendered=FakeRendered(urls=()), notify=lambda text: None,
                              convert=lambda source, target, title, strict=False: (Path(target).write_bytes(b"mp3"), Path(target))[1],
                              verify_audio=lambda path, decode: Media(0, 0, 1, 3, "mp3"))
        self.assertEqual([c[1] for c in engine.calls[2:]], [FIRST, SECOND])
        self.assertEqual((result.route, engine.downloads), ("discovered", 1))

    def test_mp3_moves_past_a_discovered_file_that_turns_out_silent(self):
        # The formats did not say (plain files rarely do); the conversion finds no audio in the first guess.
        settings = replace(self.settings, audio_format="mp3")
        sources = []

        def convert(source, target, title, strict=False):
            sources.append(Path(source).name)
            if len(sources) == 1:
                raise DownloadFailure("no_audio", "silent preview")
            Path(target).write_bytes(b"mp3")
            return Path(target)

        def run(engine, urls):
            return run_download(self.url, settings, engine=engine, discovery=FakeDiscovery(urls=urls),
                                rendered=FakeRendered(urls=()), notify=lambda text: None, convert=convert,
                                verify_audio=lambda path, decode: Media(0, 0, 1, 3, "mp3"))

        engine = FakeEngine(settings, self.url, ["native", "generic"])
        result = run(engine, (FIRST, SECOND))
        self.assertEqual([c[1] for c in engine.calls[2:]], [FIRST, SECOND])
        self.assertEqual((result.route, engine.downloads, len(sources)), ("discovered", 2, 2))
        # The page's own address is not a guess: its silent file ends the job.
        result.path.unlink()
        sources.clear()
        engine = FakeEngine(settings, self.url)
        with self.assertRaises(DownloadFailure) as caught:
            run(engine, (FIRST,))
        self.assertEqual((caught.exception.category, len(engine.calls)), ("no_audio", 1))

    def test_analysis_keeps_mp3_open_when_only_a_guessed_address_is_silent(self):
        from video_downloader import support_worker
        silent = {"id": "fixture", "formats": [{"format_id": "v", "vcodec": "h264", "acodec": "none", "height": 360}]}

        def probe(failures):
            engine = FakeEngine(self.settings, self.url, failures, info=silent)
            with patch.object(support_worker, "YtDlpEngine", lambda *args: engine):
                return support_worker.probe_url(self.url, {}, self.settings.output_dir,
                                                discovery=FakeDiscovery(urls=(FIRST,)), rendered=FakeRendered(urls=()))

        # The page's own formats are authoritative; a discovered address may be a silent preview.
        self.assertEqual([(p["route"], p["audio"]) for p in (probe(()), probe(["native", "generic"]))],
                         [("native", False), ("discovered", None)])

    def test_only_silent_discovered_addresses_report_no_audio(self):
        silent = {"id": "fixture", "formats": [{"format_id": "v", "vcodec": "h264", "acodec": "none"}]}
        with self.assertRaises(DownloadFailure) as caught:
            self.mp3_case(["native", "generic"], info=silent, discovery=FakeDiscovery(urls=(FIRST,)))
        self.assertEqual(caught.exception.category, "no_audio")


if __name__ == "__main__":
    unittest.main()
