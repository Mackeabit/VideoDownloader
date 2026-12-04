"""Check installed dependencies and tools, optionally exercising a hidden Qt loop."""
import argparse
import hashlib
import importlib.metadata as metadata
import json
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {"PySide6": "6.12.0", "PyInstaller": "6.22.3", "yt-dlp": "2026.11.23", "yt-dlp-ejs": "0.8.0", "curl-cffi": "0.17.0"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gui", action="store_true", help="Exercise a hidden native Qt widget and bounded event loop")
    args = parser.parse_args()
    result = {"python": platform.python_version(), "os": platform.system(), "architecture": platform.machine(), "packages": {}, "tools": {}, "failures": []}
    if sys.version_info < (3, 11) or sys.platform != "win32":
        result["failures"].append("Prepared for Windows and Python 3.11+ only")
    for package, expected in EXPECTED.items():
        try:
            actual = metadata.version(package)
            result["packages"][package] = actual
            if actual != expected:
                result["failures"].append(f"{package}: expected {expected}, found {actual}; verify intentional updates")
        except metadata.PackageNotFoundError:
            result["failures"].append(f"Missing package: {package}")
    manifest_path = ROOT / "vendor/runtime-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"files": []}
    if not manifest["files"]:
        result["failures"].append("Missing runtime provenance manifest")
    for entry in manifest["files"]:
        path = ROOT / entry["path"]
        try:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != entry["sha256"]:
                raise ValueError("SHA-256 differs from reviewed copy")
            proc = subprocess.run([str(path), entry["version_arg"]], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if proc.returncode:
                raise ValueError(f"Version command returned {proc.returncode}")
            result["tools"][entry["name"]] = (proc.stdout or proc.stderr).splitlines()[0]
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            result["failures"].append(f"{entry['name']}: {error}")
    try:
        import yt_dlp
        import yt_dlp_ejs
        result["engine_import"] = yt_dlp.version.__version__
        result["ejs_import"] = Path(yt_dlp_ejs.__file__).name
        from yt_dlp.networking.impersonate import ImpersonateTarget
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
            result["impersonation"] = ydl._impersonate_target_available(ImpersonateTarget())
        if not result["impersonation"]:
            result["failures"].append("Engine impersonation: no curl_cffi target is available")
    except Exception as error:
        result["failures"].append(f"Engine import: {type(error).__name__}: {error}")
    if args.gui:
        try:
            from PySide6.QtCore import QTimer, qVersion
            from PySide6.QtWidgets import QApplication, QLabel
            app = QApplication.instance() or QApplication([])
            label = QLabel("환경 점검 · VideoDownloader")
            label.resize(320, 80)
            label.winId()
            ticks = []
            QTimer.singleShot(20, lambda: ticks.append(True))
            QTimer.singleShot(120, app.quit)
            code = app.exec()
            if code or not ticks:
                raise RuntimeError("Qt scheduled callback did not run")
            result["qt"] = {"version": qVersion(), "event_loop": "passed", "platform": app.platformName()}
        except Exception as error:
            result["failures"].append(f"GUI: {type(error).__name__}: {error}")
    result["status"] = "passed" if not result["failures"] else "failed"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not result["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
