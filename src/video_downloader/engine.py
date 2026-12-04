"""yt-dlp execution and final-file checks; no application configuration parsing."""

from contextlib import contextmanager
from dataclasses import dataclass
import http.cookiejar
import json
import math
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

from .errors import DownloadFailure, engine_failure, redact
from .runtime import tool, command


# Second-level labels under a two-letter country domain (example.co.kr): the site is three labels.
_SECOND_LEVEL = {"ac", "co", "ed", "go", "ne", "or", "pe", "re", "com", "edu", "gov", "mil", "net", "org"}


def _site(host):
    """Approximate registrable domain, enough to tell a same-site CDN from a cross-site one."""
    labels = (host or "").lower().rstrip(".").split(".")
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


def player_headers(fmt, page):
    """Headers a browser's player sends when `page` loads this format.

    A <video> element fetches a file as no-cors "video"; script players (HLS/DASH) fetch
    manifests and segments as cors "empty" with the page's Origin. Sites that hide their
    media serve these requests and refuse direct downloads (navigate/"document")."""
    media, origin = urlsplit(fmt.get("url") or ""), urlsplit(page or "")
    if (media.scheme, media.netloc) == (origin.scheme, origin.netloc):
        site = "same-origin"
    else:
        site = "same-site" if _site(media.hostname) == _site(origin.hostname) else "cross-site"
    headers = {"Accept": "*/*", "Sec-Fetch-Site": site}
    if fmt.get("protocol") in {"http", "https"}:
        headers.update({"Accept-Encoding": "identity;q=1, *;q=0", "Sec-Fetch-Mode": "no-cors",
                        "Sec-Fetch-Dest": "audio" if fmt.get("vcodec") == "none" else "video"})
    else:
        headers.update({"Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"})
        if site != "same-origin" and origin.scheme in {"http", "https"}:
            headers["Origin"] = f"{origin.scheme}://{origin.netloc}"
    return headers


def media_request_headers(url, page):
    """Player headers for a media address requested directly, as yt-dlp does while inspecting it."""
    path = urlsplit(url).path.lower()
    protocol = "m3u8_native" if path.endswith((".m3u8", ".mpd")) else urlsplit(url).scheme
    return player_headers({"url": url, "protocol": protocol}, page)


def dress_as_player(info):
    """Give every format the player's request headers; a Referer or Origin already known is kept."""
    from yt_dlp.utils.networking import HTTPHeaderDict
    page = info.get("webpage_url") or info.get("original_url")
    for fmt in info.get("formats") or ():
        if not isinstance(fmt, dict):
            continue
        headers = HTTPHeaderDict(fmt.get("http_headers") or {})
        for name, value in player_headers(fmt, page).items():
            if name != "Origin" or not headers.get("Origin"):
                headers[name] = value
        if page and not headers.get("Referer"):
            headers["Referer"] = page
        fmt["http_headers"] = headers


@dataclass(frozen=True)
class Media:
    width: int
    height: int
    duration: float
    size: int
    container: str
    audio: bool = True


def verify_media(path, decode=False, require_audio=True):
    """Check the finished file. Audio is required when the source advertised it."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0 or path.suffix in {".part", ".ytdl"}:
        raise DownloadFailure("verification", "완료된 영상 파일이 없거나 비어 있습니다.")
    try:
        probe = command(
            [tool("ffprobe"), "-v", "error", "-show_entries", "format=duration,format_name:stream=codec_type,width,height", "-of", "json", str(path.resolve())], timeout=45,
        )
        if probe.returncode or probe.stderr.strip():
            raise DownloadFailure("verification", "미디어 검사 실패: " + probe.stderr)
        info = json.loads(probe.stdout)
        streams = info.get("streams", [])
        video = next((stream for stream in streams if stream.get("codec_type") == "video" and stream.get("width", 0) > 0 and stream.get("height", 0) > 0), None)
        audio = any(stream.get("codec_type") == "audio" for stream in streams)
        if not video:
            raise DownloadFailure("verification", "완료 파일에 영상 스트림이 없습니다.")
        if require_audio and not audio:
            raise DownloadFailure("verification", "원본은 음성을 제공했지만 완료 파일에 음성이 없습니다.")
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid duration")
        if decode:
            result = command(
                [tool("ffmpeg"), "-v", "error", "-i", str(path.resolve()), "-f", "null", "-"], timeout=max(60, min(1800, duration * 2 + 30)),
            )
            if result.returncode or result.stderr.strip():
                raise DownloadFailure("verification", "전체 영상·음성 검사 실패: " + result.stderr)
        return Media(video["width"], video["height"], duration, path.stat().st_size, info["format"]["format_name"], audio)
    except FileNotFoundError:
        raise DownloadFailure("runtime", "ffprobe 또는 FFmpeg 실행 파일을 찾지 못했습니다.") from None
    except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        raise DownloadFailure("verification", f"미디어 검사 결과를 확인할 수 없습니다: {error}") from None


MP3_BITRATE = "192k"


def _probe(path, entries):
    probe = command([tool("ffprobe"), "-v", "error", "-show_entries", entries, "-of", "json", str(Path(path).resolve())],
                    timeout=45)
    if probe.returncode or probe.stderr.strip():
        raise DownloadFailure("verification", "미디어 검사 실패: " + probe.stderr)
    return json.loads(probe.stdout)


def _seconds(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def convert_to_mp3(source, target, title="", strict=False):
    """Write the first audio stream of the downloaded `source` to `target` as MP3, then delete `source`.

    The MP3 appears under its final name only when complete and checked, so an existing `target` is
    always whole. `source` is this job's own download (never a user file); it is removed once converted,
    or when it can never become a whole MP3 (no audio at all, or damaged audio).
    """
    source, target = Path(source), Path(target)
    try:
        info = _probe(source, "format=duration:stream=codec_type,codec_name,duration")
        audio = [stream for stream in info.get("streams", []) if stream.get("codec_type") == "audio"]
        if not audio:
            source.unlink(missing_ok=True)
            raise DownloadFailure("no_audio", "이 영상에는 음성이 없어 MP3로 받을 수 없습니다.")
        expected = _seconds(audio[0].get("duration")) or _seconds(info.get("format", {}).get("duration"))
        temporary = target.with_name(target.name + ".part")
        # Already MP3: copy the stream instead of encoding it again.
        codec = ["-c:a", "copy"] if audio[0].get("codec_name") == "mp3" else ["-c:a", "libmp3lame", "-b:a", MP3_BITRATE]
        tags = ["-metadata", "title=" + title[:300]] if title else []
        result = command([tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-i", str(source.resolve()),
                          "-map", "0:a:0", "-vn", "-sn", "-dn", *codec, *tags, "-id3v2_version", "3",
                          "-f", "mp3", str(temporary.resolve())], timeout=max(300, min(7200, (expected or 3600) + 120)))
        if result.returncode:
            temporary.unlink(missing_ok=True)
            raise DownloadFailure("download", "MP3 변환 실패: " + redact(result.stderr))
        try:
            media = _check_mp3(temporary)
        except DownloadFailure:
            temporary.unlink(missing_ok=True)
            raise
        # FFmpeg skips audio it cannot read and still succeeds, which would silently cut it out of the MP3.
        missing = expected - media.duration if expected else 0
        if result.stderr.strip() and (strict or missing > max(1.0, expected * 0.02)):
            temporary.unlink(missing_ok=True)
            source.unlink(missing_ok=True)  # Damaged: a retry downloads it again instead of reusing it.
            raise DownloadFailure("verification", "받은 음성에 손상된 부분이 있어 MP3로 저장하지 않았습니다. "
                                  "다시 시도하면 처음부터 다시 받습니다.\n" + redact(result.stderr))
        os.replace(temporary, target)
        if source.resolve() != target.resolve():
            source.unlink(missing_ok=True)
        return target.resolve()
    except FileNotFoundError:
        raise DownloadFailure("runtime", "ffprobe 또는 FFmpeg 실행 파일을 찾지 못했습니다.") from None
    except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        raise DownloadFailure("verification", f"MP3 변환 결과를 확인할 수 없습니다: {error}") from None
    except OSError as error:
        raise DownloadFailure("filesystem", "MP3 파일 저장 실패: " + redact(error)) from None


def verify_mp3(path, decode=False):
    """Check a finished MP3: the MP3 format with one MP3 audio stream, no picture or video, a real duration."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0 or path.suffix != ".mp3":
        raise DownloadFailure("verification", "완료된 MP3 파일이 없거나 비어 있습니다.")
    return _check_mp3(path, decode)


def _check_mp3(path, decode=False):
    try:
        info = _probe(path, "format=duration,format_name:stream=codec_type,codec_name")
        if info.get("format", {}).get("format_name") != "mp3":
            raise DownloadFailure("verification", "MP3 형식의 파일이 아닙니다.")
        streams = info.get("streams", [])
        if [s.get("codec_name") for s in streams if s.get("codec_type") == "audio"] != ["mp3"]:
            raise DownloadFailure("verification", "완료 파일에 MP3 음성이 없습니다.")
        if any(s.get("codec_type") != "audio" for s in streams):
            raise DownloadFailure("verification", "MP3 파일에 음성 외의 스트림이 있습니다.")
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid duration")
        if decode:
            result = command([tool("ffmpeg"), "-v", "error", "-i", str(path.resolve()), "-f", "null", "-"],
                             timeout=max(60, min(1800, duration * 2 + 30)))
            if result.returncode or result.stderr.strip():
                raise DownloadFailure("verification", "전체 음성 검사 실패: " + result.stderr)
        return Media(0, 0, duration, path.stat().st_size, "mp3", True)
    except FileNotFoundError:
        raise DownloadFailure("runtime", "ffprobe 또는 FFmpeg 실행 파일을 찾지 못했습니다.") from None
    except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        raise DownloadFailure("verification", f"미디어 검사 결과를 확인할 수 없습니다: {error}") from None


class SafeLogger:
    def __init__(self, notify):
        self.notify = notify

    def debug(self, message):
        pass

    def warning(self, message):
        self.notify("안내: " + redact(message))

    def error(self, message):
        # yt-dlp raises a structured failure too; report it once at the boundary.
        pass


class EngineSession:
    def __init__(self, ydl, generic, output_dir, received=None, browser=False):
        self.ydl = ydl
        self.generic = generic
        self.output_dir = output_dir.resolve()
        self._received = received if received is not None else [0]
        # After a refusal the media is requested the way the page's player requests it.
        self.browser = browser

    @property
    def received(self):
        """Media bytes the engine reported for this session, including resumed ones."""
        return self._received[0]

    def extract(self, url):
        from yt_dlp.utils import DownloadError
        try:
            info = self.ydl.extract_info(url, download=False, ie_key="Generic" if self.generic else None)
        except DownloadError as error:
            raise engine_failure(error) from None
        if not isinstance(info, dict) or info.get("_type") in {"playlist", "multi_video"} or "entries" in info:
            raise DownloadFailure("unsupported", "이 명령은 영상 하나의 URL만 지원합니다.")
        if info.get("is_live") or info.get("live_status") == "is_upcoming":
            raise DownloadFailure("input", "첫 버전은 종료된 단일 영상만 지원합니다. 실시간 방송은 지원하지 않습니다.")
        return info

    def download(self, info):
        from yt_dlp.utils import DownloadError
        completed = []
        self.ydl.add_post_hook(completed.append)
        if self.browser:
            dress_as_player(info)
        try:
            result = self.ydl.process_ie_result(info, download=True)
        except DownloadError as error:
            raise engine_failure(error, "download") from None
        except ValueError as error:
            raise DownloadFailure("download", "엔진 처리 오류: " + str(error)) from None
        path = Path(completed[-1] if completed else result.get("filepath") or self.ydl.prepare_filename(result)).resolve()
        if not path.is_relative_to(self.output_dir):
            raise DownloadFailure("filesystem", "엔진의 완료 경로가 선택한 저장 폴더를 벗어났습니다.")
        return path


class YtDlpEngine:
    def __init__(self, settings, stem, notify, event=None, check_cancel=None):
        try:
            from yt_dlp import YoutubeDL
            from yt_dlp.globals import plugin_dirs
        except ImportError:
            raise DownloadFailure("runtime", "yt-dlp가 없습니다. README의 프로젝트 환경을 확인하세요.") from None
        for name in ("ffmpeg", "ffprobe", "node"):
            tool(name)
        plugin_dirs.value = []
        self.YoutubeDL = YoutubeDL
        self.settings, self.stem, self.notify = settings, stem, notify
        self.event = event or (lambda **data: None)
        self.check_cancel = check_cancel or (lambda: None)
        self._impersonation = None

    @property
    def can_impersonate(self):
        """Whether yt-dlp can present its requests as a browser (bundled curl_cffi)."""
        if self._impersonation is None:
            try:
                from yt_dlp.networking.impersonate import ImpersonateTarget
                with self.YoutubeDL({"quiet": True, "no_warnings": True, "cachedir": False}) as ydl:
                    self._impersonation = bool(ydl._impersonate_target_available(ImpersonateTarget()))
            except Exception:  # A missing optional backend must not break ordinary extraction.
                self._impersonation = False
        return self._impersonation

    @contextmanager
    def open(self, route, headers=None, cookies=(), impersonate=False):
        settings = self.settings
        # HTML5/direct MP4 sources may omit dimensions entirely. Keep unknown
        # heights eligible; run_download verifies the actual file against the cap.
        # Known over-cap formats are still excluded before any media transfer.
        cap = f"[height<=?{settings.max_height}]" if settings.max_height else ""
        audio = settings.audio_format == "mp3"
        last = [0.0]
        received = [0]

        def progress(data):
            self.check_cancel()
            if type(data.get("downloaded_bytes")) is int:
                received[0] = max(received[0], data["downloaded_bytes"])
            now = time.monotonic()
            if data.get("status") == "downloading" and now - last[0] < 0.2:
                return
            last[0] = now
            size = data.get("downloaded_bytes", 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            self.event(type="progress", phase=data.get("status"), downloaded=size, total=total,
                       speed=data.get("speed"), eta=data.get("eta"))

        def postprocess(data):
            self.check_cancel()
            self.event(type="phase", phase="processing",
                       detail="받은 파일을 정리하고 있습니다." if audio else "영상·음성을 병합하고 있습니다.")

        options = {
            "cachedir": False, "noplaylist": True, "ignoreerrors": False,
            "playlistend": 1, "lazy_playlist": True,
            "overwrites": False, "continuedl": True,
            # One fragment that runs out of retries fails the whole download, and
            # long HLS/DASH videos have thousands of them: retry fragments harder.
            "retries": settings.retries, "fragment_retries": settings.retries and max(settings.retries, 10),
            "extractor_retries": settings.retries, "socket_timeout": settings.timeout,
            # The pinned engine can close a shared output stream while parallel
            # fragments are still writing after a missing-fragment abort.
            "skip_unavailable_fragments": False, "concurrent_fragment_downloads": 1,
            "hls_prefer_native": True,
            "format": f"bv*{cap}+ba/b{cap}",
            "format_sort": ["res", f"ext:{settings.container}:m4a"],
            "merge_output_format": settings.container,
            "outtmpl": str(settings.output_dir / (self.stem + ".%(ext)s")),
            "windowsfilenames": True, "quiet": True, "noprogress": True,
            "logger": SafeLogger(self.notify), "progress_hooks": [progress],
            "postprocessor_hooks": [postprocess],
            "ffmpeg_location": str(Path(tool("ffmpeg")).parent),
            "js_runtimes": {"node": {"path": tool("node")}},
            "remote_components": set(),
        }
        if audio:
            # Best audio alone, else the best file with audio in it. The download keeps a
            # ".source" name until run_download converts it, so only a finished MP3 is final.
            options.update({"format": "ba/b", "format_sort": [],
                            "outtmpl": str(settings.output_dir / (self.stem + ".source.%(ext)s"))})
            del options["merge_output_format"]
        if headers:
            options["http_headers"] = headers
        if impersonate and self.can_impersonate:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            # Any available browser target, for the page, its API calls and the media alike.
            options["impersonate"] = ImpersonateTarget()
        with self.YoutubeDL(options) as ydl:
            # Host-only cookies from the rendered page's private session; never a
            # Cookie header, which yt-dlp would apply to every host it visits.
            for host, name, value in cookies:
                ydl.cookiejar.set_cookie(http.cookiejar.Cookie(
                    0, name, value, None, False, host, False, False, "/", True, False,
                    None, True, None, None, {}))
            # "discovered" lets yt-dlp choose: an embedded player page may have a
            # native extractor, and a bare manifest or file falls through to generic.
            yield EngineSession(ydl, route == "generic", settings.output_dir, received, browser=impersonate)
