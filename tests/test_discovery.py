from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from video_downloader.config import Settings
from video_downloader.discovery import PageDiscovery, PageFetcher, media_urls_in_text
from video_downloader.errors import DownloadFailure


PAGE = "https://page.example.test/watch/123"
PLAYER = "https://player.example.test/embed/abc"


def offline_dns():
    """Test hosts never resolve; unresolvable names count as public."""
    return patch("video_downloader.discovery.socket.getaddrinfo", side_effect=OSError)


class FakeFetch:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise DownloadFailure("access", "not found", 404)
        return url, page


def discover(pages, url=PAGE, **kwargs):
    fetch = FakeFetch(pages)
    with offline_dns():
        return PageDiscovery(fetch=fetch, **kwargs).discover(url, Settings()), fetch


class DiscoveryTests(unittest.TestCase):
    def test_iframe_player_script_manifest_is_found_with_player_referer(self):
        player = '<script>var cfg = {"src":"https:\\/\\/cdn.example.test\\/v\\/master.m3u8?t=1\\u0026s=2"};</script>'
        page = f'<html><head><meta property="og:title" content="Fixture title"></head><body><iframe src="{PLAYER}"></iframe></body></html>'
        candidates, fetch = discover({PAGE: page, PLAYER: player})
        self.assertEqual(candidates[0].url, "https://cdn.example.test/v/master.m3u8?t=1&s=2")
        self.assertEqual(candidates[0].headers, {"Referer": PLAYER})
        self.assertEqual(candidates[0].title, "Fixture title")
        self.assertEqual(candidates[0].kind, "media")
        # The player page itself is still offered last, for yt-dlp's own extractors.
        self.assertEqual((candidates[-1].url, candidates[-1].kind), (PLAYER, "page"))
        self.assertEqual(fetch.calls[1][1]["Referer"], PAGE)

    def test_video_tags_og_video_and_relative_sources(self):
        page = ('<title> Plain\n title </title><meta property="og:video" content="//media.example.test/a.mp4">'
                '<video><source src="/media/b.webm" type="video/webm"></video>')
        candidates, _ = discover({PAGE: page})
        urls = [c.url for c in candidates]
        self.assertEqual(urls, ["https://media.example.test/a.mp4", "https://page.example.test/media/b.webm"])
        self.assertEqual(candidates[0].title, "Plain title")

    def test_manifests_rank_before_files_and_duplicates_are_removed(self):
        page = ('<video src="https://cdn.example.test/low.mp4"></video>'
                '<script>a="https://cdn.example.test/low.mp4"; b="https://cdn.example.test/hls/index.m3u8"</script>')
        candidates, _ = discover({PAGE: page})
        self.assertEqual([c.url for c in candidates], ["https://cdn.example.test/hls/index.m3u8", "https://cdn.example.test/low.mp4"])

    def test_private_network_addresses_are_dropped_for_public_pages(self):
        page = ('<video src="http://127.0.0.1/x.mp4"></video><video src="http://10.0.0.5/y.m3u8"></video>'
                '<iframe src="http://192.168.0.1/admin"></iframe><video src="https://cdn.example.test/ok.mp4"></video>')
        candidates, fetch = discover({PAGE: page})
        self.assertEqual([c.url for c in candidates], ["https://cdn.example.test/ok.mp4"])

    def test_private_pages_may_reference_private_media(self):
        url = "http://127.0.0.1:8080/watch"
        candidates, _ = discover({url: '<video src="/v.mp4"></video>'}, url=url)
        self.assertEqual([c.url for c in candidates], ["http://127.0.0.1:8080/v.mp4"])

    def test_first_page_failure_is_reported_when_nothing_was_found(self):
        with self.assertRaises(DownloadFailure) as caught:
            discover({PAGE: DownloadFailure("authentication", "login")})
        self.assertEqual(caught.exception.category, "authentication")

    def test_failed_frame_does_not_hide_other_results(self):
        page = f'<iframe src="{PLAYER}"></iframe><iframe src="https://other.example.test/p"></iframe>'
        other = '<video src="https://cdn.example.test/v.mp4"></video>'
        candidates, _ = discover({PAGE: page, PLAYER: DownloadFailure("network", "reset"), "https://other.example.test/p": other})
        self.assertEqual(candidates[0].url, "https://cdn.example.test/v.mp4")

    def test_frame_cycles_and_depth_are_bounded(self):
        pages = {PAGE: f'<iframe src="{PLAYER}"></iframe>',
                 PLAYER: f'<iframe src="{PAGE}"></iframe><iframe src="https://deep.example.test/1"></iframe>',
                 "https://deep.example.test/1": '<iframe src="https://deep.example.test/2"></iframe>',
                 "https://deep.example.test/2": '<video src="https://cdn.example.test/too-deep.mp4"></video>'}
        candidates, fetch = discover(pages)
        fetched = [url for url, _ in fetch.calls]
        self.assertEqual(fetched, [PAGE, PLAYER, "https://deep.example.test/1"])
        self.assertNotIn("https://cdn.example.test/too-deep.mp4", [c.url for c in candidates])

    def test_failed_frames_count_toward_the_request_limit(self):
        frames = "".join(f'<iframe src="https://f{n}.example.test/"></iframe>' for n in range(20))
        candidates, fetch = discover({PAGE: frames})
        self.assertEqual(len(fetch.calls), 7)  # the page and six frames, even though every frame failed
        self.assertTrue(all(c.kind == "page" for c in candidates))

    def test_nothing_found_returns_no_candidates(self):
        candidates, _ = discover({PAGE: "<html><body>No player here</body></html>"})
        self.assertEqual(candidates, [])

    def test_script_escapes_and_protocol_relative_urls(self):
        text = 'a="\\/\\/cdn.example.test\\/a.mpd" b="https:\\u002F\\u002Fcdn.example.test\\u002Fb.mp4?x=1&amp;y=2"'
        self.assertEqual(media_urls_in_text(text, PAGE), ["https://cdn.example.test/a.mpd", "https://cdn.example.test/b.mp4?x=1&y=2"])


def response(status, headers=None, body=b""):
    result = Mock(status_code=status, headers=headers or {})
    result.iter_content = Mock(return_value=[body])
    result.__enter__ = Mock(return_value=result)
    result.__exit__ = Mock(return_value=False)
    return result


def session_with(*responses):
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.get.side_effect = list(responses)
    return session


class FetcherTests(unittest.TestCase):
    def test_redirect_to_private_network_is_blocked_before_second_request(self):
        session = session_with(response(302, {"Location": "http://127.0.0.1/admin"}))
        with offline_dns(), patch("requests.Session", return_value=session), self.assertRaises(DownloadFailure):
            PageFetcher(5, allow_private=False)(PAGE, {})
        self.assertEqual(session.get.call_count, 1)
        self.assertFalse(session.trust_env)

    def test_status_codes_map_to_categories(self):
        for status, category in [(401, "authentication"), (403, "access"), (404, "access"), (500, "network")]:
            session = session_with(response(status))
            with self.subTest(status=status), offline_dns(), patch("requests.Session", return_value=session), self.assertRaises(DownloadFailure) as caught:
                PageFetcher(5, allow_private=False)(PAGE, {})
            self.assertEqual(caught.exception.category, category)

    def test_binary_responses_are_not_read_and_utf8_is_the_default(self):
        with offline_dns(), patch("requests.Session", return_value=session_with(response(200, {"Content-Type": "video/mp4"}, b"\x00"))):
            self.assertEqual(PageFetcher(5, False)(PAGE, {}), (PAGE, ""))
        page = "<title>한글 제목</title>".encode("utf-8")
        with offline_dns(), patch("requests.Session", return_value=session_with(response(200, {"Content-Type": "text/html"}, page))):
            self.assertEqual(PageFetcher(5, False)(PAGE, {})[1], "<title>한글 제목</title>")


if __name__ == "__main__":
    unittest.main()
