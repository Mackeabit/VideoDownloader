"""Optional CLI using the same engine as the GUI."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from video_downloader.app import main
raise SystemExit(main())
