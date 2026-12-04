"""Opt-in package acceptance using real UI, worker, loopback and synthetic media."""
from dataclasses import asdict
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.resources
import json
from pathlib import Path
import platform
import shutil
import sys
import threading
import time
import traceback

from PySide6.QtCore import QCoreApplication, QEvent, QTimer, qVersion
from PySide6.QtGui import QFont, QFontInfo, QRawFont
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPlainTextEdit

from .config import Settings
from .engine import verify_media, verify_mp3
from .errors import DownloadFailure
from .gui import MainWindow
from .queue import QueueController
from .rows import ROW_HEIGHT
from .runtime import command, tool


# A page whose player is created by JavaScript and requests its video with a
# Referer and a cookie: only the hidden-browser route can find and repeat it.
RENDERED_PAGES = {
    "/rendered.html": ("<!doctype html><title>브라우저 분석 검증</title><div id=app></div><script>"
                       "setTimeout(()=>{const f=document.createElement('iframe');f.src='/rendered-player.html';"
                       "f.width=640;f.height=360;document.getElementById('app').appendChild(f);},200);</script>"),
    "/rendered-player.html": ("<!doctype html><video id=v width=640 height=360 muted></video><script>"
                              "document.cookie='vd_check=1; path=/';const v=document.getElementById('v');"
                              "v.src=['/rend','ered','.mp4'].join('');v.play().catch(()=>{});</script>"),
}


def verify_components(output):
    """Explicit packaging probe, also used after replacing external Qt modules."""
    import importlib
    import pkgutil
    import video_downloader
    import PySide6
    import shiboken6
    from yt_dlp.dependencies import mutagen
    modules = {"video_downloader": video_downloader.__file__}
    for entry in pkgutil.iter_modules(video_downloader.__path__):
        module = importlib.import_module("video_downloader." + entry.name)
        modules[module.__name__] = module.__file__
    result = {"frozen": bool(getattr(sys, "frozen", False)), "own_modules": modules,
              "mutagen_absent": mutagen is None,
              "qt_python_files": {"PySide6": PySide6.__file__, "shiboken6": shiboken6.__file__},
              "replacement_markers": {"PySide6": getattr(PySide6, "_vd_replacement_probe", False),
                                      "shiboken6": getattr(shiboken6, "_vd_replacement_probe", False)}}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


def run(app, root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    result = {"frozen": bool(getattr(sys, "frozen", False)), "qt": qVersion(), "python": platform.python_version(),
              "developer_tools_on_path": {n: shutil.which(n) for n in ("python", "node", "ffmpeg")}}
    server = None
    window = None
    timer = None
    try:
        source = root / "fixture.mp4"
        process = command([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-c:a", "aac", "-movflags", "+faststart", str(source)], timeout=40)
        assert process.returncode == 0, process.stderr
        content = source.read_bytes()
        expected = hashlib.sha256(content).hexdigest()
        result["fixture_bytes"] = len(content)
        silent_source = root / "silent.mp4"
        process = command([tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24", "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-an", "-movflags", "+faststart", str(silent_source)], timeout=40)
        assert process.returncode == 0, process.stderr
        silent_content = silent_source.read_bytes()
        import yt_dlp_ejs.yt.solver
        resources = importlib.resources.files(yt_dlp_ejs.yt.solver)
        result["ejs"] = {}
        for name in ("core.min.js", "lib.min.js"):
            resource = resources.joinpath(name)
            result["ejs"][name] = len(resource.read_bytes())
            with importlib.resources.as_file(resource) as path:
                assert command([tool("node"), "--check", str(path)], timeout=20).returncode == 0
        ranges = []
        rendered_refused = []
        slow = [True]
        recovered = [False]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                try:
                    if self.path in RENDERED_PAGES:
                        # The player address exists only after JavaScript runs.
                        body = RENDERED_PAGES[self.path].encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if self.path == "/rendered.mp4" and not (
                            self.headers.get("Referer", "").endswith("/rendered-player.html")
                            and "vd_check=1" in self.headers.get("Cookie", "")):
                        rendered_refused.append(self.path)
                        self.send_error(403)
                        return
                    if self.path in {"/fast.html", "/slow.html", "/unknown-height.html"} or (self.path == "/recover.html" and recovered[0]):
                        media_path = "/fast.mp4" if self.path in {"/unknown-height.html", "/recover.html"} else self.path.replace(".html", ".mp4")
                        dimensions = '' if self.path == "/unknown-height.html" else ' height="360" width="640"'
                        body = f'<html><title>검증용 영상</title><video><source src="{media_path}" type="video/mp4"{dimensions}></video></html>'.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if self.path == "/silent.mp4":
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Content-Length", str(len(silent_content)))
                        self.end_headers()
                        self.wfile.write(silent_content)
                        return
                    if self.path == "/stall.mp4":
                        time.sleep(12)
                    if self.path not in {"/fast.mp4", "/slow.mp4", "/stall.mp4", "/rendered.mp4"}:
                        self.send_error(404)
                        return
                    start = 0
                    header = self.headers.get("Range", "")
                    if header.startswith("bytes="):
                        start = int(header[6:].split("-")[0])
                        if start:
                            ranges.append(start)
                    self.send_response(206 if start else 200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(content) - start))
                    self.send_header("Accept-Ranges", "bytes")
                    if start:
                        self.send_header("Content-Range", f"bytes {start}-{len(content)-1}/{len(content)}")
                    self.end_headers()
                    for index in range(start, len(content), 16384):
                        self.wfile.write(content[index:index + 16384])
                        self.wfile.flush()
                        if self.path == "/slow.mp4" and slow[0]:
                            time.sleep(0.04)
                except (ConnectionError, OSError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        window = MainWindow(root / "state")
        window.show()
        regular = QFontInfo(app.font())
        # The SemiBold face is used by dialog titles (the main window has no in-page heading).
        title = window.intake_dialog.findChild(QLabel, "dialogTitle")
        title.ensurePolished()
        semibold = QFontInfo(title.font())
        assert regular.family() == semibold.family() == "Pretendard"
        assert regular.weight() == QFont.Weight.Normal
        assert semibold.weight() == QFont.Weight.DemiBold and semibold.styleName() == "SemiBold"
        sample = "영상 다운로드가힣ABC0123"
        for weight in (QFont.Weight.Normal, QFont.Weight.DemiBold):
            raw = QRawFont.fromFont(QFont("Pretendard", 10, weight))
            assert raw.isValid() and all(raw.supportsCharacter(ord(char)) for char in sample)
        result["font"] = {"family": regular.family(), "regular_weight": int(regular.weight()),
                          "heading_weight": int(semibold.weight()), "heading_style": semibold.styleName(),
                          "hangul_latin_digits_verified": True}
        icon_sizes = sorted(size.width() for size in window.windowIcon().availableSizes())
        assert not window.windowIcon().isNull() and {16, 32, 48, 256} <= set(icon_sizes)
        assert not app.windowIcon().isNull(), "Application icon is missing"
        result["icon"] = {"loaded": True, "sizes": icon_sizes}
        license_checks = []

        def inspect_license():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QDialog):
                text = dialog.findChild(QPlainTextEdit).toPlainText()
                license_checks.append("GNU GENERAL PUBLIC LICENSE" in text and "Version 3, 29 June 2007" in text
                                      and "Microsoft WebView2 SDK" in text)
                dialog.accept()

        QTimer.singleShot(10, inspect_license)
        window.about_button.click()
        assert license_checks == [True], "Application license dialog missing its bundled license"
        result["licenses"] = "Application and third-party license dialog passed"
        from PySide6.QtCore import QEventLoop
        from .support_ui import SupportDialog, UpdateDialog
        from .queue import Job
        diagnostic_job = Job("diagnostic", base + "/missing.mp4?token=PRIVATE", {}, state="failed",
                             diagnostic={"category": "access", "http_status": 404})
        support = SupportDialog(diagnostic_job, window)
        support.show()
        assert "PRIVATE" not in support.preview.toPlainText()
        support.job.url = base + "/fast.html"
        support_result = []
        loop = QEventLoop()
        support.task.finished.connect(lambda data: (support_result.append(data), loop.quit()))
        support.probe()
        owned = support.task.directory
        support_timer = QTimer()
        support_timer.setSingleShot(True)
        support_timer.timeout.connect(lambda: support.task.cancel("timeout"))
        support_timer.start(20000)
        loop.exec()
        support_timer.stop()
        assert support_result and support_result[0]["status"] == "found", support_result
        assert not owned.exists() and not diagnostic_job.diagnostic.get("phase")
        support.grab().save(str(root / "support.png"))
        support.close()
        support.deleteLater()
        update = UpdateDialog(window, auto_start=False)
        update.show_result({"status": "available", "version": "99.0.0"})
        assert "99.0.0" in update.message.text() and not update.task.running
        update.show()
        update.grab().save(str(root / "update.png"))
        update.close()
        update.deleteLater()
        result["support"] = {"frozen_probe": True, "temporary_cleaned": True,
                             "report_secret_excluded": True, "update_ui": True}
        controller = window.controller
        try:
            controller.add(["file:///not-a-video"], {"output_dir": str(root / "media")})
            raise AssertionError("Invalid URL accepted")
        except DownloadFailure:
            assert len(controller.jobs) == 0
        # Its own folder: the real download below must not collide with the later "저장 영상" fixtures.
        window.destination.set_path(str(root / "분석 후 받기"))
        # Analysis window: each video offers only the qualities found for it; 받기 moves it to the
        # download list, which normally starts it at once (held back for the first admissions).
        window.start_after_admission = False
        window.urls.setPlainText("\n".join(base + path for path in ("/fast.html", "/unknown-height.html", "/recover.html")))
        window.add_button.click()
        intake = window.intake
        dialog = window.intake_dialog
        assert intake.busy and dialog.isVisible() and not controller.jobs and not window.urls.toPlainText()
        assert window.order == [], "Analysis rows must stay out of the download list"

        def wait_analysis():
            analysis_loop = QEventLoop()
            poll = QTimer()
            deadline = time.monotonic() + 35
            def inspect():
                if (not intake.task.running and not intake.todo and
                        all(e.status not in {"pending", "analyzing"} for e in intake.store.entries)):
                    analysis_loop.quit()
                elif time.monotonic() > deadline:
                    intake.cancel()
                    analysis_loop.quit()
            poll.timeout.connect(inspect)
            poll.start(20)
            analysis_loop.exec()
            poll.stop()
            assert time.monotonic() < deadline, "Preflight timeout"
        wait_analysis()
        entries = intake.store.entries
        assert [e.status for e in entries] == ["ready", "ready", "failed"]
        known = dialog.row(entries[0].id).quality
        # A plain file does not say whether it has audio, so MP3 is offered and checked after download.
        assert [known.itemText(i) for i in range(known.count())] == ["최고 화질 (360p)", "", "MP3 · 음성만"]
        assert known.currentData() is None
        unknown = dialog.row(entries[1].id).quality
        assert [unknown.itemText(i) for i in range(unknown.count())] == ["원본 (해상도 정보 없음)", "", "MP3 · 음성만"]
        assert "404" in entries[2].reason
        assert dialog.admit_button.isEnabled() and set(dialog.row(entries[2].id).buttons) == {"retry", "remove"}
        dialog.grab().save(str(root / "intake.png"))
        queue_target = controller.root / "queue.json"
        queue_target.mkdir()
        entered = intake.store.path.read_bytes()
        dialog.admit_button.click()
        assert not controller.jobs and controller.process is None
        assert not (controller.root / "jobs").exists()
        assert intake.store.path.read_bytes() == entered
        assert "저장하지 못" in intake.last_message and "저장하지 못" in window.statusBar().currentMessage()
        assert dialog.isVisible() and "저장하지 못" in dialog.message.text()
        result["queue_save_failure"] = {"input_preserved": True, "no_job_or_worker": True,
                                       "error_visible": True, "preserved_in": "analysis.json"}
        queue_target.rmdir()
        dialog.admit_button.click()
        assert [j.settings["max_height"] for j in controller.jobs] == [None, None]
        assert len(intake.store.entries) == 1 and intake.store.entries[0].status == "failed"
        assert dialog.isVisible(), "The failed link must stay in the analysis window"
        result["queue_save_failure"]["retry_persisted"] = len(
            json.loads(queue_target.read_text(encoding="utf-8"))["jobs"]) == 2
        from .intake import IntakeStore
        assert "404" in IntakeStore(intake.store.path).entries[0].reason
        recovered[0] = True
        # The held jobs leave first, so the real admission below owns the only worker.
        assert controller.remove_selected({j.id for j in controller.jobs}) == 2
        failed_entry = intake.store.entries[0]
        dialog.row(failed_entry.id).button("retry").click()
        wait_analysis()
        assert intake.store.entries[0].status == "ready"
        # Real path: 받기 while another link is still being analyzed starts exactly one download worker.
        window.start_after_admission = True
        window.urls.setPlainText(base + "/fast.html")
        window.add_button.click()
        assert intake.task.running and len(intake.store.entries) == 2
        dialog.row(failed_entry.id).button("admit").click()
        admitted = controller.jobs[0]
        assert len(controller.jobs) == 1 and controller.running and controller.active is admitted
        worker = controller.process
        assert worker is not None
        window.start_downloads()
        assert controller.process is worker, "A second start must not launch another worker"

        def wait_idle(message):
            idle_loop = QEventLoop()
            idle_poll = QTimer()
            idle_deadline = time.monotonic() + 60
            idle_poll.timeout.connect(lambda: (controller.active is None and not controller.running
                                               and not intake.task.running or time.monotonic() > idle_deadline)
                                      and idle_loop.quit())
            idle_poll.start(20)
            idle_loop.exec()
            idle_poll.stop()
            assert time.monotonic() < idle_deadline, message
        wait_idle("Admitted download timeout")
        assert admitted.state == "completed", admitted.detail
        assert hashlib.sha256(Path(admitted.path).read_bytes()).hexdigest() == expected
        assert [j.id for j in controller.jobs] == [admitted.id]
        still = intake.store.entries
        assert len(still) == 1 and still[0].status == "ready" and dialog.isVisible()
        # 모두 MP3로 switches every row (and back); then MP3 is chosen in this row's quality list.
        song = dialog.row(still[0].id)
        dialog.mp3_button.click()
        assert intake.store.entries[0].mp3 and song.quality.currentData() == "mp3"
        assert dialog.mp3_button.text() == "모두 영상으로"
        dialog.mp3_button.click()
        assert not intake.store.entries[0].mp3 and song.quality.currentData() is None
        song.quality.setCurrentIndex(song.quality.count() - 1)
        assert intake.store.entries[0].mp3 and "MP3" in song.detail.full
        dialog.grab().save(str(root / "intake-mp3.png"))
        song.button("admit").click()
        assert not intake.store.entries and not dialog.isVisible()
        mp3_job = controller.jobs[-1]
        assert mp3_job.settings.get("audio_format") == "mp3" and mp3_job.settings["max_height"] is None
        wait_idle("MP3 download timeout")
        assert mp3_job.state == "completed", mp3_job.detail
        mp3_path = Path(mp3_job.path)
        mp3 = asdict(verify_mp3(mp3_path, decode=True))
        assert mp3_path.suffix == ".mp3" and abs(mp3["duration"] - 8) < 0.5, mp3
        tags = command([tool("ffprobe"), "-v", "error", "-show_entries", "format_tags=title:stream=codec_name,bit_rate",
                        "-of", "json", str(mp3_path)], timeout=20)
        probe = json.loads(tags.stdout)
        # The tag is the title shown in the list (yt-dlp names page videos "<page title> (1)").
        assert probe["format"]["tags"]["title"] == mp3_job.title and mp3_job.title.startswith("검증용 영상"), probe
        assert [s["codec_name"] for s in probe["streams"]] == ["mp3"] and int(probe["streams"][0]["bit_rate"]) == 192000, probe
        leftovers = [p.name for p in mp3_path.parent.iterdir() if ".source." in p.name or p.suffix == ".part"]
        assert not leftovers, leftovers
        result["mp3"] = {"all_rows_toggle": True, "quality_list_choice": True, "media": mp3,
                         "bit_rate": 192000, "title_tag": True, "no_intermediate_left": True}
        result["intake"] = {"best_quality_preselected": True, "only_found_qualities_offered": True,
            "unknown_original_only": True, "partial_admission": True, "failed_reason_persisted": True,
            "row_reanalysis": True, "window_closes_when_empty": True,
            "admitted_while_analyzing_downloaded_once": True}
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        # Retain the separate runtime failure/cancel/resume fixture identities.
        assert controller.remove_selected({admitted.id, mp3_job.id}) == 2
        controller.add([base + path for path in ("/fast.html", "/missing.mp4", "/slow.html")],
                       {"output_dir": str(root / "저장 영상"), "max_height": 720})
        assert controller.add([base + "/fast.html"], controller.jobs[0].settings) == 0
        result["layouts"] = []
        for name, width, height in (("minimum", 880, 650), ("compact", 760, 440)):
            window.resize(width, height)
            for _ in range(3):
                app.processEvents()
            assert window.width() == width and window.height() == height
            viewport = window.list.viewport().height()
            assert viewport >= 2 * ROW_HEIGHT
            for key in window.order[:2]:
                for button in window.row(*key).buttons.values():
                    corner = button.mapTo(window.list.viewport(), button.rect().bottomRight())
                    assert window.list.viewport().rect().contains(corner), (name, button.text())
            result["layouts"].append({"size": [width, height], "list_viewport": viewport,
                                      "row_height": ROW_HEIGHT,
                                      "device_pixel_ratio": window.devicePixelRatioF()})
            window.grab().save(str(root / f"ui-{name}.png"))
        window.tabs["problem"].click()
        assert window.order == []
        window.tabs["all"].click()
        assert len(window.order) == 3
        window.resize(1120, 800)
        result["events"] = []
        ticks, cancelled, phase = [0], [False], ["initial"]
        rendered_started = [0.0]
        deadline = time.monotonic() + 150
        before = [None]

        def on_event(job_id, event):
            kind = event.get("type")
            if kind in {"runtime", "metadata", "result", "phase"}:
                result["events"].append({"job": job_id, **event})
            if phase[0] == "initial" and job_id == controller.jobs[2].id and kind == "progress" and event.get("downloaded", 0) >= 65536 and not cancelled[0]:
                cancelled[0] = True
                controller.pause()
                controller.cancel({job_id})

        controller.event_received.connect(on_event)

        def finish_failure():
            result.update(status="failed", traceback=traceback.format_exc())
            controller.pause()
            if controller.active:
                controller._terminate()
            app.quit()

        def tick():
            try:
                ticks[0] += 1
                assert time.monotonic() < deadline, "Acceptance timeout"
                if phase[0] == "initial" and controller.active and not result.get("active_removal_protected"):
                    active = controller.active
                    window.select_jobs({active.id})
                    assert not window.remove_selected_button.isEnabled()
                    window.remove_selected_button.click()
                    assert controller.active is active and active in controller.jobs
                    result["active_removal_protected"] = True
                if phase[0] == "initial" and not controller.running and controller.active is None and not cancelled[0]:
                    raise AssertionError([(j.state, j.detail) for j in controller.jobs])
                if phase[0] == "initial" and cancelled[0] and controller.active is None:
                    assert [j.state for j in controller.jobs] == ["completed", "failed", "cancelled"]
                    first = Path(controller.jobs[0].path)
                    before[0] = (first.stat().st_mtime_ns, hashlib.sha256(first.read_bytes()).hexdigest())
                    assert before[0][1] == expected
                    parts = list((root / "저장 영상").glob("*.part"))
                    assert parts and parts[0].stat().st_size > 0
                    result["cancel_partial_bytes"] = parts[0].stat().st_size
                    partial_before = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in parts]
                    cancelled_job = controller.jobs[2]
                    kept_ids = [j.id for j in controller.jobs[:2]]
                    window.select_jobs({cancelled_job.id})
                    assert window.remove_selected_button.isEnabled()
                    window.remove_selected_button.click()
                    assert [j.id for j in controller.jobs] == kept_ids
                    assert not window.selected_ids()
                    assert not window.remove_selected_button.isEnabled()
                    assert before[0] == (first.stat().st_mtime_ns, hashlib.sha256(first.read_bytes()).hexdigest())
                    assert partial_before == [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in parts]
                    restored = QueueController(root / "state")
                    restored.timer.stop()
                    assert [j.id for j in restored.jobs] == kept_ids
                    result["cancelled_removal"] = {"removed": 1, "partial_unchanged": True, "completed_file_unchanged": True, "persisted": True}
                    slow[0] = False
                    phase[0] = "resume"
                    assert controller.add([cancelled_job.url], cancelled_job.settings) == 1
                    assert controller.jobs[2].id != cancelled_job.id
                    resumed = controller.jobs[2].id
                    window.row("job", resumed).button("cancel").click()
                    assert controller.jobs[2].state == "cancelled"
                    # 이어받기 also starts the queue again (start twice: no duplicate worker).
                    window.row("job", resumed).button("retry").click()
                    assert controller.jobs[2].state in {"queued", "starting"} and controller.running
                    controller.start()
                elif phase[0] == "resume" and controller.active is None and not controller.running:
                    assert [j.state for j in controller.jobs] == ["completed", "failed", "completed"]
                    assert ranges, "No HTTP Range resume observed"
                    result["resume_offsets"] = ranges
                    for job in (controller.jobs[0], controller.jobs[2]):
                        assert hashlib.sha256(Path(job.path).read_bytes()).hexdigest() == expected
                        result.setdefault("media", []).append(asdict(verify_media(job.path, decode=True)))
                    first = Path(controller.jobs[0].path)
                    assert before[0] == (first.stat().st_mtime_ns, hashlib.sha256(first.read_bytes()).hexdigest())
                    result["prior_success_preserved"] = True
                    completed_paths = [Path(j.path) for j in controller.jobs if j.state == "completed"]
                    file_snapshots = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in completed_paths]
                    failed_id = controller.jobs[1].id
                    window.select_jobs({controller.jobs[2].id})
                    window.grab().save(str(root / "before-cleanup.png"))
                    assert window.clear_completed_button.isEnabled()
                    window.clear_completed_button.click()
                    assert [j.id for j in controller.jobs] == [failed_id]
                    assert window.list.count() == 1 and not window.selected_ids()
                    assert not window.clear_completed_button.isEnabled()
                    assert file_snapshots == [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in completed_paths]
                    restored = QueueController(root / "state")
                    restored.timer.stop()
                    assert [j.id for j in restored.jobs] == [failed_id]
                    result["completed_cleanup"] = {"removed": 2, "retained_states": [j.state for j in restored.jobs],
                        "files_unchanged": True, "persisted": True, "removed_selection_cleared": True}
                    window.grab().save(str(root / "after-cleanup.png"))
                    controller.add([base + "/fast.html"], {"output_dir": str(root / "quality cap"), "max_height": 100, "retries": 0})
                    phase[0] = "cap"
                    controller.start()
                elif phase[0] == "cap" and controller.active is None and not controller.running:
                    assert controller.jobs[-1].state == "failed"
                    assert not list((root / "quality cap").glob("*.mp4"))
                    result["quality_cap_enforced"] = True
                    # MP3 of a file that turns out to have no audio: a clear failure, nothing left behind.
                    controller.add([base + "/silent.mp4"], {"output_dir": str(root / "무음 MP3"), "audio_format": "mp3", "retries": 0})
                    phase[0] = "silent-mp3"
                    controller.start()
                elif phase[0] == "silent-mp3" and controller.active is None and not controller.running:
                    job = controller.jobs[-1]
                    assert job.state == "failed" and job.detail.startswith("[no_audio]"), job.detail
                    folder = root / "무음 MP3"
                    assert not folder.exists() or not any(folder.iterdir()), list(folder.iterdir())
                    window.refresh()
                    assert "음성이 없습니다" in window.row("job", job.id).detail.full
                    result["mp3_without_audio"] = {"state": job.state, "category": "no_audio", "files_left": 0}
                    # Keep the existing selected-removal fixture's row identities.
                    assert controller.remove_selected({job.id}) == 1
                    controller.add([base + "/unknown-height.html"], {"output_dir": str(root / "화질 정보 없는 영상"), "max_height": 720, "retries": 0})
                    phase[0] = "unknown-height"
                    controller.start()
                elif phase[0] == "unknown-height" and controller.active is None and not controller.running:
                    job = controller.jobs[-1]
                    assert job.state == "completed", job.detail
                    media = asdict(verify_media(job.path, decode=True))
                    assert media["height"] == 360 and media["height"] <= job.settings["max_height"]
                    result["unknown_height_cap"] = {"state": job.state, "max_height": job.settings["max_height"], "media": media}
                    # Keep the existing selected-removal fixture's row identities.
                    assert controller.remove_selected({job.id}) == 1
                    assert Path(job.path).is_file()
                    controller.add([base + "/rendered.html"], {"output_dir": str(root / "브라우저 분석"), "retries": 0})
                    phase[0] = "rendered"
                    rendered_started[0] = time.monotonic()
                    controller.start()
                elif phase[0] == "rendered" and controller.active is None and not controller.running:
                    job = controller.jobs[-1]
                    assert job.state == "completed", job.detail
                    assert job.route == "rendered", job.route
                    media = asdict(verify_media(job.path, decode=True))
                    assert media["height"] == 360 and media["audio"]
                    result["rendered"] = {"state": job.state, "route": job.route, "media": media,
                                          "seconds": round(time.monotonic() - rendered_started[0], 1),
                                          "header_refusals_before_success": len(rendered_refused)}
                    assert controller.remove_selected({job.id}) == 1
                    controller.add([base + "/stall.mp4"], {"output_dir": str(root / "stall"), "timeout": 20, "retries": 0})
                    # A queued successor: closing must never start it.
                    controller.add([base + "/fast.html"], {"output_dir": str(root / "닫는 중 대기"), "retries": 0})
                    phase[0] = "stall"
                    controller.start()
                elif phase[0] == "stall" and controller.active and controller.active.state == "extracting":
                    phase[0] = "closing"
                    # Close while a link is also being analyzed: both workers stop, nothing new starts.
                    window.urls.setPlainText(base + "/slow.html")
                    window.add_button.click()
                    assert window.intake.task.running
                    result["close_started"] = time.monotonic()
                    # Exercise the real close path during an unresponsive request.
                    window.close()
                    assert not controller.running and not window.intake_dialog.isVisible()
                    assert not window.centralWidget().isEnabled()
                elif phase[0] == "closing" and controller.active is None and not window.intake.task.running:
                    assert [j.state for j in controller.jobs[-2:]] == ["cancelled", "queued"]
                    result["close_cancel_seconds"] = time.monotonic() - result.pop("close_started")
                    assert result["close_cancel_seconds"] < 8
                    result["ui_timer_ticks"] = ticks[0]
                    assert ticks[0] > 20
                    result["job_states"] = [j.state for j in controller.jobs]
                    waiting = root / "닫는 중 대기"
                    assert not waiting.exists() or not any(waiting.iterdir())
                    assert controller.remove_selected({controller.jobs[-1].id}) == 1
                    leftover = window.intake.store.entries
                    assert len(leftover) == 1 and leftover[0].status in {"pending", "cancelled"}
                    assert window.intake.remove({leftover[0].id}) == 1
                    result["close_with_successor"] = {"successor_started": False, "analysis_stopped": True,
                                                      "link_kept": leftover[0].status}
                    window.closing = False
                    window.centralWidget().setEnabled(True)
                    window.show()
                    kept_id = controller.jobs[1].id
                    files = list((root / "저장 영상").glob("*"))
                    snapshots = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in files]
                    window.select_jobs({controller.jobs[0].id, controller.jobs[2].id})
                    window.grab().save(str(root / "before-selected-delete.png"))
                    assert window.remove_selected_button.isEnabled()
                    window.remove_selected_button.click()
                    assert [j.id for j in controller.jobs] == [kept_id]
                    assert window.list.count() == 1 and not window.selected_ids()
                    assert not window.remove_selected_button.isEnabled()
                    assert snapshots == [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in files]
                    restored = QueueController(root / "state")
                    restored.timer.stop()
                    assert [j.id for j in restored.jobs] == [kept_id]
                    assert result["active_removal_protected"]
                    result["selected_removal"] = {"removed_states": ["failed", "cancelled"], "retained_states": ["failed"],
                        "files_unchanged": True, "persisted": True, "removed_selection_cleared": True}
                    window.grab().save(str(root / "screenshot.png"))
                    result["status"] = "passed"
                    app.quit()
            except BaseException:
                finish_failure()

        # Keep the verification driver alive while exercising MainWindow.close().
        app.setQuitOnLastWindowClosed(False)
        timer = QTimer()
        timer.setInterval(50)
        timer.timeout.connect(tick)
        timer.start()
        assert window.start_button.isVisible()
        window.start_button.click()
        controller.start()
        app.exec()
        if result.get("status") != "passed":
            result.setdefault("status", "failed")
    except BaseException:
        result.update(status="failed", traceback=traceback.format_exc())
    finally:
        # Dispose test-owned Qt objects while QApplication is still alive, not
        # during interpreter shutdown with callbacks retaining the window.
        if timer:
            timer.stop()
            timer.deleteLater()
        if window:
            window.controller.timer.stop()
            if window.controller.group:
                window.controller.group.close()
            window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if server:
            server.shutdown()
            server.server_close()
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result.get("status") == "passed" else 1
