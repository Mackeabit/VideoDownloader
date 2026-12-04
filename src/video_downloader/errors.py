"""Failure categories and diagnostics that do not expose request secrets."""

from pathlib import Path
import re
import time
from urllib.parse import urlsplit

_URL = re.compile(r"https?://[^\s\"'<>]+", re.I)


def redact(message):
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(message))

    def url(match):
        try:
            parsed = urlsplit(match.group())
            return f"{parsed.scheme}://{parsed.hostname or 'host'}/[redacted]"
        except ValueError:
            return "[redacted-url]"

    text = re.sub(r"https?://[^\s\"'<>]+", url, text, flags=re.I)
    text = re.sub(
        r"\b(authorization|cookie|set-cookie|x-api-key)[\"']?\s*[:=][^\r\n]+",
        r"\1: [redacted]", text, flags=re.I,
    )
    text = re.sub(
        r"\b(token|acctoken|signature|sig|password|api_key)[\"']?\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        r"\1=[redacted]", text, flags=re.I,
    )
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)[:2000]


class DownloadFailure(Exception):
    def __init__(self, category, message, http_status=None):
        self.category = category
        self.detail = redact(message)
        self.http_status = http_status
        super().__init__(self.detail)

    @property
    def can_fallback(self):
        return self.category in {"extraction", "unsupported"}


class CorruptState(DownloadFailure):
    """A saved state file could not be read. It is preserved, never overwritten."""

    def __init__(self, path, message):
        super().__init__("config", message)
        self.path = Path(path)


def quarantine(path):
    """Move an unreadable state file aside (same folder) so the app can start empty."""
    path = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for number in range(100):
        suffix = f"-{number}" if number else ""
        target = path.with_name(f"{path.stem}.unreadable-{stamp}{suffix}{path.suffix}")
        try:
            path.rename(target)  # Never replaces an existing file on Windows.
            return target
        except FileExistsError:
            continue
    raise OSError("백업 파일 이름을 정하지 못했습니다.")


def engine_failure(error, phase="extract"):
    text = str(error)
    # Classify the message, not the addresses inside it: a URL path such as
    # /login/ or a host such as ssl.example must not decide the category.
    lower = _URL.sub(" ", text).lower()
    status, seen, pending = None, set(), [error]
    while pending and len(seen) < 12:
        cause = pending.pop()
        if cause is None or id(cause) in seen:
            continue
        seen.add(id(cause))
        for attribute in ("status", "code"):
            value = getattr(cause, attribute, None)
            if type(value) is int and 100 <= value <= 599:
                status = value
        pending += [getattr(cause, "cause", None), getattr(cause, "__cause__", None)]
        info = getattr(cause, "exc_info", None)
        if isinstance(info, tuple) and len(info) == 3:
            pending.append(info[1])
    if status is None:
        match = re.search(r"http (?:error )?([1-5]\d\d)\b", lower)
        status = int(match.group(1)) if match else None
    if any(x in lower for x in ("drm", "protected content", "encrypted content")):
        category = "protected"
    elif status == 401 or any(x in lower for x in ("sign in", "log in", "login", "cookies", "authentication", "age verification", "http error 401")):
        category = "authentication"
    elif status in {403, 404, 429} or any(x in lower for x in ("http error 403", "http error 404", "http error 429", "rate limit", "geo-restrict")):
        category = "access"
    elif status == 408 or (status is not None and status >= 500) or any(x in lower for x in ("timed out", "timeout", "connection", "network", "name resolution", "ssl", "certificate")):
        category = "network"
    elif any(x in lower for x in ("ffmpeg is not installed", "ffprobe not found", "no supported javascript runtime")):
        category = "runtime"
    elif any(x in lower for x in ("permission denied", "no space left", "disk full", "cannot write", "unable to open for writing")):
        category = "filesystem"
    elif phase == "download":
        category = "download"
    elif "unsupported url" in lower or "not supported" in lower:
        category = "unsupported"
    else:
        category = "extraction"
    return DownloadFailure(category, text, status)
