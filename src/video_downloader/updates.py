"""Explicit, anonymous release checks. No executable download or code loading."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from . import __version__

REPOSITORY = "Mackeabit/VideoDownloader"
RELEASES_URL = "https://github.com/" + REPOSITORY + "/releases"
ISSUES_URL = "https://github.com/" + REPOSITORY + "/issues/new/choose"
API_URL = "https://api.github.com/repos/" + REPOSITORY + "/releases/latest"


def version_tuple(value):
    if not isinstance(value, str) or len(value) > 40 or not re.fullmatch(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", value):
        raise ValueError("Invalid stable release version")
    return tuple(int(part) for part in value.removeprefix("v").split("."))


def parse_release(data, current=__version__):
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Stable release metadata required")
    tag = data.get("tag_name")
    latest = version_tuple(tag)
    expected = RELEASES_URL + "/tag/" + tag
    if data.get("html_url") != expected:
        raise ValueError("Release link is outside the configured repository")
    return {"status": "available" if latest > version_tuple(current) else "current",
            "version": tag.removeprefix("v"), "url": expected}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected update API redirect")


def check_update():
    request = Request(API_URL, headers={"Accept": "application/vnd.github+json",
                                      "User-Agent": "VideoDownloader/" + __version__})
    try:
        with build_opener(NoRedirect).open(request, timeout=12) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("Release response too large")
        return parse_release(json.loads(raw))
    except HTTPError as error:
        return {"status": "unavailable", "reason": "rate_limit" if error.code in {403, 429} else "not_published" if error.code == 404 else "network"}
    except (OSError, URLError, ValueError):
        return {"status": "unavailable", "reason": "network"}
