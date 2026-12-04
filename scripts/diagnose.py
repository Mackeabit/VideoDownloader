"""Inspect sanitized reports or explicitly reproduce a URL in isolated storage."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from video_downloader.config import validate_url
from video_downloader.diagnostics import make_report, read_report, report_text, save_report
from video_downloader.errors import DownloadFailure


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    actions = result.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("inspect", help="Read only; no URL requests or commands")
    inspect.add_argument("report", type=Path)
    for name in ("probe", "download"):
        action = actions.add_parser(name)
        source = action.add_mutually_exclusive_group(required=True)
        source.add_argument("--url")
        source.add_argument("--url-file", type=Path, help="Local UTF-8 file containing one URL")
        action.add_argument("--settings-report", type=Path, help="Import allowlisted settings only")
        action.add_argument("--report", type=Path, help="Explicit destination for sanitized JSON")
        action.add_argument("--max-height", type=int)
        action.add_argument("--timeout", type=int, default=90, choices=range(10, 181), metavar="10..180")
        if name == "download":
            action.add_argument("--output", type=Path, required=True, help="New test directory; must not exist")
    return result


def run(args):
    if args.action == "inspect":
        print(report_text(read_report(args.report)), end="")
        return 0
    url = args.url
    if args.url_file:
        with args.url_file.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError("URL input exceeds 16 KiB")
        url = raw.decode("utf-8-sig").strip()
    validate_url(url)
    if args.max_height is not None and not 1 <= args.max_height <= 16384:
        raise ValueError("Invalid height")
    options = read_report(args.settings_report)["settings"] if args.settings_report else {}
    if args.max_height is not None:
        options["max_height"] = args.max_height
    elif not args.settings_report:
        options["max_height"] = 720
    options.update(retries=0, timeout=12, verify_decode=True)
    from PySide6.QtCore import QCoreApplication, QTimer
    from video_downloader.background import SupportTask
    from video_downloader.queue import Job, QueueController
    application = QCoreApplication([])
    job = Job(id="reproduction", url=url, settings=options, state="failed")
    success = False
    if args.action == "probe":
        task = SupportTask()

        def completed(result):
            nonlocal success
            success = result.get("status") == "found"
            job.route = result.get("route", "unknown")
            job.diagnostic = {"category": result.get("category", "unknown"), "phase": "extracting",
                              "http_status": result.get("http_status")}
            application.quit()

        task.finished.connect(completed)
        QTimer.singleShot(0, lambda: task.start({"mode": "probe", "url": url, "settings": options}, args.timeout * 1000))
    else:
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
        options["output_dir"] = str(output / "media")
        controller = QueueController(output / "state")
        if not controller.add([url], options):
            raise ValueError("Cannot persist isolated test queue")
        deadline = QTimer()
        deadline.setSingleShot(True)

        def stop():
            controller.pause()
            if controller.active:
                controller.cancel({controller.active.id})

        deadline.timeout.connect(stop)
        poll = QTimer()

        def finished():
            nonlocal job, success
            if controller.active is None and not controller.running:
                job = controller.jobs[0]
                success = job.state == "completed"
                application.quit()

        poll.timeout.connect(finished)
        poll.start(100)
        deadline.start(args.timeout * 1000)
        QTimer.singleShot(0, controller.start)
    application.exec()
    report = make_report(job)
    report["reproduction"] = {"mode": args.action, "success": success,
                              "media_downloaded": args.action == "download" and success}
    if args.report:
        save_report(args.report, report)
    print(report_text(report), end="")
    return 0 if success else 1


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (OSError, ValueError, DownloadFailure):
        # Input errors can contain private paths, URLs or arbitrary report text.
        print("Cannot complete the operation. Check the input, schema and destination permissions.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
