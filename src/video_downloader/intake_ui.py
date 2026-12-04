"""Asynchronous per-URL analysis, quality choice and durable failed rows."""
from PySide6.QtCore import QItemSelectionModel, QTimer, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .background import PROBE_TIMEOUT_MS, SupportTask
from .config import validate_url
from .errors import DownloadFailure
from .intake import analysis_failure


STATUS = {"pending": "분석 대기", "analyzing": "분석 중", "ready": "추가 가능",
          "failed": "분석 실패", "cancelled": "분석 중단"}


class IntakeDialog(QDialog):
    committed = Signal(int)

    def __init__(self, store, admit, parent=None, task=None):
        super().__init__(parent)
        self.store, self.admit = store, admit
        self.task = task if task is not None else SupportTask(self)
        self.active = None
        self.todo = []
        self.pending_done = None
        self.rendering = False
        self.setWindowTitle("URL 분석 · 다운로드 화질 선택")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        screen = self.screen().availableGeometry()
        self.resize(min(980, screen.width() - 32), min(520, screen.height() - 48))
        self.setMinimumSize(700, 360)
        layout = QVBoxLayout(self)
        explanation = QLabel("확인된 화질 중에서 선택하세요. 해상도 정보가 없으면 원본으로 받습니다.\n"
                             "분석 실패 URL과 사유는 닫거나 앱을 다시 실행해도 남습니다. 실제 저장 성공은 다운로드할 때 확인합니다.")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.table = QTableWidget(0, 5)
        self.table.setAccessibleName("URL 분석 결과와 화질 선택")
        self.table.setHorizontalHeaderLabels(["추가", "영상 / URL", "분석 결과", "다운로드 화질", "사유 / 안내"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 250)
        self.table.setColumnWidth(2, 95)
        self.table.setColumnWidth(3, 180)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.itemChanged.connect(self.check_changed)
        layout.addWidget(self.table, 1)
        self.detail = QLabel("행을 선택하면 전체 사유를 확인할 수 있습니다.")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setAccessibleName("선택한 URL의 전체 분석 사유")
        self.table.itemSelectionChanged.connect(self.show_reason)
        layout.addWidget(self.detail)
        self.message = QLabel("추가할 항목을 선택하세요.")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        self.retry_button = QPushButton("선택 재분석")
        self.retry_button.clicked.connect(self.retry_selected)
        actions.addWidget(self.retry_button)
        self.cancel_button = QPushButton("분석 취소")
        self.cancel_button.clicked.connect(self.cancel_analysis)
        actions.addWidget(self.cancel_button)
        self.remove_button = QPushButton("선택 결과 삭제")
        self.remove_button.clicked.connect(self.remove_selected)
        actions.addWidget(self.remove_button)
        actions.addStretch()
        self.add_button = QPushButton("선택 항목 대기열에 추가")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.add_selected)
        actions.addWidget(self.add_button)
        close = QPushButton("닫기")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.task.finished.connect(self.completed)
        self.refresh()

    def report(self, error):
        self.message.setText(error.detail if isinstance(error, DownloadFailure) else str(error))

    def selected_ids(self):
        return {self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)
                for index in self.table.selectionModel().selectedRows()}

    def refresh(self):
        selected = self.selected_ids() if self.table.rowCount() else set()
        self.rendering = True
        self.table.setRowCount(len(self.store.entries))
        for row, entry in enumerate(self.store.entries):
            check = QTableWidgetItem()
            check.setData(Qt.ItemDataRole.UserRole, entry.id)
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable |
                           (Qt.ItemFlag.ItemIsUserCheckable if entry.status == "ready" else Qt.ItemFlag(0)))
            check.setCheckState(Qt.CheckState.Checked if entry.status == "ready" and entry.checked else Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, check)
            values = [entry.title + "\n" + entry.url if entry.title else entry.url,
                      STATUS[entry.status], "", entry.reason]
            for column, text in enumerate(values, 1):
                item = QTableWidgetItem(text)
                item.setToolTip(text + "\n저장 폴더: " + entry.output_dir)
                self.table.setItem(row, column, item)
            self.table.removeCellWidget(row, 3)
            if entry.status == "ready":
                quality = QComboBox()
                quality.setAccessibleName("영상별 다운로드 화질")
                quality.addItem("최고 화질 (원본)" if entry.heights else "원본 (해상도 정보 없음)", None)
                for height in sorted(set(entry.heights), reverse=True):
                    quality.addItem(f"{height}p 이하", height)
                quality.setCurrentIndex(max(0, quality.findData(entry.max_height)))
                quality.currentIndexChanged.connect(lambda _, identity=entry.id, box=quality: self.choose(identity, box.currentData()))
                self.table.setCellWidget(row, 3, quality)
            self.table.setRowHeight(row, 64)
            if entry.id in selected:
                self.table.selectionModel().select(self.table.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.rendering = False
        if not selected and self.store.entries:
            row = next((i for i, e in enumerate(self.store.entries) if e.status == "failed"), 0)
            self.table.selectRow(row)
        self.show_reason()
        busy = self.task.running or bool(self.todo)
        self.retry_button.setEnabled(not busy)
        self.remove_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.add_button.setEnabled(not busy and any(e.status == "ready" and e.checked for e in self.store.entries))

    def show_reason(self):
        if self.rendering:
            return
        identities = self.selected_ids()
        entry = next((e for e in self.store.entries if e.id in identities), None)
        self.detail.setText(f"{STATUS[entry.status]} · {entry.reason}" if entry else "행을 선택하면 전체 사유를 확인할 수 있습니다.")

    def check_changed(self, item):
        if self.rendering or item.column() != 0:
            return
        try:
            self.store.update(item.data(Qt.ItemDataRole.UserRole), checked=item.checkState() == Qt.CheckState.Checked)
        except DownloadFailure as error:
            self.report(error)
        self.refresh()

    def choose(self, identity, height):
        try:
            self.store.update(identity, max_height=height)
        except DownloadFailure as error:
            self.report(error)
            self.refresh()

    def analyze_pending(self):
        self.begin({e.id for e in self.store.entries if e.status == "pending"})

    def retry_selected(self):
        identities = self.selected_ids()
        if not identities:
            self.message.setText("재분석할 행을 선택하세요. 실패한 URL도 선택할 수 있습니다.")
            return
        self.begin(identities)

    def begin(self, identities):
        if self.task.running or self.todo or self.pending_done is not None:
            return
        self.todo = [e.id for e in self.store.entries if e.id in identities]
        self._next()

    def _next(self):
        if self.pending_done is not None or self.task.running:
            return
        while self.todo:
            identity = self.todo.pop(0)
            entry = next((e for e in self.store.entries if e.id == identity), None)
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
            self.refresh()
            self.task.start({"mode": "analyze", "url": entry.url}, timeout_ms=PROBE_TIMEOUT_MS)
            self.refresh()
            return
        self.refresh()

    def completed(self, result):
        identity, self.active = self.active, None
        if identity:
            try:
                if result.get("status") == "found":
                    heights = sorted({h for h in result.get("heights", []) if type(h) is int and 0 < h <= 16384})
                    previous = next(e for e in self.store.entries if e.id == identity)
                    self.store.update(identity, status="ready", title=str(result.get("title") or "영상")[:160],
                        reason="확인된 화질 중 선택하세요." if heights else "해상도를 미리 확인할 수 없습니다. 원본으로 받고 저장 후 검사합니다.",
                        heights=heights, max_height=previous.max_height if previous.max_height in heights else None)
                else:
                    status, reason = analysis_failure(result)
                    self.store.update(identity, status=status, reason=reason)
            except DownloadFailure as error:
                self.todo.clear()
                self.report(error)
        self.refresh()
        if self.pending_done is not None:
            super().done(self.pending_done)
        elif self.todo:
            QTimer.singleShot(0, self._next)

    def cancel_analysis(self):
        self.todo.clear()
        if self.task.running:
            self.task.cancel()
        self.refresh()

    def remove_selected(self):
        try:
            self.store.remove(self.selected_ids())
        except DownloadFailure as error:
            self.report(error)
        self.refresh()

    def add_selected(self):
        if self.task.running or self.todo:
            return
        entries = [e for e in self.store.entries if e.status == "ready" and e.checked]
        if not entries:
            return
        try:
            count = self.admit(entries)
            if count is None:
                self.message.setText("대기열을 저장하지 못했습니다. 분석 결과와 화질 선택은 유지됩니다. 다시 추가해 주세요.")
                return
        except DownloadFailure as error:
            self.report(error)
            return
        self.committed.emit(count)
        try:
            self.store.remove({e.id for e in entries})
        except DownloadFailure as error:
            self.message.setText(f"대기열에 {count}개 반영됐지만 분석 목록 정리에 실패했습니다. "
                                 "같은 화질로 다시 추가해도 중복 다운로드는 만들지 않습니다. " + error.detail)
            return
        self.message.setText(f"{count}개 추가됨 · 실패한 URL은 남아 있습니다. 중복 작업은 다시 추가하지 않습니다.")
        self.refresh()
        if not self.store.entries:
            self.accept()

    def done(self, value):
        self.todo.clear()
        self.pending_done = value
        if self.task.running:
            self.task.cancel()
        else:
            super().done(value)

    def closeEvent(self, event):
        if self.task.running:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
