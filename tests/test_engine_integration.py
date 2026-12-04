"""Real yt-dlp/FFmpeg checks against a loopback server and synthetic media."""

from contextlib import nullcontext
from functools import partial
from dataclasses import replace
import hashlib
import hmac
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from video_downloader.app import output_stem, run_download
from video_downloader.config import Settings
from video_downloader.engine import YtDlpEngine, convert_to_mp3, verify_media, verify_mp3
from video_downloader.errors import DownloadFailure
from video_downloader.runtime import tool


class EngineIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="video-downloader-test-")
        cls.root = Path(cls.directory.name)
        cls.media = cls.root / "fixture.mp4"
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x90:r=10", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "0.6", "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(cls.media)], capture_output=True, check=True)
        subprocess.run([tool("ffmpeg"), "-v", "error", "-i", str(cls.media), "-c", "copy", "-f", "mpegts", str(cls.root / "segment.ts")], capture_output=True, check=True)
        (cls.root / "incomplete.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:0.6,\nsegment.ts\n#EXTINF:0.6,\nmissing.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
        (cls.root / "unknown-height.html").write_text('<html><title>Fixture</title><video><source src="/fixture.mp4" type="video/mp4"></video></html>', encoding="utf-8")
        (cls.root / "known-height.html").write_text('<html><title>Fixture</title><video><source src="/fixture.mp4" type="video/mp4" width="160" height="90"></video></html>', encoding="utf-8")
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x90:r=10", "-t", "0.6", "-c:v", "libx264", "-an", str(cls.root / "silent.mp4")], capture_output=True, check=True)
        # yt-dlp's generic extractor treats an HLS VOD shorter than one second as live.
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x90:r=10", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "1.5", "-c:v", "libx264", "-c:a", "aac", "-f", "mpegts", str(cls.root / "long.ts")], capture_output=True, check=True)
        (cls.root / "complete.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.5,\nlong.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
        (cls.root / "empty.html").write_text("<html><title>Nothing</title><body>No player</body></html>", encoding="utf-8")
        (cls.root / "discovery-page.html").write_text('<html><head><meta property="og:title" content="Discovery fixture"></head><body><div id="app"></div><iframe data-src="/discovery-player.html"></iframe></body></html>', encoding="utf-8")
        # The player exists only after JavaScript runs, sets a cookie and fetches its
        # manifest; the CDN path needs both that cookie and the player as Referer.
        (cls.root / "rendered-page.html").write_text(
            "<html><title>Rendered fixture</title><body><div id=app></div><script>setTimeout(()=>{"
            "const f=document.createElement('iframe');f.src='/rendered-player.html';f.width=640;f.height=360;"
            "document.getElementById('app').appendChild(f);},200);</script></body></html>", encoding="utf-8")
        (cls.root / "rendered-player.html").write_text(
            "<html><body><video width=600 height=340></video><script>document.cookie='vd=1; path=/';"
            "fetch(['/cookie/','complete','.m3u8'].join('')).catch(()=>{});</script></body></html>", encoding="utf-8")
        (cls.root / "guarded-page.html").write_text('<html><title>Guarded</title><video><source src="/guarded/fixture.mp4" type="video/mp4"></video></html>', encoding="utf-8")
        cls.referers = []
        cls.cookie_requests = []
        cls.guarded_requests = []
        cls.signed_requests = []

        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                # /ref/... is served only with the player page as Referer, like a hotlink-protected CDN.
                if self.path.startswith("/ref/"):
                    referer = self.headers.get("Referer", "")
                    cls.referers.append(referer)
                    if not referer.endswith("/discovery-player.html"):
                        self.send_error(403)
                        return
                    self.path = self.path[4:]
                elif self.path.startswith("/cookie/"):
                    allowed = (self.headers.get("Referer", "").endswith("/rendered-player.html")
                               and "vd=1" in self.headers.get("Cookie", ""))
                    cls.cookie_requests.append((self.path, allowed))
                    if not allowed:
                        self.send_error(403)
                        return
                    self.path = self.path[7:]
                elif self.path.startswith("/guarded/"):
                    # Stand-in for bot protection: loopback HTTP cannot compare TLS fingerprints,
                    # so it refuses requests without the client hints a browser (or impersonation) sends.
                    browser = bool(self.headers.get("Sec-Ch-Ua"))
                    cls.guarded_requests.append((self.path, browser))
                    if not browser:
                        self.send_error(403)
                        return
                    self.path = self.path[8:]
                elif self.path.startswith("/signed-cdn/"):
                    # A CDN serving signed addresses (?e=expiry&t=token) only to the site's own
                    # player: a request must name a page of the site and come from a media
                    # element. Direct downloads (no Sec-Fetch-Dest: video) are refused.
                    address = urlsplit(self.path)
                    query = parse_qs(address.query)
                    expiry, token = query.get("e", [""])[0], query.get("t", [""])[0]
                    signed = (expiry.isdigit() and int(expiry) > time.time()
                              and hmac.compare_digest(token, cls.sign(address.path, expiry)))
                    referer, dest = self.headers.get("Referer", ""), self.headers.get("Sec-Fetch-Dest")
                    allowed = signed and referer.startswith(cls.base + "/signed/") and dest == "video"
                    if "/locked/" in address.path:
                        # This one also needs a cookie that only the page's script sets.
                        allowed = allowed and "vdp=1" in self.headers.get("Cookie", "")
                    cls.signed_requests.append((referer, dest, allowed))
                    if not allowed:
                        self.send_error(403)
                        return
                    self.path = "/" + address.path.rsplit("/", 1)[-1].replace("original", "fixture")
                super().do_GET()

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(cls.root)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        # Browser analysis keeps its temporary profiles under LOCALAPPDATA; isolate them.
        cls.appdata = patch.dict(os.environ, {"LOCALAPPDATA": str(cls.root / "appdata")})
        cls.appdata.start()
        # The address is JSON-escaped inside a script, as player configs usually are.
        escaped = json.dumps({"sources": [{"file": cls.base + "/ref/complete.m3u8"}]}).replace("/", "\\/")
        (cls.root / "discovery-player.html").write_text(f"<html><script>window.playerConfig = {escaped};</script></html>", encoding="utf-8")
        # A wiki-style page: a plyr-wrapped <video> that discourages saving, whose <source>
        # is a signed address on the CDN (synthetic structure; no real site is involved).
        expiry = str(int(time.time()) + 3600)
        (cls.root / "signed").mkdir()
        for name, media_path, script in (
                ("page.html", "/signed-cdn/videos/SITE_C/2026/10/0000-fixture/original.mp4", ""),
                ("locked-page.html", "/signed-cdn/videos/SITE_C/2026/10/locked/original.mp4",
                 "<script>document.cookie='vdp=1; path=/'</script>")):
            cdn = cls.base + media_path.rsplit("/", 1)[0]
            (cls.root / "signed" / name).write_text(
                f'<html><head><title>Signed fixture</title>{script}</head><body><div class="plyr__video-wrapper">'
                f'<video controlslist="nodownload noremoteplayback" preload="metadata" poster="{cdn}/original-thumbnail.webp" '
                f'oncontextmenu="return false;" data-poster="{cdn}/original-thumbnail.webp">'
                f'<source src="{cls.base}{media_path}?e={expiry}&amp;t={cls.sign(media_path, expiry)}" type="video/mp4"></video>'
                f'<div class="plyr__poster" style="background-image: url(&quot;{cdn}/original-thumbnail.webp&quot;);"></div>'
                '</div></body></html>', encoding="utf-8")

    @staticmethod
    def sign(path, expiry):
        return hmac.new(b"fixture-secret", f"{path}:{expiry}".encode(), hashlib.sha256).hexdigest()[:20]

    @classmethod
    def tearDownClass(cls):
        cls.appdata.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.directory.cleanup()

    def settings(self, suffix):
        return Settings(output_dir=self.root / suffix, retries=0, timeout=2, verify_decode=True)

    def test_cli_downloads_real_file_and_preserves_completed_output(self):
        url = self.base + "/fixture.mp4"
        settings = self.settings("cli")
        args = [sys.executable, "-X", "utf8", str(ROOT / "scripts/download.py"), url, "--output", str(settings.output_dir), "--verify-decode", "--retries", "0"]
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = settings.output_dir / (output_stem(url, settings) + ".mp4")
        self.assertTrue(path.is_file())
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        again = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=45)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("기존 파일 확인 완료", again.stdout)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.assertFalse(list(settings.output_dir.glob("*.part")))

    def test_explicit_generic_session_downloads_and_verifies_media(self):
        url = self.base + "/fixture.mp4"
        settings = self.settings("generic")
        settings.output_dir.mkdir()
        engine = YtDlpEngine(settings, output_stem(url, settings), lambda text: None)
        with engine.open("generic") as session:
            info = session.extract(url)
            path = session.download(info)
        media = verify_media(path, decode=True)
        self.assertEqual((media.width, media.height), (160, 90))

    def test_unknown_html5_height_is_verified_after_capped_download(self):
        settings = replace(self.settings("unknown-height"), max_height=100)
        result = run_download(self.base + "/unknown-height.html", settings, notify=lambda message: None)
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertEqual(result.route, "native")

    def test_unknown_html5_height_over_cap_fails_and_preserves_file(self):
        settings = replace(self.settings("unknown-height-over-cap"), max_height=80)
        messages = []
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.base + "/unknown-height.html", settings, notify=messages.append)
        self.assertEqual(caught.exception.category, "verification")
        files = list(settings.output_dir.glob("*.mp4"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), self.media.read_bytes())
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중..."])

    def test_known_html5_height_over_cap_is_excluded_before_download(self):
        settings = replace(self.settings("known-height-over-cap"), max_height=80)
        messages = []
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.base + "/known-height.html", settings, notify=messages.append)
        self.assertEqual(caught.exception.category, "config")
        self.assertFalse(list(settings.output_dir.glob("*.mp4")))
        # Page discovery would find the same file without its height and bypass the cap.
        self.assertNotIn("페이지 분석 추출 시도 중...", messages)

    def test_missing_hls_fragment_fails_without_switching_or_claiming_success(self):
        messages = []
        settings = self.settings("incomplete")
        with self.assertRaises(DownloadFailure):
            run_download(self.base + "/incomplete.m3u8", settings, notify=messages.append)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중..."])
        self.assertFalse(list(settings.output_dir.glob("*.mp4")))
        self.assertTrue(list(settings.output_dir.glob("*.part")))

    def test_iframe_player_manifest_is_discovered_and_downloaded_with_referer(self):
        from video_downloader.support_worker import probe_url
        page_url = self.base + "/discovery-page.html"
        messages = []
        probe = probe_url(page_url, {"max_height": 100}, self.root / "discovery-probe")
        self.assertEqual((probe["status"], probe["route"], probe["title"]), ("found", "discovered", "Discovery fixture"))
        result = run_download(page_url, replace(self.settings("discovered"), max_height=100), notify=messages.append)
        self.assertEqual(result.route, "discovered")
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertTrue(result.media.audio)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중...", "일반 추출 시도 중...", "페이지 분석 추출 시도 중..."])
        self.assertTrue(self.referers, "the Referer-checked manifest was never requested")
        self.assertTrue(all(value == self.base + "/discovery-player.html" for value in self.referers))

    def test_javascript_player_is_found_by_browser_analysis(self):
        if not (ROOT / "build/render-probe/render_probe.exe").is_file():
            self.skipTest("render_probe.exe is not built; run scripts/build_render_probe.py")
        from video_downloader.support_worker import probe_url
        page_url = self.base + "/rendered-page.html"
        messages = []
        try:
            result = run_download(page_url, self.settings("rendered"), notify=messages.append)
        except DownloadFailure as error:
            if "WebView2 Runtime" in error.detail:
                self.skipTest("Microsoft Edge WebView2 Runtime is not installed")
            raise
        self.assertEqual(result.route, "rendered")
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertTrue(result.media.audio)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")],
                         ["기본 추출 시도 중...", "일반 추출 시도 중...", "브라우저 분석 추출 시도 중..."])
        # yt-dlp repeated the request with the private session's cookie and Referer.
        self.assertTrue(any(allowed for path, allowed in self.cookie_requests if path.endswith(".ts")))
        self.assertEqual(list((self.root / "appdata/VideoDownloaderApp/render").glob("probe-*")), [])
        probe = probe_url(page_url, {"max_height": None}, self.root / "rendered-probe")
        self.assertEqual((probe["status"], probe["route"]), ("found", "rendered"))

    def test_page_refusing_plain_clients_is_fetched_as_a_browser(self):
        from video_downloader.app import BLOCKED_NOTE
        from video_downloader.support_worker import probe_url
        page_url = self.base + "/guarded/guarded-page.html"
        probe = probe_url(page_url, {"max_height": None}, self.root / "guarded-probe")
        self.assertEqual((probe["status"], probe["route"]), ("found", "native"))
        messages = []
        result = run_download(page_url, self.settings("guarded"), notify=messages.append)
        self.assertEqual(result.route, "native")
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertTrue(result.media.audio)
        self.assertIn(BLOCKED_NOTE, messages)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중...", "기본 추출 시도 중..."])
        # The first, plain request was refused; the page and the media were then fetched as a browser.
        self.assertIn(("/guarded/guarded-page.html", False), self.guarded_requests)
        self.assertIn(("/guarded/fixture.mp4", True), self.guarded_requests)
        self.assertNotIn(("/guarded/fixture.mp4", False), self.guarded_requests)

    def test_page_refusing_plain_clients_without_impersonation_reports_403(self):
        messages = []
        with patch.object(YtDlpEngine, "can_impersonate", False), \
                patch("video_downloader.rendered.RenderedDiscovery.discover", return_value=[]):
            with self.assertRaises(DownloadFailure) as caught:
                run_download(self.base + "/guarded/guarded-page.html", self.settings("guarded-plain"), notify=messages.append)
        self.assertEqual((caught.exception.category, caught.exception.http_status), ("access", 403))
        # Every route was tried instead of stopping at the first refusal.
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중...", "일반 추출 시도 중..."])
        self.assertTrue(any("브라우저로 페이지를 열어" in m for m in messages))

    def signed_case(self, suffix, **patches):
        from video_downloader.app import BLOCKED_NOTE
        page_url = self.base + "/signed/page.html"
        messages, events = [], []
        start = len(self.signed_requests)
        with patch.multiple(YtDlpEngine, **patches) if patches else nullcontext():
            result = run_download(page_url, self.settings(suffix), notify=messages.append,
                                  event=lambda **data: events.append(data))
        self.assertEqual(result.route, "native")
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertTrue(result.media.audio)
        self.assertIn(BLOCKED_NOTE, messages)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")], ["기본 추출 시도 중...", "기본 추출 시도 중..."])
        self.assertIn({"type": "mode", "browser": True}, events)
        self.assertIn("downloading", [item.get("phase") for item in events if item["type"] == "phase"])
        requests = self.signed_requests[start:]
        # yt-dlp named the page but asked like a direct download and was refused; the repeat
        # asked as the page's <video> element and was served.
        self.assertEqual(requests[0], (page_url, None, False))
        self.assertIn((page_url, "video", True), requests)
        self.assertFalse(list(self.settings(suffix).output_dir.glob("*.part")))
        return result

    def test_signed_cdn_source_refusing_requests_without_the_page_is_downloaded(self):
        self.signed_case("signed")

    def test_signed_cdn_source_is_downloaded_without_impersonation(self):
        # The Referer alone satisfies a hotlink check, so curl_cffi is not required for this case.
        self.signed_case("signed-plain", can_impersonate=False)

    def test_signed_source_refused_to_every_request_but_the_page_player_comes_from_the_hidden_browser(self):
        if not (ROOT / "build/render-probe/render_probe.exe").is_file():
            self.skipTest("render_probe.exe is not built; run scripts/build_render_probe.py")
        from video_downloader.app import MEDIA_BLOCKED_NOTE
        page_url = self.base + "/signed/locked-page.html"
        messages, events = [], []
        start = len(self.signed_requests)
        try:
            result = run_download(page_url, self.settings("signed-locked"), notify=messages.append,
                                  event=lambda **data: events.append(data))
        except DownloadFailure as error:
            if "WebView2 Runtime" in error.detail:
                self.skipTest("Microsoft Edge WebView2 Runtime is not installed")
            raise
        self.assertEqual(result.route, "rendered")
        self.assertEqual((result.media.width, result.media.height), (160, 90))
        self.assertIn(MEDIA_BLOCKED_NOTE, messages)
        self.assertEqual([m for m in messages if m.endswith("시도 중...")][:2], ["기본 추출 시도 중...", "기본 추출 시도 중..."])
        requests = self.signed_requests[start:]
        # Refused without the script's cookie, even as the player; served to the browser and
        # then to yt-dlp repeating the browser's request (its cookie, Referer and player headers).
        self.assertIn((page_url, "video", False), requests)
        self.assertGreaterEqual(sum(allowed for _, _, allowed in requests), 2)
        self.assertFalse(list(self.settings("signed-locked").output_dir.glob("*.part")))

    def test_page_without_media_reports_unsupported(self):
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.base + "/empty.html", self.settings("empty"), notify=lambda message: None)
        self.assertEqual(caught.exception.category, "unsupported")
        self.assertFalse(list((self.root / "empty").glob("*.mp4")))

    def test_silent_video_is_accepted_when_the_source_has_no_audio(self):
        result = run_download(self.base + "/silent.mp4", self.settings("silent"), notify=lambda message: None)
        self.assertFalse(result.media.audio)
        with self.assertRaises(DownloadFailure) as caught:
            verify_media(result.path, require_audio=True)
        self.assertEqual(caught.exception.category, "verification")

    def test_mp3_keeps_only_the_audio_and_leaves_no_intermediate(self):
        url = self.base + "/fixture.mp4"
        settings = self.settings("mp3")
        args = [sys.executable, "-X", "utf8", str(ROOT / "scripts/download.py"), url, "--output", str(settings.output_dir),
                "--audio-format", "mp3", "--verify-decode", "--retries", "0"]
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("MP3 ·", result.stdout)
        path = settings.output_dir / (output_stem(url, settings) + ".mp3")
        self.assertEqual(sorted(p.name for p in settings.output_dir.iterdir()), [path.name])
        media = verify_mp3(path, decode=True)
        self.assertAlmostEqual(media.duration, 0.6, delta=0.2)
        probe = json.loads(subprocess.run([tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,codec_name,bit_rate",
                                           "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual([(s["codec_type"], s["codec_name"]) for s in probe["streams"]], [("audio", "mp3")])
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        again = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("기존 파일 확인 완료", again.stdout)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_mp3_from_a_page_and_an_hls_stream(self):
        for name, url in (("mp3-page", self.base + "/unknown-height.html"), ("mp3-hls", self.base + "/complete.m3u8")):
            settings = replace(self.settings(name), audio_format="mp3")
            result = run_download(url, settings, notify=lambda message: None)
            self.assertEqual((result.path.suffix, result.media.container), (".mp3", "mp3"))
            self.assertEqual([p.name for p in settings.output_dir.iterdir()], [result.path.name])

    def test_mp3_of_a_video_without_audio_fails_and_removes_the_download(self):
        settings = replace(self.settings("mp3-silent"), audio_format="mp3")
        with self.assertRaises(DownloadFailure) as caught:
            run_download(self.base + "/silent.mp4", settings, notify=lambda message: None)
        self.assertEqual(caught.exception.category, "no_audio")
        self.assertEqual(list(settings.output_dir.iterdir()), [])

    def test_mp3_check_refuses_a_video_file(self):
        with self.assertRaises(DownloadFailure):
            verify_mp3(self.media)
        renamed = self.root / "video-named.mp3"
        shutil.copyfile(self.media, renamed)
        with self.assertRaises(DownloadFailure) as caught:
            verify_mp3(renamed)
        self.assertEqual(caught.exception.category, "verification")
        # MP3 audio plus a picture stream is not what the conversion writes.
        pictured = self.root / "pictured.mp3"
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-f", "lavfi",
                        "-i", "color=c=red:s=32x32", "-t", "0.6", "-frames:v", "1", "-map", "0:a", "-map", "1:v",
                        "-c:a", "libmp3lame", "-c:v", "mjpeg", "-disposition:v", "attached_pic", str(pictured)],
                       capture_output=True, check=True)
        with self.assertRaises(DownloadFailure) as caught:
            verify_mp3(pictured)
        self.assertIn("음성 외", caught.exception.detail)
        # MP3 audio in another container under an .mp3 name.
        flv = self.root / "flv-inside.mp3"
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", "-c:a", "libmp3lame",
                        "-f", "flv", str(flv)], capture_output=True, check=True)
        with self.assertRaises(DownloadFailure) as caught:
            verify_mp3(flv)
        self.assertIn("MP3 형식", caught.exception.detail)

    def test_mp3_of_damaged_audio_is_refused_instead_of_cut_short(self):
        # FFmpeg skips frames it cannot read and still exits 0: the MP3 would silently miss that audio.
        tone = self.root / "tone.aac"
        subprocess.run([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                        "-c:a", "aac", str(tone)], capture_output=True, check=True)
        data = tone.read_bytes()
        third = len(data) // 3
        for strict in (False, True):
            with self.subTest(strict=strict):
                folder = self.root / f"mp3-damaged-{strict}"
                folder.mkdir()
                source = folder / "x.source.aac"
                source.write_bytes(data[:third] + bytes(third) + data[2 * third:])
                with self.assertRaises(DownloadFailure) as caught:
                    convert_to_mp3(source, folder / "x.mp3", strict=strict)
                self.assertEqual(caught.exception.category, "verification")
                # The damaged download goes too, so a retry downloads it again.
                self.assertEqual(list(folder.iterdir()), [])
        # A glitch that loses almost nothing is kept, unless the full check (verify_decode) was asked for.
        for strict in (False, True):
            with self.subTest(glitch=True, strict=strict):
                folder = self.root / f"mp3-glitch-{strict}"
                folder.mkdir()
                source = folder / "x.source.aac"
                middle = len(data) // 2
                source.write_bytes(data[:middle] + bytes(200) + data[middle + 200:])
                if strict:
                    with self.assertRaises(DownloadFailure):
                        convert_to_mp3(source, folder / "x.mp3", strict=True)
                else:
                    convert_to_mp3(source, folder / "x.mp3")
                self.assertEqual([p.name for p in folder.iterdir()], [] if strict else ["x.mp3"])
        folder = self.root / "mp3-tone"
        folder.mkdir()
        shutil.copyfile(tone, folder / "x.source.aac")
        media = verify_mp3(convert_to_mp3(folder / "x.source.aac", folder / "x.mp3", strict=True), decode=True)
        self.assertAlmostEqual(media.duration, 5.0, delta=0.2)
        self.assertEqual([p.name for p in folder.iterdir()], ["x.mp3"])

    def test_mp3_is_finished_from_the_kept_download_after_a_cut_conversion(self):
        # Cancel ends the job's process tree, FFmpeg included: the download and a partial
        # .mp3.part stay. Running the job again leaves one whole MP3 and nothing else.
        url = self.base + "/unknown-height.html"
        settings = replace(self.settings("mp3-resume"), audio_format="mp3")

        class Killed(Exception):
            pass

        def killed(source, target, title="", strict=False):
            Path(str(target) + ".part").write_bytes(b"half an mp3")
            raise Killed()

        with self.assertRaises(Killed):
            run_download(url, settings, notify=lambda message: None, convert=killed)
        stem = output_stem(url, settings)
        self.assertEqual(sorted(p.name for p in settings.output_dir.iterdir()), [stem + ".mp3.part", stem + ".source.mp4"])
        result = run_download(url, settings, notify=lambda message: None)
        self.assertEqual(([p.name for p in settings.output_dir.iterdir()], result.existing), ([stem + ".mp3"], False))

    def test_cli_invalid_url_hides_credentials_and_returns_input_error(self):
        result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/download.py"), "https://user:SECRET@example.test/a?token=TOKEN"], capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("SECRET", result.stderr)
        self.assertNotIn("TOKEN", result.stderr)


if __name__ == "__main__":
    unittest.main()
