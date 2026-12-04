"""Validated JSON settings, separate from engine options and execution."""

from dataclasses import dataclass, field, replace
import ipaddress
import os
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .errors import DownloadFailure


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def downloads_folder():
    """The user's Downloads known folder, which may have been moved off the profile."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import uuid
        folder_id = uuid.UUID("374DE290-123F-4565-9164-39C4925E467B")  # FOLDERID_Downloads
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(folder_id.bytes_le)
        result = ctypes.c_wchar_p()
        shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        try:
            if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(result)) == 0 and result.value:
                return Path(result.value)
        finally:
            ole32.CoTaskMemFree(result)
    return Path.home() / "Downloads"


@dataclass(frozen=True)
class Settings:
    output_dir: Path = field(default_factory=lambda: downloads_folder() / "VideoDownloader")
    max_height: int | None = None
    container: str = "mp4"
    retries: int = 3
    timeout: float = 20
    verify_decode: bool = False
    # "mp3": keep only the audio, converted to MP3. None: the video.
    audio_format: str | None = None


def hostname(value):
    if not isinstance(value, str):
        raise DownloadFailure("input", "올바른 호스트 이름이 필요합니다.")
    try:
        return ipaddress.ip_address(value).compressed
    except ValueError:
        pass
    try:
        result = value.rstrip(".").encode("idna").decode("ascii").lower()
    except (UnicodeError, AttributeError):
        raise DownloadFailure("input", "올바른 호스트 이름이 필요합니다.") from None
    if len(result) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", result):
        raise DownloadFailure("input", "올바른 호스트 이름이 필요합니다.")
    if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-") for label in result.split(".")):
        raise DownloadFailure("input", "올바른 호스트 이름이 필요합니다.")
    return result


def validate_url(url):
    if not isinstance(url, str) or not url or len(url) > 16384 or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise DownloadFailure("input", "공백 없는 HTTP(S) 영상 URL을 입력하세요.")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
        hostname(parsed.hostname)
    except ValueError:
        raise DownloadFailure("input", "인증 정보가 없는 올바른 HTTP(S) URL을 입력하세요.") from None
    return parsed


def _apply(settings, values, base):
    if not isinstance(values, dict):
        raise DownloadFailure("config", "설정은 JSON 객체여야 합니다.")
    unknown = set(values) - set(Settings.__dataclass_fields__)
    if unknown:
        raise DownloadFailure("config", "알 수 없는 설정: " + ", ".join(sorted(unknown)))
    data = dict(values)
    if "output_dir" in data:
        value = data["output_dir"]
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise DownloadFailure("config", "output_dir은 비어 있지 않은 경로여야 합니다.")
        path = Path(value).expanduser()
        data["output_dir"] = (base / path).resolve() if not path.is_absolute() else path.resolve()
    result = replace(settings, **data)
    if not isinstance(result.container, str) or result.container not in {"mp4", "mkv", "webm"}:
        raise DownloadFailure("config", "container는 mp4, mkv, webm 중 하나여야 합니다.")
    if result.max_height is not None and (type(result.max_height) is not int or not 1 <= result.max_height <= 16384):
        raise DownloadFailure("config", "max_height는 1~16384 정수 또는 null이어야 합니다.")
    if type(result.retries) is not int or not 0 <= result.retries <= 10:
        raise DownloadFailure("config", "retries는 0~10 정수여야 합니다.")
    if type(result.timeout) not in {int, float} or not 1 <= result.timeout <= 120:
        raise DownloadFailure("config", "timeout은 1~120초여야 합니다.")
    if type(result.verify_decode) is not bool:
        raise DownloadFailure("config", "verify_decode는 true 또는 false여야 합니다.")
    if not (result.audio_format is None or result.audio_format == "mp3"):
        raise DownloadFailure("config", "audio_format은 mp3 또는 null이어야 합니다.")
    return result


def _resolved(settings):
    # A height cap means nothing for an audio file. Cleared only once every layer is applied,
    # so a profile that switches back to video keeps the cap it inherits.
    return replace(settings, max_height=None) if settings.audio_format else settings


def load_settings(url, config_path=None, overrides=None):
    host = hostname(validate_url(url).hostname)
    settings = Settings()
    if config_path is not None:
        path = Path(config_path).resolve()
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise DownloadFailure("config", f"설정 파일을 읽을 수 없습니다: {error}") from None
        if not isinstance(document, dict) or set(document) - {"global", "profiles"}:
            raise DownloadFailure("config", "설정 최상위 키는 global, profiles만 지원합니다.")
        settings = _apply(settings, document.get("global", {}), path.parent)
        profiles = document.get("profiles", [])
        if not isinstance(profiles, list):
            raise DownloadFailure("config", "profiles는 배열이어야 합니다.")
        matches, seen = [], set()
        for profile in profiles:
            if not isinstance(profile, dict) or set(profile) != {"hosts", "settings"}:
                raise DownloadFailure("config", "각 profile에는 hosts와 settings가 필요합니다.")
            hosts = profile["hosts"]
            if not isinstance(hosts, list) or not hosts:
                raise DownloadFailure("config", "hosts는 비어 있지 않은 호스트 배열이어야 합니다.")
            candidate = _apply(settings, profile["settings"], path.parent)
            for value in hosts:
                if not isinstance(value, str):
                    raise DownloadFailure("config", "hosts에는 호스트 문자열만 사용할 수 있습니다.")
                domain = hostname(value)
                if domain in seen:
                    raise DownloadFailure("config", "중복된 profile 호스트: " + domain)
                seen.add(domain)
                if host == domain or host.endswith("." + domain):
                    matches.append((len(domain.split(".")), len(domain), candidate))
        if matches:
            settings = max(matches, key=lambda item: item[:2])[2]
    return _resolved(_apply(settings, {k: v for k, v in (overrides or {}).items() if v is not None}, Path.cwd()))
