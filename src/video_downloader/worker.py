"""Version 1 JSON-lines worker. All output is explicit, even in windowed builds."""
from dataclasses import asdict
import json
from pathlib import Path
import time

from .app import run_download
from .config import load_settings
from .errors import DownloadFailure, redact
from .runtime import tool


class Cancelled(BaseException):
    pass


def main(directory):
    directory = Path(directory).resolve()
    with (directory / "events.jsonl").open("a", encoding="utf-8", buffering=1) as stream:
        def emit(**data):
            stream.write(json.dumps({"v": 1, **data}, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()

        def check_cancel():
            if (directory / "cancel").exists():
                raise Cancelled()

        try:
            # The parent assigns the worker to its Windows job before releasing it.
            deadline = time.monotonic() + 20
            while not (directory / "go").exists():
                check_cancel()
                if time.monotonic() > deadline:
                    raise DownloadFailure("runtime", "작업 관리자의 시작 응답이 없습니다.")
                time.sleep(0.05)
            request = json.loads((directory / "request.json").read_text(encoding="utf-8"))
            if request.get("v") != 1:
                raise DownloadFailure("input", "작업 통신 버전이 일치하지 않습니다.")
            settings = load_settings(request["url"], overrides=request["settings"])
            import yt_dlp.version
            emit(type="runtime", engine=yt_dlp.version.__version__, tools={n: tool(n) for n in ("ffmpeg", "ffprobe", "node")})
            result = run_download(request["url"], settings, event=emit, check_cancel=check_cancel,
                                  notify=lambda message: emit(type="log", detail=redact(message)))
            emit(type="result", state="completed", path=str(result.path), route=result.route,
                 media=asdict(result.media), existing=result.existing)
            return 0
        except Cancelled:
            emit(type="result", state="cancelled", detail="취소했습니다. 완료 파일과 이어받기용 부분 파일은 보존합니다.")
            return 130
        except DownloadFailure as error:
            emit(type="result", state="failed", category=error.category, detail=error.detail, http_status=error.http_status)
        except OSError as error:
            emit(type="result", state="failed", category="filesystem", detail=redact(error))
        except Exception as error:
            emit(type="result", state="failed", category="internal", detail=redact(f"{type(error).__name__}: {error}"))
        return 1
