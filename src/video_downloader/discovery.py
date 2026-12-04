"""Generic media discovery for pages that yt-dlp cannot read on its own.

Nothing here names a site, host or path layout. The pasted page, its
iframes and their inline scripts are scanned for video manifests and media
files. Each address found is handed back to yt-dlp with the page that
referenced it as Referer, exactly as if the user had pasted it directly.
Addresses on private networks are dropped unless the pasted page itself
is on one.
"""

from dataclasses import dataclass
from html.parser import HTMLParser
import ipaddress
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

from .config import validate_url
from .errors import DownloadFailure

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
MAX_PAGE_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_FRAMES = 6
MAX_DEPTH = 2
MAX_CANDIDATES = 6
TIME_BUDGET_SECONDS = 60  # Whole page scan, including iframes that do not answer.

MANIFEST_EXTENSIONS = ("m3u8", "mpd")
FILE_EXTENSIONS = ("mp4", "m4v", "webm", "mov", "mkv")
_MEDIA_URL = re.compile(
    r"""(?P<url>(?:https?:)?//[^\s"'<>\\]+?\.(?P<ext>m3u8|mpd|mp4|m4v|webm|mov|mkv)"""
    r"""(?:\?[^\s"'<>\\]*)?)(?=["'\s<>\\,;)]|$)""", re.I)
_TITLE_CLEAN = re.compile(r"\s+")


@dataclass(frozen=True)
class DiscoveredSource:
    url: str
    headers: dict
    title: str | None = None
    kind: str = "media"  # "media" (manifest or file) or "page" (embedded player page)
    cookies: tuple = ()  # (host, name, value) from a rendered page's private session


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.frames, self.media, self.title_parts = [], [], []
        self.meta_title = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): value for key, value in attrs if value}
        if tag in {"iframe", "frame", "embed"}:
            for key in ("src", "data-src", "data-lazy-src"):
                if attrs.get(key):
                    self.frames.append(attrs[key])
                    break
        elif tag in {"video", "source", "audio"}:
            for key in ("src", "data-src"):
                if attrs.get(key):
                    self.media.append(attrs[key])
        elif tag == "meta":
            name = (attrs.get("property") or attrs.get("name") or "").lower()
            if name in {"og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"} and attrs.get("content"):
                self.media.append(attrs["content"])
            elif name in {"og:title", "twitter:title"} and attrs.get("content") and not self.meta_title:
                self.meta_title = attrs["content"]
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)

    @property
    def title(self):
        text = self.meta_title or "".join(self.title_parts)
        text = _TITLE_CLEAN.sub(" ", text or "").strip()
        return text[:300] or None


def _host_is_public(host):
    """Reject private, loopback and link-local destinations (SSRF guard)."""
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return True  # Unresolvable names fail later in the request itself.
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
            except ValueError:
                continue
    return all(address.is_global for address in addresses)


def unescape_script_text(text):
    """Undo the escaping scripts and JSON commonly apply to embedded URLs."""
    return (text.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
                .replace("\\u0026", "&").replace("&amp;", "&"))


def media_urls_in_text(text, base):
    found = []
    for match in _MEDIA_URL.finditer(unescape_script_text(text)):
        url = match.group("url")
        if url.startswith("//"):
            url = urlsplit(base).scheme + ":" + url
        found.append(url)
    return found


def _kind_rank(url):
    path = urlsplit(url).path.lower()
    if path.endswith(MANIFEST_EXTENSIONS):
        return 0
    if path.endswith(FILE_EXTENSIONS):
        return 1
    return 2


class PageFetcher:
    """Small, bounded HTML fetcher. Proxies from the environment are ignored."""

    def __init__(self, timeout, allow_private):
        self.timeout = timeout
        self.allow_private = allow_private

    def check(self, url):
        parsed = validate_url(url)
        if not self.allow_private and not _host_is_public(parsed.hostname):
            raise DownloadFailure("unsupported", "내부 네트워크 주소로 이어지는 페이지는 따라가지 않습니다.")
        return url

    def __call__(self, url, headers):
        try:
            import requests
        except ImportError:
            raise DownloadFailure("runtime", "페이지 분석에 필요한 requests가 없습니다.") from None
        with requests.Session() as session:
            session.trust_env = False
            try:
                for _ in range(MAX_REDIRECTS + 1):
                    self.check(url)
                    with session.get(url, headers=headers, timeout=self.timeout, stream=True, allow_redirects=False) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                raise DownloadFailure("unsupported", "리디렉션 주소가 없는 페이지입니다.")
                            url = urljoin(url, location)
                            continue
                        if response.status_code == 401:
                            raise DownloadFailure("authentication", "로그인이 필요한 페이지입니다.")
                        if response.status_code >= 400:
                            category = "access" if response.status_code in (403, 404, 410, 429) else "network"
                            raise DownloadFailure(category, f"페이지 HTTP 오류: {response.status_code}", response.status_code)
                        content_type = response.headers.get("Content-Type", "").lower()
                        if content_type and not any(kind in content_type for kind in ("html", "javascript", "json", "text/plain", "xml")):
                            return url, ""
                        chunks, size = [], 0
                        for chunk in response.iter_content(65536):
                            size += len(chunk)
                            if size > MAX_PAGE_BYTES:
                                break
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        # requests assumes ISO-8859-1 for text/* without a charset;
                        # web pages without one are UTF-8 in practice.
                        charset = requests.utils.get_encoding_from_headers(response.headers) if "charset=" in content_type else None
                        return url, body.decode(charset or "utf-8", errors="replace")
            except requests.RequestException as error:
                raise DownloadFailure("network", str(error)) from None
        raise DownloadFailure("unsupported", "페이지 리디렉션 횟수를 초과했습니다.")


class PageDiscovery:
    """Scan a page and a bounded number of its iframes for media addresses."""

    def __init__(self, fetch=None):
        self.fetch = fetch

    def discover(self, url, settings):
        start = validate_url(url)
        allow_private = not _host_is_public(start.hostname)
        fetch = self.fetch or PageFetcher(min(settings.timeout, 20), allow_private)
        base_headers = {"User-Agent": BROWSER_UA, "Accept-Language": "ko,en;q=0.8"}
        media, pages, seen_frames, title = [], [], {url}, None
        queue = [(url, None, 0)]
        failures = []
        attempts, deadline = 0, time.monotonic() + TIME_BUDGET_SECONDS
        while queue and attempts < MAX_FRAMES + 1 and (attempts == 0 or time.monotonic() < deadline):
            page_url, referer, depth = queue.pop(0)
            headers = dict(base_headers, **({"Referer": referer} if referer else {}))
            attempts += 1  # Failed requests count too: unanswered iframes must not add up.
            try:
                final_url, text = fetch(page_url, headers)
            except DownloadFailure as error:
                if page_url == url and not media:
                    raise
                failures.append(error)
                continue
            parser = _PageParser()
            parser.feed(text)  # html.parser is lenient: malformed markup does not raise.
            if page_url == url:
                title = parser.title
            for value in parser.media:
                media.append((urljoin(final_url, value.strip()), final_url))
            for value in media_urls_in_text(text, final_url):
                media.append((value, final_url))
            for value in parser.frames:
                frame = urljoin(final_url, value.strip())
                if urlsplit(frame).scheme not in {"http", "https"} or frame in seen_frames:
                    continue
                seen_frames.add(frame)
                pages.append((frame, final_url))
                if depth < MAX_DEPTH:
                    queue.append((frame, final_url, depth + 1))
        def usable(candidate):
            try:
                parsed = validate_url(candidate)
            except DownloadFailure:
                return False
            return allow_private or _host_is_public(parsed.hostname)

        candidates, seen = [], set()
        ordered = sorted(enumerate(media), key=lambda item: (_kind_rank(item[1][0]), item[0]))
        for _, (media_url, referer) in ordered:
            if media_url in seen or _kind_rank(media_url) == 2 or not usable(media_url):
                continue
            seen.add(media_url)
            # Only the Referer is passed on; yt-dlp keeps its own browser headers.
            candidates.append(DiscoveredSource(media_url, {"Referer": referer}, title, "media"))
        for frame, referer in pages:
            if frame in seen or not usable(frame):
                continue
            seen.add(frame)
            candidates.append(DiscoveredSource(frame, {"Referer": referer}, title, "page"))
        if not candidates and failures:
            raise failures[0]
        return candidates[:MAX_CANDIDATES]
