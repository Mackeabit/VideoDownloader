"""Private, atomic preflight inbox; admission is separate from analysis."""
from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
import uuid

from .errors import CorruptState, DownloadFailure, redact


@dataclass
class Candidate:
    id: str
    url: str
    output_dir: str
    status: str = "pending"
    title: str = ""
    reason: str = "분석 대기 중"
    heights: list = field(default_factory=list)
    max_height: int | None = None
    checked: bool = True
    audio: bool | None = None  # found by analysis: True, False (silent video) or None (unknown)
    mp3: bool = False  # chosen: download only the audio as MP3


class IntakeStore:
    def __init__(self, path):
        self.path = Path(path)
        self.entries = []
        if not self.path.exists():
            return
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ValueError("Inbox too large")
            data = json.loads(raw)
            if data.get("v") != 1 or not isinstance(data.get("entries"), list):
                raise ValueError("Invalid inbox")
            identities = set()
            for record in data["entries"]:
                entry = Candidate(**record)
                if (not all(isinstance(v, str) for v in (entry.id, entry.url, entry.output_dir, entry.title, entry.reason))
                        or not entry.id or entry.id in identities or type(entry.checked) is not bool
                        or entry.status not in {"pending", "analyzing", "ready", "failed", "cancelled"}
                        or type(entry.audio) not in (type(None), bool)
                        or type(entry.mp3) is not bool or (entry.mp3 and entry.audio is False)
                        or not isinstance(entry.heights, list)
                        or any(type(h) is not int or not 0 < h <= 16384 for h in entry.heights)
                        or (entry.max_height is not None and
                            (type(entry.max_height) is not int or entry.max_height not in entry.heights))):
                    raise ValueError("Invalid inbox entry")
                identities.add(entry.id)
                if entry.status == "analyzing":
                    entry = replace(entry, status="cancelled", reason="이전 분석이 중단됐습니다. 다시 분석을 눌러 주세요.")
                self.entries.append(entry)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise CorruptState(self.path, "저장된 분석 결과(analysis.json)를 읽을 수 없습니다.") from None

    def commit(self, entries):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            content = json.dumps({"v": 1, "entries": [asdict(e) for e in entries]}, ensure_ascii=False, indent=2)
            if len(content.encode("utf-8")) > 8 * 1024 * 1024:
                raise OSError("분석 목록이 너무 큽니다. 기존 결과 일부를 정리해 주세요.")
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(self.path)
        except OSError as error:
            raise DownloadFailure("filesystem", "분석 결과 저장 실패: " + redact(error)) from None
        self.entries = entries

    def append(self, urls, output_dir):
        keys = {(e.url, e.output_dir) for e in self.entries}
        entries = list(self.entries)
        for url in urls:
            if (url, output_dir) not in keys:
                keys.add((url, output_dir))
                entries.append(Candidate(uuid.uuid4().hex, url, output_dir))
        if len(entries) != len(self.entries):
            self.commit(entries)

    def update(self, identity, **values):
        self.commit([replace(e, **values) if e.id == identity else e for e in self.entries])

    def remove(self, identities):
        self.commit([e for e in self.entries if e.id not in identities])


class UnreadableInbox:
    """Stands in for an unreadable analysis.json so the download list stays usable.

    Every write raises the original CorruptState; the window offers to move the file aside.
    """

    def __init__(self, error):
        self.error, self.path, self.entries = error, error.path, []

    def _refuse(self, *args, **kwargs):
        raise self.error

    commit = append = update = remove = _refuse


def chosen_height(entry):
    """The height cap the analysis window shows for an entry: a lower found quality, else None (best).

    A cap equal to the best found height (offered as an option by 1.0.0) is the same as "best".
    """
    lower = sorted(set(entry.heights))[:-1]
    return entry.max_height if entry.max_height in lower else None


def download_options(entry):
    """Queue settings for an analyzed entry: exactly what its row shows."""
    if entry.mp3:
        return {"output_dir": entry.output_dir, "audio_format": "mp3"}
    return {"output_dir": entry.output_dir, "max_height": chosen_height(entry)}


def analysis_failure(result):
    if result.get("reason") == "cancelled":
        return "cancelled", "분석을 취소했습니다. 다시 분석으로 확인할 수 있습니다."
    reason = result.get("reason")
    if reason == "timeout":
        return "failed", "분석 시간이 초과됐습니다. 다운로드 불가로 확정된 것은 아닙니다. 재분석해 주세요."
    messages = {
        "input": "올바른 단일 영상 HTTP(S) URL인지 확인해 주세요.",
        "authentication": "로그인이 필요한 영상입니다. 현재 앱은 로그인을 지원하지 않습니다.",
        "access": "현재 서버에서 접근을 허용하지 않습니다.",
        "network": "네트워크 문제로 분석하지 못했습니다. 잠시 후 재분석해 주세요.",
        "unsupported": "현재 지원되는 방식으로 영상을 찾지 못했습니다.",
        "protected": "DRM 또는 지원하지 않는 암호화 형식입니다.",
        "runtime": "분석에 필요한 실행 구성요소를 확인하지 못했습니다.",
        "filesystem": "분석용 임시 파일을 저장하지 못했습니다.",
    }
    category = result.get("category") or reason
    text = messages.get(category, "분석을 완료하지 못했습니다. 다시 분석으로 확인해 주세요.")
    if category == "access":
        text = {404: "영상 페이지를 찾지 못했습니다. 주소나 삭제 여부를 확인해 주세요.",
                429: "서버가 요청을 제한했습니다. 잠시 후 재분석해 주세요."}.get(result.get("http_status"), text)
    if type(result.get("http_status")) is int:
        text += f" (HTTP {result['http_status']})"
    return "failed", text
