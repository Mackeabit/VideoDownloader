"""Single-URL CLI and the native -> generic -> page -> browser extraction order."""

import argparse
from dataclasses import dataclass
import glob
import hashlib
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs

from .config import hostname, load_settings, validate_url
from .discovery import PageDiscovery
from .engine import YtDlpEngine, convert_to_mp3, media_request_headers, verify_media, verify_mp3
from .errors import DownloadFailure, redact
from .rendered import RenderUnavailable, RenderedDiscovery


ROUTES = {"native": "기본 추출", "generic": "일반 추출", "discovered": "페이지 분석 추출",
          "rendered": "브라우저 분석 추출"}
# Discovered addresses are guesses; at most this many are tried per page and route.
MAX_TRIED_CANDIDATES = 4
CANDIDATE_ROUTES = {"discovered", "rendered"}


def output_stem(url, settings, *, preserve_existing=False):
    parsed = validate_url(url)
    host = hostname(parsed.hostname)
    hashed = host[:70].replace(":", "-") + "-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    suffix = f"-h{settings.max_height}" if settings.max_height else ""
    # Keep generic names already used by complete, partial or format files.
    if preserve_existing and any(settings.output_dir.glob(hashed + suffix + ".*")):
        return hashed + suffix
    # Recognize existing legacy files without applying their ambiguous naming
    # convention to new URLs. New pages keep distinct full-URL hashes.
    match = re.fullmatch(r"/(?:videos?|movie)/(\d+)(?:/.*)?", parsed.path)
    if match:
        legacy = host.removeprefix("www.").removesuffix(".com")[:70].replace(":", "-") + "-" + match.group(1)
        stem = legacy if preserve_existing and any(settings.output_dir.glob(legacy + suffix + ".*")) else hashed
    else:
        youtube_id = None
        if host == "youtube.com" or host.endswith(".youtube.com"):
            youtube_id = parsed.path.split("/")[2] if re.fullmatch(r"/(?:shorts|embed)/[\w-]{11}/?", parsed.path) else parse_qs(parsed.query).get("v", [None])[0]
        elif host == "youtu.be":
            youtube_id = parsed.path.strip("/")
        if youtube_id and re.fullmatch(r"[a-zA-Z0-9_-]{11}", youtube_id):
            stem = "youtube-" + youtube_id
        else:
            stem = hashed
    return stem + suffix


@dataclass(frozen=True)
class Result:
    path: Path
    route: str
    media: object
    existing: bool


def advertises_audio(info):
    """True when the extractor reported at least one format with a known audio codec."""
    formats = [item for item in (info.get("formats") or [info]) if isinstance(item, dict)]
    return any(item.get("acodec") not in (None, "none") for item in formats)


def lacks_audio(info):
    """True when every format explicitly has no audio. Unknown codecs (common for plain files) are not proof."""
    formats = [item for item in (info.get("formats") or [info]) if isinstance(item, dict)]
    return bool(formats) and all(item.get("acodec") == "none" for item in formats)


def no_audio_failure():
    return DownloadFailure("no_audio", "이 영상에는 음성이 없어 MP3로 받을 수 없습니다.")


def over_height_cap(error, settings):
    """yt-dlp found formats, but every known height is above max_height."""
    return settings.max_height is not None and "requested format is not available" in error.detail.lower()


def refused(error):
    """The site answered 403 before anything was transferred: to the page lookup, or to the first media request.

    Bot protection and hotlink-protected CDNs often refuse a non-browser client this way,
    so the request may be repeated as a browser instead of stopping."""
    return error.category == "access" and error.http_status == 403


def can_impersonate(engine):
    return getattr(engine, "can_impersonate", False) is True


BLOCKED_NOTE = "사이트가 요청을 거절했습니다(HTTP 403). 브라우저처럼 다시 요청합니다."
MEDIA_BLOCKED_NOTE = "브라우저처럼 요청해도 영상 파일 요청이 거절되었습니다. 받은 데이터가 없어 다른 방법으로 찾습니다."


class MediaRefused(Exception):
    """The first media request was refused (HTTP 403) before any byte arrived."""

    def __init__(self, failure):
        super().__init__(failure.detail)
        self.failure = failure


def height_cap_failure():
    return DownloadFailure("config", "설정한 최대 세로 해상도 이하의 영상 형식이 없습니다. 화질 상한을 높이거나 해제하세요.")


# A discovered candidate is only a guess; these failures move on to the next one.
CANDIDATE_TOLERATED = {"extraction", "unsupported", "access", "network", "authentication", "protected", "input"}
FAILURE_PRIORITY = ("protected", "authentication", "access", "network", "no_audio")


def run_download(url, settings, *, engine=None, discovery=None, rendered=None, verify=verify_media, notify=print,
                 event=None, check_cancel=None, convert=convert_to_mp3, verify_audio=verify_mp3):
    event = event or (lambda **data: None)
    check_cancel = check_cancel or (lambda: None)
    check_cancel()
    validate_url(url)
    # File discovery belongs only to the supervised worker, never queue/UI keys.
    stem = output_stem(url, settings, preserve_existing=True)
    engine = engine if engine is not None else YtDlpEngine(settings, stem, notify, event, check_cancel)
    discovery = discovery if discovery is not None else PageDiscovery()
    rendered = rendered if rendered is not None else RenderedDiscovery()
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    failures = []
    candidate_errors = []
    capped = []
    blocks = []
    # Addresses refused with 403: the hidden browser's own request for them (its cookies
    # and headers) is still worth one try.
    rejected = set()
    # Once the site refuses a plain client, every later request presents as a browser.
    disguise = [False]
    audio = settings.audio_format == "mp3"

    def browse():
        disguise[0] = True
        notify(BLOCKED_NOTE)
        event(type="mode", browser=True)

    def partial():
        """A resumable piece of an earlier transfer, which another route must not continue."""
        return any(path.name.endswith((".part", ".ytdl")) or ".part-Frag" in path.name
                   for path in settings.output_dir.glob(glob.escape(stem) + ".*"))

    def attempt(route, source, headers=None, title=None, cookies=(), media=False):
        check_cancel()
        event(type="phase", phase="extracting", route=route, detail=ROUTES[route] + " 시도 중...")
        notify(ROUTES[route] + " 시도 중...")
        # Browser mode: impersonation where available, and media requested as the page's player
        # would. yt-dlp requests a candidate media address itself while inspecting it, so that
        # request gets the player's headers too; the candidate's own Referer/Origin/UA are kept.
        if disguise[0] and media:
            headers = {**media_request_headers(source, (headers or {}).get("Referer")), **(headers or {})}
        with engine.open(route, headers=headers, cookies=cookies, impersonate=disguise[0]) as session:
            try:
                info = session.extract(source)
            except DownloadFailure as error:
                if refused(error):
                    # Nothing was transferred yet, so another request or route is still safe.
                    blocks.append(error)
                    rejected.add(source)
                    failures.append(f"{ROUTES[route]}: {error.detail}")
                    notify(f"{ROUTES[route]} 실패: {error.detail}")
                    return None
                tolerated = CANDIDATE_TOLERATED if route in CANDIDATE_ROUTES else {"extraction", "unsupported"}
                if error.category not in tolerated:
                    raise
                if route not in CANDIDATE_ROUTES and over_height_cap(error, settings):
                    capped.append(route)
                if route in CANDIDATE_ROUTES:
                    candidate_errors.append(error)
                failures.append(f"{ROUTES[route]}: {error.detail}")
                notify(f"{ROUTES[route]} 실패: {error.detail}")
                return None
            if title:
                info["title"] = title
            if audio and lacks_audio(info):
                if route not in CANDIDATE_ROUTES:
                    raise no_audio_failure()
                # A discovered address is a guess; another candidate may carry the audio.
                candidate_errors.append(no_audio_failure())
                failures.append(f"{ROUTES[route]}: 음성이 없는 주소입니다.")
                return None
            require_audio = advertises_audio(info)
            # Reuse only final media names, never format intermediates or .part files.
            check_cancel()
            event(type="metadata", title=redact(info.get("title", stem)), extractor=info.get("extractor", route))
            finals = ("mp3",) if audio else (settings.container, "mp4", "mkv", "webm", "mov", "m4v")
            existing = next((settings.output_dir / f"{stem}.{ext}" for ext in finals if (settings.output_dir / f"{stem}.{ext}").is_file()), None)
            if existing:
                path = existing.resolve()
            else:
                check_cancel()
                requesting = "음성 파일을 요청합니다." if audio else "영상 파일을 요청합니다."
                event(type="phase", phase="downloading", route=route, detail=requesting)
                try:
                    path = session.download(info)
                except DownloadFailure as error:
                    if not refused(error) or getattr(session, "received", 0):
                        raise
                    failures.append(f"{ROUTES[route]}: {error.detail}")
                    notify(f"{ROUTES[route]} 실패: {error.detail}")
                    raise MediaRefused(error) from None
            if not path.is_relative_to(settings.output_dir.resolve()):
                raise DownloadFailure("filesystem", "완료 경로가 선택한 저장 폴더를 벗어났습니다.")
            if audio and not existing:
                check_cancel()
                notify("MP3로 변환합니다.")
                event(type="phase", phase="processing", detail="MP3로 변환하고 있습니다.")
                try:
                    path = convert(path, settings.output_dir / f"{stem}.mp3", redact(info.get("title") or ""),
                                   strict=settings.verify_decode)
                except DownloadFailure as error:
                    if error.category != "no_audio" or route not in CANDIDATE_ROUTES:
                        raise
                    # A guessed address whose formats did not say: the file itself had no audio.
                    candidate_errors.append(error)
                    failures.append(f"{ROUTES[route]}: 음성이 없는 주소입니다.")
                    return None
            checking = "완료 파일의 음성을 검사합니다." if audio else "완료 파일의 영상·음성을 검사합니다."
            notify(checking)
            check_cancel()
            event(type="phase", phase="verifying", detail=checking)
            if audio:
                media = verify_audio(path, decode=settings.verify_decode)
            else:
                media = verify(path, decode=settings.verify_decode, require_audio=require_audio)
            check_cancel()
            if settings.max_height is not None and media.height > settings.max_height:
                raise DownloadFailure("verification", "완료 파일이 지정한 max_height 상한을 초과합니다. 파일은 보존합니다.")
            return Result(path, route, media, existing is not None)

    def try_route(route, source, headers=None, title=None, cookies=(), media=False):
        seen = len(blocks)
        refusal = None
        for _ in range(2):
            try:
                result = attempt(route, source, headers, title, cookies, media)
            except MediaRefused as error:
                refusal, result = error.failure, None
                if not disguise[0]:
                    # The player's request headers alone can satisfy the site, so retry even without impersonation.
                    browse()
                    continue
            else:
                # A refused media address is worth repeating as the player even without impersonation.
                if result is None and len(blocks) > seen and not disguise[0] and (media or can_impersonate(engine)):
                    browse()
                    continue
            break
        if result is None and refusal is not None:
            # Even as a browser the media was refused. No byte arrived and no partial file
            # exists, so the download never began and a later route (page analysis, the
            # hidden browser's own request) may still be accepted. Otherwise stop here.
            if partial():
                raise refusal
            blocks.append(refusal)
            rejected.add(source)
            notify(MEDIA_BLOCKED_NOTE)
        return result

    for route in ("native", "generic"):
        result = try_route(route, url)
        if result is not None:
            return result
    if capped:
        # The page was understood; its formats only exceed the cap. Page discovery
        # would find the same media without height information and bypass the cap.
        raise height_cap_failure()
    check_cancel()
    detail = "페이지와 내장 플레이어에서 영상 주소를 찾습니다."
    event(type="phase", phase="extracting", route="discovered", detail=detail)
    notify(detail)
    try:
        candidates = discovery.discover(url, settings)
    except DownloadFailure as error:
        if error.category in {"runtime", "config"}:
            raise
        candidate_errors.append(error)
        failures.append("페이지 분석: " + error.detail)
        candidates = []
    if not candidates and not candidate_errors:
        failures.append("페이지 분석: 페이지와 내장 플레이어에서 영상 주소를 찾지 못했습니다.")
    tried = set()
    for candidate in candidates[:MAX_TRIED_CANDIDATES]:
        tried.add(candidate.url)
        result = try_route("discovered", candidate.url, candidate.headers, candidate.title, candidate.cookies,
                           candidate.kind == "media")
        if result is not None:
            return result
    # Players that build their address in JavaScript: let a hidden browser run the page.
    check_cancel()
    detail = "브라우저로 페이지를 열어 플레이어의 영상 요청을 찾습니다."
    event(type="phase", phase="extracting", route="rendered", detail=detail)
    notify(detail)
    try:
        found = [item for item in rendered.discover(url, settings, check_cancel) if item.url not in tried - rejected]
    except RenderUnavailable as error:
        failures.append(f"브라우저 분석: {error}")
        found = []
    except DownloadFailure as error:
        if error.category in {"runtime", "config"}:
            raise
        candidate_errors.append(error)
        failures.append("브라우저 분석: " + error.detail)
        found = []
    else:
        if not found:
            failures.append("브라우저 분석: 플레이어가 영상 주소를 요청하지 않았습니다.")
    for candidate in found[:MAX_TRIED_CANDIDATES]:
        result = try_route("rendered", candidate.url, candidate.headers, candidate.title, candidate.cookies,
                           candidate.kind == "media")
        if result is not None:
            return result
    errors = candidate_errors + blocks
    category = next((name for name in FAILURE_PRIORITY if any(error.category == name for error in errors)), "unsupported")
    status = next((error.http_status for error in errors if error.category == category and error.http_status), None)
    raise DownloadFailure(category, "사용 가능한 추출 경로가 없습니다.\n" + "\n".join(failures), status)


def parser():
    result = argparse.ArgumentParser(description="URL 하나를 기본 → 일반 → 페이지 분석 → 브라우저 분석 추출 순서로 다운로드합니다.")
    result.add_argument("url", help="HTTP(S) 영상 URL")
    result.add_argument("-o", "--output", dest="output_dir", help="저장 폴더 (기본: 다운로드 폴더\\VideoDownloader)")
    result.add_argument("--config", type=Path, help="global 및 profiles 설정 JSON")
    result.add_argument("--max-height", type=int, help="세로 해상도 상한 (예: 1080)")
    result.add_argument("--container", choices=("mp4", "mkv", "webm"), help="병합 컨테이너 선호")
    result.add_argument("--retries", type=int, help="각 엔진 요청 재시도 횟수 (0~10)")
    result.add_argument("--timeout", type=float, help="요청 제한 시간 (1~120초)")
    result.add_argument("--verify-decode", action=argparse.BooleanOptionalAction, default=None, help="FFmpeg 전체 영상·음성 검사")
    result.add_argument("--audio-format", choices=("mp3",), help="음성만 MP3로 저장 (새로 변환하면 192kbps, 원본이 MP3면 그대로)")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        settings = load_settings(args.url, args.config, {k: getattr(args, k) for k in ("output_dir", "max_height", "container", "retries", "timeout", "verify_decode", "audio_format")})
        print("기존 완료 파일을 유지하며, 중단된 부분 파일은 이어받습니다.")
        result = run_download(args.url, settings)
        media = result.media
        state = "기존 파일 확인 완료" if result.existing else "다운로드 완료"
        print(f"{state} ({ROUTES[result.route]}): {result.path}")
        if media.container == "mp3":
            print(f"MP3 · {media.duration:.1f}초 · {media.size / 1_000_000:.1f} MB")
        else:
            print(f"{media.width}×{media.height} · {media.duration:.1f}초 · {media.size / 1_000_000:.1f} MB · " + ("음성 포함" if media.audio else "음성 없는 영상"))
        return 0
    except DownloadFailure as error:
        print(f"실패 [{error.category}]: {error.detail}", file=sys.stderr)
        return 2 if error.category in {"input", "config"} else 3 if error.category == "runtime" else 1
    except OSError as error:
        print("실패 [filesystem]: " + redact(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("중단했습니다. 기존 영상과 이어받기용 부분 파일을 유지합니다.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
