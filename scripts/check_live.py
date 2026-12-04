"""Explicit bounded public-sample check of a supplied packaged worker."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from PySide6.QtCore import QCoreApplication, QTimer
import video_downloader.queue as queue


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--exe', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--url', action='append', help='Override the default public samples; repeat for each bounded sample')
    parser.add_argument('--max-height', type=int, choices=range(1, 16385), metavar='1..16384', help='Optional pixel-height cap for the packaged worker')
    args = parser.parse_args()
    exe, output = args.exe.resolve(), args.output.resolve()
    output.mkdir(parents=True)
    # Worker inherits only OS tools on PATH; all media tools must come from its bundle.
    windows = Path(os.environ.get('SYSTEMROOT', r'C:\Windows'))
    os.environ['PATH'] = os.pathsep.join(map(str, [windows / 'System32', windows]))
    for key in list(os.environ):
        if key in {'PYTHONHOME', 'PYTHONPATH'} or key.startswith(('QT_', 'QML')):
            os.environ.pop(key)
    queue.worker_command = lambda directory: (str(exe), ['--worker', str(directory)])
    app = QCoreApplication([])
    controller = queue.QueueController(output / 'state')
    events = []
    controller.event_received.connect(lambda job, event: events.append({'job': job, **event}) if event.get('type') != 'progress' else None)
    controller.add(args.url or ['https://www.youtube.com/watch?v=BaW_jenozKc',
                               'https://media.w3.org/2010/05/sintel/trailer.mp4'],
                   {'output_dir': str(output / 'media'), 'max_height': args.max_height, 'retries': 1, 'timeout': 15, 'verify_decode': True})
    started = time.monotonic()

    def tick():
        if time.monotonic() - started > 180:
            controller.pause()
            if controller.active:
                controller.cancel({controller.active.id})
        if controller.active is None and not controller.running:
            app.quit()

    timer = QTimer()
    timer.setInterval(200)
    timer.timeout.connect(tick)
    timer.start()
    controller.start()
    app.exec()
    result = {'exe': str(exe), 'jobs': [asdict(job) for job in controller.jobs], 'events': events,
              'elapsed_seconds': time.monotonic() - started}
    (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    for job in controller.jobs:
        print(json.dumps({'state': job.state, 'route': job.route, 'media': job.media, 'detail': job.detail}, ensure_ascii=False))
    return 0 if all(job.state == 'completed' for job in controller.jobs) else 1


if __name__ == '__main__':
    raise SystemExit(main())
