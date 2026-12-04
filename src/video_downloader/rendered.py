"""Rendered discovery: open the page in a hidden, private WebView2 and collect the
video requests its player makes.

Used only after yt-dlp and the static page scan found nothing usable: pages whose
player builds the media address in JavaScript or fetches it from an API. Nothing
here names a site. The helper (render_probe.exe) runs InPrivate with an empty,
temporary profile, refuses popups, downloads and permission prompts, and never
uses the Windows account or the user's browser data. Each media address is handed
to yt-dlp with the Referer, Origin, User-Agent and cookies of that private session.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from . import runtime
from .config import validate_url
from .discovery import DiscoveredSource, _host_is_public
from .errors import DownloadFailure

RENDER_SECONDS = 25        # Page time inside the helper.
STARTUP_GRACE_SECONDS = 20  # Browser start-up and shutdown on top of the page time.
MAX_RENDERED_CANDIDATES = 6
STALE_SECONDS = 3600


class RenderUnavailable(Exception):
    """The helper or the WebView2 Runtime cannot run here; the route is skipped."""


@dataclass(frozen=True)
class RenderReport:
    status: str
    title: str | None
    final_url: str
    user_agent: str
    frames: list
    media: list


def _remove(path, attempts=12):
    # Browser processes release the profile folder a moment after they exit.
    for _ in range(attempts):
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.25)
    return False


def _remove_stale(root):
    now = time.time()
    for path in root.glob("probe-*"):
        try:
            if now - path.stat().st_mtime > STALE_SECONDS:
                _remove(path, attempts=1)
        except OSError:
            continue


def _stop(process):
    try:
        process.kill()  # The helper's own job object closes its browser processes with it.
        process.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_probe(url, *, timeout=RENDER_SECONDS, check_cancel=None, executable=None, work_root=None):
    check_cancel = check_cancel or (lambda: None)
    try:
        executable = executable or runtime.tool("render_probe")
    except DownloadFailure:
        raise RenderUnavailable("브라우저 분석 도우미(render_probe.exe)가 없습니다.") from None
    work_root = Path(work_root or runtime.data_root() / "render")
    work_root.mkdir(parents=True, exist_ok=True)
    _remove_stale(work_root)
    work = Path(tempfile.mkdtemp(prefix="probe-", dir=work_root))
    output = work / "result.json"
    prefix = [str(part) for part in executable] if isinstance(executable, (list, tuple)) else [str(executable)]
    try:
        process = subprocess.Popen(
            [*prefix, "--url", url, "--out", str(output), "--user-data", str(work / "profile"),
             "--timeout", str(int(timeout))],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + timeout + STARTUP_GRACE_SECONDS
        while True:
            try:
                code = process.wait(0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            try:
                check_cancel()
            except BaseException:
                _stop(process)
                raise
            if time.monotonic() > deadline:
                _stop(process)
                raise DownloadFailure("network", "브라우저 분석이 제한 시간 안에 끝나지 않았습니다.")
        try:
            data = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RenderUnavailable(f"브라우저 분석 도우미가 결과 없이 종료했습니다 (코드 {code}).") from None
    finally:
        _remove(work)
    return parse_report(data)


def parse_report(data):
    if not isinstance(data, dict) or data.get("v") != 1:
        raise RenderUnavailable("브라우저 분석 결과 형식이 올바르지 않습니다.")
    status, error = data.get("status"), str(data.get("error") or "")
    if status == "error":
        if error == "runtime_missing":
            raise RenderUnavailable("Microsoft Edge WebView2 Runtime이 없어 브라우저 분석을 건너뜁니다.")
        if error == "http_error":
            code = int(data.get("http_status") or 0)
            if code == 401:
                raise DownloadFailure("authentication", "로그인이 필요한 페이지입니다.", code)
            category = "access" if code in (403, 404, 410, 429) else "network"
            raise DownloadFailure(category, f"페이지 HTTP 오류: {code}", code)
        if error.startswith("navigation_failed"):
            raise DownloadFailure("network", "브라우저가 페이지를 열지 못했습니다.")
        raise RenderUnavailable(f"브라우저 분석을 시작하지 못했습니다 ({error[:80]}).")
    if status == "cancelled":
        raise RenderUnavailable("브라우저 분석이 중단되었습니다.")
    media = [item for item in data.get("media") or [] if isinstance(item, dict) and isinstance(item.get("url"), str)]
    frames = [item for item in data.get("frames") or [] if isinstance(item, str)]
    title = " ".join(str(data.get("title") or "").split())[:300] or None
    return RenderReport(str(status), title, str(data.get("final_url") or ""), str(data.get("user_agent") or ""),
                        frames, media)


def _cookie_pairs(header):
    pairs = []
    for part in str(header or "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name and len(pairs) < 50:
            pairs.append((name, value))
    return tuple(pairs)


def candidates_from_report(report, page_url):
    """Manifests first, then direct files; the page URL itself is never a candidate."""
    allow_private = not _host_is_public(urlsplit(page_url).hostname)

    def usable(url):
        try:
            parsed = validate_url(url)
        except DownloadFailure:
            return False
        return allow_private or _host_is_public(parsed.hostname)

    ranked = sorted(enumerate(report.media), key=lambda item: (item[1].get("kind") != "manifest", item[0]))
    candidates, seen = [], {page_url}
    for _, item in ranked:
        url = item["url"]
        if url in seen or not usable(url):
            continue
        seen.add(url)
        headers = {"Referer": item.get("referer") or report.final_url or page_url}
        if item.get("origin"):
            headers["Origin"] = item["origin"]
        if report.user_agent:
            # Signed media addresses are sometimes bound to the browser that asked.
            headers["User-Agent"] = report.user_agent
        cookies = tuple((urlsplit(url).hostname, name, value) for name, value in _cookie_pairs(item.get("cookies")))
        candidates.append(DiscoveredSource(url, headers, report.title, "media", cookies))
    return candidates[:MAX_RENDERED_CANDIDATES]


class RenderedDiscovery:
    def __init__(self, probe=None, timeout=RENDER_SECONDS):
        self.probe = probe or run_probe
        self.timeout = timeout

    def discover(self, url, settings, check_cancel=None, timeout=None):
        validate_url(url)
        report = self.probe(url, timeout=timeout or self.timeout, check_cancel=check_cancel)
        return candidates_from_report(report, url)
