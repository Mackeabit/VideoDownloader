"""Source and frozen entry point; worker never imports the Qt UI."""
from pathlib import Path
import os
import sys

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in {"--worker", "--support-worker", "--verify-components"}:
        # Windowed PyInstaller has no console streams. JSONL uses explicit files.
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        if sys.argv[1] == "--verify-components":
            from video_downloader.verification import verify_components as main
        elif sys.argv[1] == "--support-worker":
            from video_downloader.support_worker import main
        else:
            from video_downloader.worker import main
        raise SystemExit(main(Path(sys.argv[2])))
    from video_downloader.gui import main
    raise SystemExit(main())
