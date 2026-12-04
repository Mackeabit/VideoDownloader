"""Sequential per-URL analysis, quality choice and durable failed rows.

IntakeController owns the analysis task and the admission of analyzed entries into the
download queue; IntakeDialog is the step between adding links and downloading them.
"""
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .background import PROBE_TIMEOUT_MS, SupportTask
from .config import validate_url
from .errors import DownloadFailure
from .intake import analysis_failure, chosen_height
from .rows import MP3, RowList


STATUS = {"pending": "분석 대기", "analyzing": "분석 중", "ready": "받기 준비됨",
          "failed": "분석 실패", "cancelled": "분석 중단"}


class IntakeController(QObject):
    changed = Signal()
    message = Signal(str)

    def __init__(self, store, admit, parent=None, task=None):
        super().__init__(parent)
        self.store, self.admit = store, admit
        self.task = task if task is not None else SupportTask(self)
        self.active = None
        self.todo = []
        self.closing = False
        self.last_message = ""
        self.task.finished.connect(self.completed)

    @property
    def busy(self):
        return self.task.running or bool(self.todo)

    def report(self, error):
        self.say(error.detail if isinstance(error, DownloadFailure) else str(error))

    def say(self, text):
        self.last_message = text
        self.message.emit(text)

    def entry(self, identity):
        return next((e for e in self.store.entries if e.id == identity), None)

    def analyze_pending(self):
        self.begin({e.id for e in self.store.entries if e.status == "pending"})

    def retry(self, identities):
        identities = {i for i in identities if i != self.active and i not in self.todo}
        if not identities:
            return
        try:
            for entry in self.store.entries:
                if entry.id in identities and entry.status != "pending":
                    self.store.update(entry.id, status="pending", reason="분석 대기 중")
        except DownloadFailure as error:
            self.report(error)
        self.begin(identities)

    def begin(self, identities):
        if self.closing:
            return
        self.todo += [e.id for e in self.store.entries
                      if e.id in identities and e.id != self.active and e.id not in self.todo]
        self._next()

    def _next(self):
        if self.task.running or self.closing:
            return
        while self.todo:
            identity = self.todo.pop(0)
            entry = self.entry(identity)
            if entry is None:
                continue
            try:
                validate_url(entry.url)
                self.store.update(identity, status="analyzing", reason="영상 정보 확인 중…")
            except DownloadFailure as error:
                try:
                    self.store.update(identity, status="failed", reason=error.detail)
                except DownloadFailure as storage_error:
                    self.todo.clear()
                    self.report(storage_error)
                continue
            self.active = identity
            self.task.start({"mode": "analyze", "url": entry.url}, timeout_ms=PROBE_TIMEOUT_MS)
            self.changed.emit()
            return
        self.changed.emit()

    def completed(self, result):
        identity, self.active = self.active, None
        if identity and self.entry(identity) is not None:
            try:
                if result.get("status") == "found":
                    heights = sorted({h for h in result.get("heights", []) if type(h) is int and 0 < h <= 16384})
                    audio = result.get("audio") if type(result.get("audio")) is bool else None
                    previous = self.entry(identity)
                    # The best quality is preselected; a lower choice made before re-analysis is kept if still offered.
                    choice = previous.max_height if previous.max_height in heights[:-1] else None
                    self.store.update(identity, status="ready", title=str(result.get("title") or "영상")[:160],
                        reason="확인된 화질 중 선택하세요." if heights else "해상도를 미리 확인할 수 없습니다. 원본으로 받고 저장 후 검사합니다.",
                        heights=heights, max_height=choice, audio=audio,
                        # MP3 chosen before the analysis finished stays, unless the video has no audio.
                        mp3=previous.mp3 and audio is not False)
                else:
                    status, reason = analysis_failure(result)
                    self.store.update(identity, status=status, reason=reason)
            except DownloadFailure as error:
                self.todo.clear()
                self.report(error)
        self.changed.emit()
        if self.todo and not self.closing:
            QTimer.singleShot(0, self._next)

    def cancel(self):
        self.todo.clear()
        if self.task.running:
            self.task.cancel()
        self.changed.emit()

    def choose(self, identity, value):
        """`value` is a row's quality item: None (best), a height, or "mp3"."""
        # Switching to MP3 keeps the height choice, so switching back restores it.
        values = {"mp3": True} if value == MP3 else {"mp3": False, "max_height": value}
        try:
            self.store.update(identity, **values)
        except DownloadFailure as error:
            self.report(error)
        # The row's text and icon follow the choice (and fall back to the stored one on failure).
        self.changed.emit()

    def can_mp3(self, entry):
        return entry.audio is not False

    def all_mp3(self):
        """True when every entry that can be an MP3 already is one (and there is at least one)."""
        eligible = [e for e in self.store.entries if self.can_mp3(e)]
        return bool(eligible) and all(e.mp3 for e in eligible)

    def choose_all(self, mp3):
        """Set MP3 or video for every row at once, including links still waiting for analysis."""
        entries = self.store.entries
        try:
            self.store.commit([replace(e, mp3=mp3 and self.can_mp3(e)) for e in entries])
        except DownloadFailure as error:
            self.report(error)
            self.changed.emit()
            return
        silent = sum(not self.can_mp3(e) for e in entries)
        self.say(f"음성이 없는 영상 {silent}개는 영상으로 받습니다." if mp3 and silent else "")
        self.changed.emit()

    def remove(self, identities):
        """Remove analysis rows; the row being analyzed is kept until its task ends."""
        identities = {i for i in identities if i != self.active}
        if not identities:
            return 0
        before = len(self.store.entries)
        try:
            self.store.remove(identities)
        except DownloadFailure as error:
            # The rows are still listed, so they also stay scheduled for analysis.
            self.report(error)
            return None
        self.todo = [i for i in self.todo if i not in identities]
        self.changed.emit()
        return before - len(self.store.entries)

    def admit_ids(self, identities):
        """Add analyzed rows to the queue as one batch; failures keep every choice."""
        # Download exactly what each row shows (a cap equal to the best height means the best).
        entries = [replace(e, max_height=None if e.mp3 else chosen_height(e))
                   for e in self.store.entries if e.status == "ready" and e.id in identities]
        if not entries:
            return 0
        try:
            count = self.admit(entries)
        except DownloadFailure as error:
            self.report(error)
            return None
        if count is None:
            self.say("대기열을 저장하지 못했습니다. 분석 결과와 화질 선택은 유지됩니다. 다시 받기를 눌러 주세요.")
            self.changed.emit()
            return None
        try:
            self.store.remove({e.id for e in entries})
        except DownloadFailure as error:
            self.say(f"대기열에 {count}개 반영됐지만 분석 목록 정리에 실패했습니다. "
                     "같은 화질로 다시 받아도 중복 다운로드는 만들지 않습니다. " + error.detail)
            self.changed.emit()
            return count
        if count < len(entries):
            self.say(f"{count}개 추가 · 같은 저장 폴더와 화질로 이미 목록에 있는 {len(entries) - count}개는 건너뛰었습니다.")
        self.changed.emit()
        return count

    def shutdown(self):
        """Stop analysis for closing; unfinished rows stay pending/cancelled on disk."""
        self.closing = True
        self.todo.clear()
        if self.task.running:
            self.task.cancel()


class IntakeDialog(QDialog):
    """The step between adding links and downloading: check each video, pick its quality, download.

    Not modal, so the download list stays usable; links added meanwhile join this window.
    `take(ids)` moves ready entries to the download list, which starts them at once.
    """

    def __init__(self, controller, take, parent=None):
        super().__init__(parent)
        self.controller, self._take = controller, take
        self.setWindowTitle("링크 분석 · 화질 선택")
        self.setModal(False)
        self.setMinimumSize(560, 320)
        self.resize(780, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("받을 화질을 고르세요")
        title.setObjectName("dialogTitle")
        head.addWidget(title)
        head.addStretch()
        self.counts = QLabel()
        self.counts.setObjectName("muted")
        head.addWidget(self.counts)
        layout.addLayout(head)
        hint = QLabel("영상마다 확인된 화질만 보여 줍니다. 음성만 받으려면 화질 목록 맨 아래의 MP3를 고르세요. "
                      "받기를 누르면 다운로드 목록으로 옮겨 바로 받습니다.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.list = RowList("링크 분석 결과", selectable=False)
        self.list.action.connect(self.row_action)
        self.list.quality_chosen.connect(controller.choose)
        layout.addWidget(self.list, 1)
        self.message = QLabel()
        self.message.setObjectName("notice")
        self.message.setWordWrap(True)
        self.message.hide()
        layout.addWidget(self.message)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.cancel_button = QPushButton("분석 멈춤")
        self.cancel_button.setObjectName("ghost")
        self.cancel_button.setToolTip("지금 분석과 남은 분석을 멈춥니다. 링크는 목록에 남습니다.")
        self.cancel_button.clicked.connect(controller.cancel)
        # One click for many songs: every row switches to MP3 (or back), also rows still being analyzed.
        self.mp3_button = QPushButton("모두 MP3로")
        self.mp3_button.clicked.connect(lambda: controller.choose_all(not controller.all_mp3()))
        buttons.addWidget(self.mp3_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        self.close_button = QPushButton("닫기")
        self.close_button.setToolTip("분석 결과와 고른 화질은 남습니다. 메인 화면의 분석 결과 버튼으로 다시 엽니다.")
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.close_button)
        self.admit_button = QPushButton("받기")
        self.admit_button.setObjectName("primary")
        self.admit_button.setMinimumWidth(120)
        self.admit_button.clicked.connect(self.admit_all)
        buttons.addWidget(self.admit_button)
        # Enter must mean "download", never "stop analysis": without an explicit default,
        # QDialog makes the first auto-default button (분석 멈춤) the Enter target.
        self.cancel_button.setAutoDefault(False)
        self.mp3_button.setAutoDefault(False)
        self.close_button.setAutoDefault(False)
        self.admit_button.setDefault(True)
        layout.addLayout(buttons)
        controller.changed.connect(self.refresh)
        controller.message.connect(self.show_message)
        self.refresh()

    def row(self, identity):
        return self.list.row(("entry", identity))

    def present(self):
        self.show_message("")
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def show_message(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def admit_all(self):
        return self.take({e.id for e in self.controller.store.entries if e.status == "ready"})

    def take(self, identities):
        count = self._take(identities)
        if count is not None and not self.controller.store.entries:
            self.close()
        return count

    def row_action(self, kind, identity, name):
        if name == "cancel":
            self.controller.cancel()
        elif name == "retry":
            self.controller.retry({identity})
        elif name == "remove":
            self.controller.remove({identity})
            if not self.controller.store.entries:
                self.close()
        elif name == "admit":
            self.take({identity})

    def refresh(self):
        entries = self.controller.store.entries
        self.list.sync([("entry", e.id) for e in entries])
        busy, active = self.controller.busy, self.controller.active
        for entry in entries:
            self.row(entry.id).update_entry(entry, busy, live=entry.id == active)
        # An "analyzing" row without a live task (its result could not be saved) counts as stopped.
        waiting = sum(e.status == "pending" or (e.status == "analyzing" and e.id == active) for e in entries)
        ready = sum(e.status == "ready" for e in entries)
        failed = len(entries) - waiting - ready
        parts = [f"분석 중 {waiting}" if waiting else "", f"준비됨 {ready}" if ready else "",
                 f"실패·중단 {failed}" if failed else ""]
        self.counts.setText("  ·  ".join(p for p in parts if p))
        self.admit_button.setText(f"준비된 {ready}개 받기" if ready > 1 else "받기")
        self.admit_button.setEnabled(ready > 0)
        self.cancel_button.setVisible(busy)
        undo = self.controller.all_mp3()
        self.mp3_button.setText("모두 영상으로" if undo else "모두 MP3로")
        self.mp3_button.setToolTip("모든 링크를 영상으로 되돌립니다. 고른 화질은 그대로입니다." if undo else
                                   "모든 링크를 음성만 MP3로 받도록 바꿉니다. 분석 중인 링크도 포함합니다.\n"
                                   "음성이 없는 영상은 영상으로 받습니다.")
        self.mp3_button.setEnabled(any(self.controller.can_mp3(e) for e in entries))
