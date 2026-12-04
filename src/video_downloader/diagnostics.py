"""Small, allowlisted diagnostic records; never export a queue or raw logs."""
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import uuid
from urllib.parse import urlsplit

from . import __version__

SCHEMA = "video-downloader-diagnostic/1"
CATEGORIES = {"input", "config", "extraction", "unsupported", "protected", "authentication",
              "access", "network", "runtime", "filesystem", "download", "verification", "no_audio", "internal", "unknown"}
PHASES = {"queued", "starting", "extracting", "downloading", "processing", "verifying", "unknown"}
ROUTES = {"native", "generic", "discovered", "rendered", "unknown"}
MAX_REPORT_BYTES = 32 * 1024


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def version(name):
    try:
        value = importlib.metadata.version(name)
        return value if re.fullmatch(r"[\w.+-]{1,48}", value, flags=re.ASCII) else "unknown"
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def number(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def choice(value, allowed, default="unknown"):
    return value if isinstance(value, str) and value in allowed else default


def safe_version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9.+-]{1,48}", value) else "unknown"


def failure_context(job):
    source = job.diagnostic if isinstance(getattr(job, "diagnostic", None), dict) else {}
    category = choice(source.get("category"), CATEGORIES)
    # Older queue records have only the category prefix in the display text.
    if category == "unknown":
        match = re.match(r"^\[([a-z]+)\]", job.detail or "")
        category = match.group(1) if match and match.group(1) in CATEGORIES else "unknown"
    return {"category": category,
            "phase": choice(source.get("phase"), PHASES),
            "route": choice(job.route, ROUTES),
            "http_status": number(source.get("http_status"), 100, 599),
            "process_exit": number(source.get("process_exit"), -2147483648, 4294967295),
            "browser_retry": source.get("browser_retry") is True}


GENERIC_ADVICE = ("추가 확인이 필요합니다", "현재 정보만으로 원인을 확정할 수 없습니다. 링크 재분석 또는 진단 보고서를 이용해 확인할 수 있습니다.")


def advice(job):
    context = failure_context(job)
    status, category = context["http_status"], context["category"]
    if status == 429:
        return "요청이 너무 많습니다", "사이트가 요청을 제한했습니다. 잠시 기다린 뒤 다시 시도하세요. 반복 재시도는 제한을 늘릴 수 있습니다."
    if status == 404:
        return "주소에 접근할 수 없습니다", "원래 페이지가 열리는지 확인하세요. 삭제·주소 변경·접근 조건을 응답 코드만으로 확정할 수는 없습니다."
    if status == 403:
        return "사이트가 요청을 거절했습니다", "브라우저에서 공개 재생이 되는지 확인하세요. 접근 조건이나 영상 주소 만료 등이 원인일 수 있습니다. 링크 재분석으로 현재 상태를 확인할 수 있습니다."
    messages = {
        "authentication": ("로그인 또는 본인 확인이 필요합니다", "현재 앱은 계정·쿠키 가져오기를 지원하지 않습니다. 로그인 없이 공개 재생되는 원래 링크인지 확인하세요."),
        "protected": ("보호된 콘텐츠입니다", "해당 보호 방식은 현재 다운로드 범위에 포함되지 않습니다. 사이트가 제공하는 저장 기능을 확인하세요."),
        "unsupported": ("영상 추출 방법을 찾지 못했습니다", "원래 영상 페이지 주소인지 확인하세요. 공개 재생이 된다면 진단 보고서와 공개 가능한 재현 주소를 제작자에게 전달할 수 있습니다."),
        "extraction": ("영상 정보를 읽지 못했습니다", "사이트 변경 또는 현재 엔진의 처리 문제가 있을 수 있습니다. 링크를 다시 분석하고 최신 버전을 확인하세요."),
        "network": ("네트워크 연결을 확인해 주세요", "인터넷 연결과 해당 사이트 접속 상태를 확인한 뒤 재시도하세요. 완료 파일과 부분 파일은 보존됩니다."),
        "filesystem": ("저장 위치를 확인해 주세요", "저장 폴더의 쓰기 권한·남은 공간·파일 사용 여부를 확인하세요."),
        "runtime": ("프로그램 구성요소를 확인해 주세요", "배포 ZIP 전체를 새 폴더에 다시 풀어 실행하세요. EXE 옆의 _internal 폴더가 필요합니다."),
        "verification": ("받은 파일을 확인하지 못했습니다", "영상·길이·화질 또는 파일 검사 조건을 충족하지 못했습니다. 파일은 보존됩니다. 진단 보고서로 원인을 확인할 수 있습니다."),
        "no_audio": ("이 영상에는 음성이 없습니다", "음성이 없어 MP3로 받을 수 없습니다. 영상으로 받으려면 링크를 다시 추가하고 화질을 고르세요."),
        "download": ("영상 전송 또는 후처리가 실패했습니다", "네트워크와 저장 공간을 확인하고 재시도하세요. 서버가 지원하는 경우 기존 부분 파일에서 이어받습니다."),
        "input": ("지원하는 영상 링크인지 확인해 주세요", "HTTP(S) 단일 영상 링크를 사용하세요. 실시간 방송과 재생목록 확장은 현재 지원하지 않습니다."),
        "config": ("설정을 확인해 주세요", "저장 폴더와 화질 설정을 확인하세요. 기존 대기열 파일을 직접 삭제하지 마세요."),
    }
    return messages.get(category, GENERIC_ADVICE)


def safe_settings(source):
    source = source if isinstance(source, dict) else {}
    return {"max_height": number(source.get("max_height"), 1, 16384),
            "container": choice(source.get("container"), {"mp4", "mkv", "webm"}, "mp4"),
            "retries": number(source.get("retries"), 0, 10) if number(source.get("retries"), 0, 10) is not None else 3,
            "timeout": source.get("timeout") if type(source.get("timeout")) in {int, float} and 1 <= source["timeout"] <= 120 else 20,
            "verify_decode": source.get("verify_decode") is True,
            "audio_format": choice(source.get("audio_format"), {"mp3"}, None)}


def make_report(job, include_site=False):
    report = {"schema": SCHEMA, "report_id": uuid.uuid4().hex, "created_at": utc_now(),
              "application": {"version": __version__, "os": platform.system()},
              "engine": {"yt_dlp": version("yt-dlp")}, "failure": failure_context(job),
              "settings": safe_settings(job.settings),
              "privacy": {"original_url_included": False, "paths_included": False,
                          "raw_logs_included": False, "site_included": bool(include_site)}}
    if include_site:
        host = urlsplit(job.url).hostname or ""
        if re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host):
            report["site"] = {"host": host}
    return report


def report_text(report):
    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


def save_report(path, report):
    """Write only after a user chooses a destination; leave no partial export."""
    path = Path(path)
    text = report_text(report)
    if len(text.encode("utf-8")) > MAX_REPORT_BYTES:
        raise ValueError("진단 보고서가 허용 크기를 초과했습니다.")
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_report(path):
    """Treat incoming reports as data. Never import commands or replay their URL."""
    path = Path(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_REPORT_BYTES + 1)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("Diagnostic report exceeds 32 KiB")
    try:
        data = json.loads(raw)
    except RecursionError:
        raise ValueError("Diagnostic report nesting is too deep") from None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("Unsupported diagnostic report schema")
    if not isinstance(data.get("failure"), dict) or not isinstance(data.get("settings"), dict):
        raise ValueError("Missing structured diagnostic fields")
    # Return only fields used by maintainer tooling, ignoring arbitrary extras.
    failure = data["failure"]
    application = data.get("application") if isinstance(data.get("application"), dict) else {}
    engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
    return {"schema": SCHEMA,
            "application": {"version": safe_version(application.get("version")),
                            "os": choice(application.get("os"), {"Windows", "Linux", "Darwin"})},
            "engine": {"yt_dlp": safe_version(engine.get("yt_dlp"))}, "failure": {
                "category": choice(failure.get("category"), CATEGORIES),
                "phase": choice(failure.get("phase"), PHASES),
                "route": choice(failure.get("route"), ROUTES),
                "http_status": number(failure.get("http_status"), 100, 599),
                "browser_retry": failure.get("browser_retry") is True},
            "settings": safe_settings(data["settings"])}
