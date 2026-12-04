"""Explicit portable resources; no dependency on the creator's PATH."""
import os
from pathlib import Path
import subprocess
import sys

from .errors import DownloadFailure


ROOT = Path(__file__).resolve().parents[2]


def tool(name):
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "tools" / (name + ".exe")
    elif name == "render_probe":
        path = ROOT / "build" / "render-probe" / "render_probe.exe"  # scripts/build_render_probe.py
    else:
        path = ROOT / "vendor" / ("node" if name == "node" else "ffmpeg") / (name + ".exe")
    if not path.is_file():
        raise DownloadFailure("runtime", f"포함된 {name} 실행 파일이 없습니다. ZIP 전체를 다시 풀어 주세요.")
    return str(path)


def command(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)


def data_root():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VideoDownloaderApp"


def notices_root():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "notices"
    return ROOT


def icon_path():
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else ROOT
    return root / "assets" / "app.ico"


def fonts_root():
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else ROOT
    return root / "assets" / "fonts" / "pretendard"


def worker_command(directory):
    if getattr(sys, "frozen", False):
        return sys.executable, ["--worker", str(directory)]
    return sys.executable, ["-B", str(ROOT / "scripts/launch_app.py"), "--worker", str(directory)]
