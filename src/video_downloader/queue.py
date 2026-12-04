"""Sequential Qt supervisor; network/media work is confined to owned workers."""
from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
import shutil
import time
import uuid

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from .app import output_stem
from .config import load_settings
from .errors import CorruptState, DownloadFailure, redact
from .runtime import worker_command
from .windows_job import WindowsJob

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
# A worker that reports nothing for this long is treated as stalled. Downloads
# report progress several times a second; merging and full decoding are bounded.
STALL_SECONDS = 60 * 60


@dataclass
class Job:
    id: str
    url: str
    settings: dict
    state: str = "queued"
    title: str = ""
    detail: str = "대기 중"
    progress: float = 0
    downloaded: int = 0
    speed: float = 0
    path: str = ""
    media: dict = field(default_factory=dict)
    route: str = ""
    diagnostic: dict = field(default_factory=dict)


class QueueController(QObject):
    changed = Signal()
    event_received = Signal(str, dict)
    problem = Signal(str)

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs = []
        self.active = None
        self.process = None
        self.group = None
        self.running = False
        self.directory = None
        self.offset = 0
        self.buffer = b""
        self.result = None
        self.cancel_time = None
        self.started_at = 0
        self.last_event_at = 0
        self._load()
        self._remove_stale_job_folders()
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def _load(self):
        path = self.root / "queue.json"
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for record in data["jobs"]:
                job = Job(**record)
                if not isinstance(job.diagnostic, dict):
                    raise ValueError("Invalid diagnostic record")
                load_settings(job.url, overrides=job.settings)
                if job.state not in TERMINAL | {"queued"}:
                    job.state, job.detail = "interrupted", "앱이 종료되어 중단되었습니다. 재시도하면 이어받습니다."
                self.jobs.append(job)
        except (OSError, ValueError, KeyError, TypeError, DownloadFailure):
            # Preserve the source on parse errors; never silently overwrite it.
            self.running = False
            raise CorruptState(path, "저장된 대기열(queue.json)을 읽을 수 없습니다.") from None

    def _remove_stale_job_folders(self):
        """Worker folders hold only messages (request, events, go/cancel), never media.
        The application lock guarantees no other instance is using them."""
        jobs = self.root / "jobs"
        if jobs.is_dir():
            for folder in jobs.iterdir():
                if folder.is_dir() and not folder.is_symlink():
                    shutil.rmtree(folder, ignore_errors=True)

    def _remove_job_folder(self, directory):
        if directory is not None and directory.parent == self.root / "jobs":
            shutil.rmtree(directory, ignore_errors=True)

    def save(self, jobs=None):
        target = self.root / "queue.json"
        temp = target.with_suffix(".tmp")
        try:
            records = self.jobs if jobs is None else jobs
            temp.write_text(json.dumps({"v": 1, "jobs": [asdict(j) for j in records]}, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(target)
            return True
        except OSError as error:
            self.problem.emit("대기열 저장 실패: " + redact(error))
            return False

    def clear_completed(self):
        """Remove persisted completed records only; never touch output files."""
        return self.remove_selected({job.id for job in self.jobs if job.state == "completed"})

    def remove_selected(self, ids):
        """Remove selected inactive records, preserving media and the active worker."""
        previous = self.jobs
        retained = [job for job in previous if job.id not in ids or job is self.active]
        count = len(previous) - len(retained)
        if not count:
            return 0
        self.jobs = retained
        if not self.save():
            self.jobs = previous
            return None
        self.changed.emit()
        return count

    def add(self, urls, options):
        return self.add_batch([(url, options) for url in urls])

    def add_batch(self, items):
        """Commit all per-URL choices before starting any worker."""
        prepared = []
        keys = set()
        # A video and an MP3 of one link share a stem but are different files.
        for job in self.jobs:
            settings = load_settings(job.url, overrides=job.settings)
            keys.add((str(settings.output_dir), output_stem(job.url, settings), settings.audio_format))
        for url, options in items:
            settings = load_settings(url, overrides=options)
            key = (str(settings.output_dir), output_stem(url, settings), settings.audio_format)
            if key in keys:
                continue
            keys.add(key)
            normalized = asdict(settings)
            normalized["output_dir"] = str(settings.output_dir)
            if normalized["audio_format"] is None:
                # Video jobs stay readable by 1.1.0, which rejects unknown settings.
                del normalized["audio_format"]
            prepared.append(Job(uuid.uuid4().hex, url, normalized))
        if not prepared:
            return 0
        # Persist the candidate before exposing it to signals, the UI or a worker.
        candidate = self.jobs + prepared
        if not self.save(candidate):
            return None
        self.jobs = candidate
        self.changed.emit()
        if self.running:
            self._next()
        return len(prepared)

    def start(self):
        self.running = True
        self._next()
        self.changed.emit()

    def pause(self):
        self.running = False
        self.changed.emit()

    def retry(self, ids):
        candidate = [replace(job, state="queued", detail="이어받기 대기 중", progress=0)
                     if job.id in ids and job is not self.active and job.state in {"failed", "cancelled", "interrupted"}
                     else job for job in self.jobs]
        count = sum(old is not new for old, new in zip(self.jobs, candidate))
        if not count:
            return 0
        if not self.save(candidate):
            return None
        self.jobs = candidate
        self.changed.emit()
        if self.running:
            self._next()
        return count

    def cancel(self, ids):
        candidate = []
        requested = False
        for job in self.jobs:
            if job.id in ids and job is self.active and self.result is None and self.cancel_time is None:
                try:
                    (self.directory / "cancel").touch()
                except OSError as error:
                    self.problem.emit(redact(error))
                self.cancel_time = time.monotonic()
                job.state, job.detail = "cancelling", "취소 중 · 부분 파일을 보존합니다."
                requested = True
            elif job.id in ids and job.state == "queued":
                job = replace(job, state="cancelled", detail="대기열에서 취소됨")
                requested = True
            candidate.append(job)
        if not requested:
            return
        if self.save(candidate):
            self.jobs = candidate
        else:
            # Active cancellation must still proceed. Stop scheduling if its
            # result or an inactive cancellation cannot be persisted.
            self.running = False
        self.changed.emit()

    def _next(self):
        if not self.running or self.active is not None:
            return
        self.active = next((j for j in self.jobs if j.state == "queued"), None)
        if self.active is None:
            self.running = False
            self.changed.emit()
            return
        job = self.active
        self.offset, self.buffer, self.result, self.cancel_time = 0, b"", None, None
        self.started_at = self.last_event_at = time.monotonic()
        self.directory = self.root / "jobs" / uuid.uuid4().hex
        try:
            self.directory.mkdir(parents=True)
            (self.directory / "request.json").write_text(json.dumps({"v": 1, "url": job.url, "settings": job.settings}, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            job.state, job.detail = "failed", redact(error)
            self._remove_job_folder(self.directory)
            self.active = None
            if not self.save():
                self.running = False
            self.changed.emit()
            QTimer.singleShot(0, self._next)
            return
        previous = job.state, job.detail, job.diagnostic
        job.diagnostic = {"phase": "starting"}
        job.state, job.detail = "starting", "작업 시작 중"
        if not self.save():
            job.state, job.detail, job.diagnostic = previous
            self._remove_job_folder(self.directory)
            self.active = None
            self.running = False
            self.changed.emit()
            return
        process = self.process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        process.readyReadStandardOutput.connect(lambda: process.readAllStandardOutput())
        process.readyReadStandardError.connect(lambda: process.readAllStandardError())
        process.started.connect(self._started)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._error)
        program, arguments = worker_command(self.directory)
        process.start(program, arguments)
        self.changed.emit()

    def _started(self):
        try:
            self.group = WindowsJob(int(self.process.processId()))
            (self.directory / "go").touch()
        except OSError as error:
            self.result = {"state": "failed", "detail": "작업 격리 실패: " + redact(error)}
            self.process.kill()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart and self.active:
            self.result = {"state": "failed", "detail": "다운로드 작업을 실행할 수 없습니다."}
            self._finished(-1, QProcess.ExitStatus.CrashExit)

    def _poll(self):
        if self.active is None:
            return
        path = self.directory / "events.jsonl"
        try:
            if path.exists():
                with path.open("rb") as stream:
                    stream.seek(self.offset)
                    chunk = stream.read(1024 * 1024)
                    self.offset += len(chunk)
                self.buffer += chunk
                while b"\n" in self.buffer:
                    line, self.buffer = self.buffer.split(b"\n", 1)
                    try:
                        event = json.loads(line)
                        if event.get("v") == 1:
                            self._event(event)
                    except (ValueError, TypeError):
                        self.result = {"state": "failed", "detail": "작업 이벤트를 해석할 수 없습니다."}
                        self._terminate()
                if len(self.buffer) > 1024 * 1024:
                    self.result = {"state": "failed", "detail": "작업 이벤트 크기가 허용 범위를 초과했습니다."}
                    self._terminate()
        except OSError as error:
            self.problem.emit("진행 정보 읽기 실패: " + redact(error))
        if self.cancel_time is not None and time.monotonic() - self.cancel_time > 5:
            self._terminate()
            self.cancel_time = float("inf")
        if self.result is None and time.monotonic() - self.last_event_at > STALL_SECONDS:
            self.result = {"state": "failed", "category": "download",
                           "detail": "작업이 1시간 동안 응답하지 않아 중단했습니다. 부분 파일은 보존하며 재시도하면 이어받습니다."}
            self._terminate()

    def _terminate(self):
        try:
            if self.group:
                self.group.terminate()
            elif self.process:
                self.process.kill()
        except OSError:
            if self.group:
                self.group.close()

    def _event(self, event):
        job = self.active
        kind = event.get("type")
        self.last_event_at = time.monotonic()
        if self.result is not None:
            return
        if kind == "result":
            self.result = event
        elif kind == "metadata":
            job.title = event.get("title", "")
        elif kind == "mode":
            # Requests were repeated as a browser after a refusal; kept for the diagnostic report.
            job.diagnostic["browser_retry"] = event.get("browser") is True
        elif kind == "phase" and self.cancel_time is None:
            job.state = event["phase"]
            job.detail = event.get("detail", "")
            job.route = event.get("route", job.route)
            job.diagnostic["phase"] = event["phase"]
        elif kind == "progress" and self.cancel_time is None:
            job.state = "downloading" if event.get("phase") == "downloading" else "processing"
            job.diagnostic["phase"] = job.state
            job.downloaded = event.get("downloaded") or 0
            total = event.get("total")
            job.progress = min(99.9, 100 * job.downloaded / total) if total else 0
            job.speed = event.get("speed") or 0
            job.detail = f"{job.downloaded / 1048576:.1f} MiB 수신" + (f" · 약 {event['eta']:.0f}초 남음" if event.get("eta") is not None else "")
        elif kind == "log" and self.cancel_time is None:
            job.detail = event.get("detail", "")
        self.event_received.emit(job.id, event)
        self.changed.emit()

    def _finished(self, code, status):
        if self.active is None:
            return
        self._poll()
        job = self.active
        result = self.result or {"state": "cancelled" if self.cancel_time is not None else "failed",
                                 "detail": "취소했습니다. 부분 파일은 보존합니다." if self.cancel_time is not None else f"작업이 예기치 않게 종료되었습니다 ({code}). 부분 파일은 보존합니다."}
        if result["state"] == "completed" and code != 0:
            result = {"state": "failed", "detail": "결과 수신 후 작업이 비정상 종료되었습니다. 파일은 보존합니다."}
        job.state = result["state"]
        job.detail = result.get("detail", "기존 완료 파일 확인" if result.get("existing") else "다운로드 완료 · 파일 검사 통과")
        if result.get("category"):
            job.detail = f"[{result['category']}] {job.detail}"
        job.diagnostic.update(category=result.get("category", "unknown"), http_status=result.get("http_status"), process_exit=code)
        if job.state == "completed":
            job.path, job.media, job.route, job.progress = result["path"], result["media"], result["route"], 100
        job.speed = 0
        if self.group:
            self.group.close()
        self.group = None
        if self.process:
            self.process.deleteLater()
        self._remove_job_folder(self.directory)
        self.process, self.active, self.directory = None, None, None
        if not self.save():
            self.running = False
        self.changed.emit()
        QTimer.singleShot(0, self._next)
