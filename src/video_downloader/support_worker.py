"""Bounded support operations in a separate process, never in the Qt thread."""
import json
from pathlib import Path
import time

from .app import (CANDIDATE_ROUTES, MAX_TRIED_CANDIDATES, advertises_audio, can_impersonate, height_cap_failure,
                  lacks_audio, over_height_cap, refused)
from .config import load_settings, validate_url
from .diagnostics import safe_settings
from .engine import YtDlpEngine, media_request_headers
from .errors import DownloadFailure
from .discovery import PageDiscovery
from .rendered import RenderUnavailable, RenderedDiscovery
from .updates import check_update

# The UI waits PROBE_TIMEOUT_MS for the whole analysis; browser analysis only uses what is left.
PROBE_BUDGET_SECONDS = 70
MIN_RENDER_SECONDS = 8


def probe_url(url, options, directory, *, discovery=None, rendered=None, clock=time.monotonic):
    validate_url(url)
    deadline = clock() + PROBE_BUDGET_SECONDS
    settings = load_settings(url, overrides={**safe_settings(options), "output_dir": str(directory), "retries": 0, "timeout": 12})
    engine = YtDlpEngine(settings, "probe", lambda message: None)
    failures = []
    capped = False

    def found(info, route, title=None):
        formats = [item for item in (info.get("formats") or [info])
                   if isinstance(item, dict) and item.get("vcodec") != "none"]
        if not formats:
            return {"status": "failed", "category": "unsupported", "route": route}
        heights = sorted({item["height"] for item in formats if isinstance(item, dict)
                          and type(item.get("height")) is int and 0 < item["height"] <= 16384})
        # True/False when the formats say so; None when unknown (plain files often do not say).
        audio = True if advertises_audio(info) else False if lacks_audio(info) else None
        if audio is False and route in CANDIDATE_ROUTES:
            # A guessed address (maybe a silent preview): the download tries the page's other candidates.
            audio = None
        return {"status": "found", "route": route, "title": str(title or info.get("title") or "영상")[:160],
                "heights": heights[-100:], "formats": min(len(formats), 10000), "audio": audio,
                "unknown_height": any(type(item.get("height")) is not int or item["height"] <= 0 for item in formats)}

    def failed(error, route):
        return {"status": "failed", "category": error.category, "http_status": error.http_status, "route": route}

    blocks = []
    # Addresses refused with 403: the hidden browser's own request for them is still worth one try.
    rejected = set()
    # Once the site refuses a plain client (403 before any transfer), present as a browser.
    disguise = [False]

    def extract(route, source, headers=None, cookies=(), media=False):
        """Extract once, or twice when a 403 makes a browser-like retry worthwhile."""
        while True:
            request = headers
            if disguise[0] and media:
                # A media address is inspected the way the page's player requests it (see run_download).
                request = {**media_request_headers(source, (headers or {}).get("Referer")), **(headers or {})}
            try:
                with engine.open(route, headers=request, cookies=cookies, impersonate=disguise[0]) as session:
                    return session.extract(source)
            except DownloadFailure as error:
                if refused(error):
                    blocks.append(failed(error, route))
                    rejected.add(source)
                    if not disguise[0] and (media or can_impersonate(engine)):
                        disguise[0] = True
                        continue
                raise

    for route in ("native", "generic"):
        try:
            info = extract(route, url)
            return found(info, route)
        except DownloadFailure as error:
            failure = failed(error, route)
            failures.append(failure)
            if refused(error):
                continue  # Nothing was transferred: later routes may still reach the media.
            if not error.can_fallback:
                return failure
            capped = capped or over_height_cap(error, settings)
    if capped:
        return failed(height_cap_failure(), failures[-1]["route"])
    def try_candidates(route, candidates):
        for candidate in candidates[:MAX_TRIED_CANDIDATES]:
            try:
                info = extract(route, candidate.url, candidate.headers, candidate.cookies, candidate.kind == "media")
                return found(info, route, candidate.title)
            except DownloadFailure as error:
                failures.append(failed(error, route))
                if error.category in {"runtime", "config"}:
                    return failures[-1]
        return None

    tried = set()
    try:
        candidates = (discovery or PageDiscovery()).discover(url, settings)
    except DownloadFailure as error:
        if error.category in {"runtime", "config"}:
            return failed(error, "discovered")
        failures.append(failed(error, "discovered"))
        candidates = []
    tried.update(candidate.url for candidate in candidates[:MAX_TRIED_CANDIDATES])
    result = try_candidates("discovered", candidates)
    if result is not None:
        return result
    remaining = deadline - clock()
    if remaining >= MIN_RENDER_SECONDS:
        try:
            # Leave time for browser start-up and for yt-dlp to read what was found.
            candidates = (rendered or RenderedDiscovery()).discover(url, settings, timeout=max(5, min(25, remaining - 20)))
        except RenderUnavailable:
            candidates = []
        except DownloadFailure as error:
            failures.append(failed(error, "rendered"))
            candidates = []
        result = try_candidates("rendered", [item for item in candidates if item.url not in tried - rejected])
        if result is not None:
            return result
    if blocks and failures[-1]["category"] not in {"protected", "authentication"}:
        # The refusal explains the outcome better than a later route that found nothing.
        return blocks[0]
    return failures[-1] if failures else {"status": "failed", "category": "unknown"}


def main(directory):
    directory = Path(directory).resolve()
    result = {"status": "error", "reason": "internal"}
    try:
        deadline = time.monotonic() + 15
        while not (directory / "go").exists():
            if time.monotonic() > deadline:
                raise ValueError("Supervisor handshake timeout")
            time.sleep(0.03)
        with (directory / "request.json").open("rb") as stream:
            raw = stream.read(32769)
        if len(raw) > 32768:
            raise ValueError("Support request too large")
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("Support request must be an object")
        if request.get("mode") == "update":
            result = check_update()
        elif request.get("mode") in {"probe", "analyze"}:
            options = {"max_height": None} if request["mode"] == "analyze" else request.get("settings", {})
            result = probe_url(request["url"], options, directory)
    except (ValueError, OSError, DownloadFailure, KeyError, TypeError):
        pass
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0
