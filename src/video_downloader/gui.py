"""Korean desktop UI; all engine activity is delegated to QueueController."""
import json
from pathlib import Path
import sys

from PySide6.QtCore import QCoreApplication, QEvent, QItemSelectionModel, QLockFile, QSignalBlocker, QSize, QStandardPaths, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QProgressBar, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from . import __version__
from .errors import CorruptState, DownloadFailure, quarantine, redact
from .intake import IntakeStore
from .intake_ui import IntakeDialog
from .queue import QueueController
from .runtime import data_root, fonts_root, icon_path, notices_root
from .support_ui import SupportDialog, UpdateDialog

STATES = {"queued": "대기", "starting": "시작 중", "extracting": "영상 확인 중", "downloading": "다운로드 중",
          "processing": "병합 중", "verifying": "파일 검사 중", "completed": "완료", "failed": "실패",
          "cancelled": "취소됨", "cancelling": "취소 중", "interrupted": "중단됨"}


def offer_quarantine(parent, error):
    """Ask before moving an unreadable state file aside. Returns True when moved."""
    answer = QMessageBox.question(
        parent, "저장 상태를 읽을 수 없습니다",
        error.detail + "\n\n읽을 수 없는 파일을 같은 폴더에 백업 이름으로 옮기고 빈 상태로 시작할까요?"
        "\n다운로드한 영상 파일은 건드리지 않습니다.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
    if answer != QMessageBox.StandardButton.Yes:
        return False
    try:
        quarantine(error.path)
    except OSError as move_error:
        raise DownloadFailure("filesystem", "백업 이름으로 옮기지 못했습니다: " + redact(move_error)) from None
    return True


class MainWindow(QMainWindow):
    def __init__(self, root=None):
        super().__init__()
        self.setWindowTitle("영상 다운로드 · VideoDownloader")
        self.setWindowIcon(QIcon(str(icon_path())))
        self.resize(1120, 800)
        self.setMinimumSize(760, 440)
        self._density = None
        self.root = Path(root) if root else data_root()
        self.controller = QueueController(self.root, self)
        self.closing = False
        self.intake_store = None
        self.intake_dialog = None
        self.preferences = self.root / "preferences.json"
        saved = {}
        if self.preferences.exists():
            try:
                saved = json.loads(self.preferences.read_text(encoding="utf-8"))
                if not isinstance(saved, dict):
                    saved = {}
            except (OSError, ValueError):
                pass
        central = QWidget()
        central.setObjectName("workspace")
        self.setCentralWidget(central)
        layout = self.main_layout = QVBoxLayout(central)
        self.heading_area = QWidget()
        heading_layout = QHBoxLayout(self.heading_area)
        heading_layout.setContentsMargins(0, 0, 0, 0)
        mark = QLabel()
        mark.setObjectName("appMark")
        mark.setPixmap(self.windowIcon().pixmap(QSize(44, 44), self.devicePixelRatioF()))
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(44, 44)
        heading_layout.addWidget(mark)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        heading = QLabel("영상 다운로드")
        heading.setObjectName("heading")
        titles.addWidget(heading)
        self.subtitle = QLabel("링크를 모아 두고, 원하는 폴더에 차례로 저장하세요.")
        self.subtitle.setObjectName("muted")
        titles.addWidget(self.subtitle)
        heading_layout.addLayout(titles)
        heading_layout.addStretch()
        version = QLabel(f"v{__version__}")
        version.setObjectName("version")
        heading_layout.addWidget(version, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.heading_area)

        composer = QFrame()
        composer.setObjectName("card")
        self.composer_layout = QVBoxLayout(composer)
        composer_header = QHBoxLayout()
        self.composer_toggle = QToolButton()
        self.composer_toggle.setText("링크 추가")
        self.composer_toggle.setObjectName("sectionToggle")
        self.composer_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.composer_toggle.setCheckable(True)
        self.composer_toggle.setChecked(True)
        self.composer_toggle.setArrowType(Qt.ArrowType.DownArrow)
        self.composer_toggle.setToolTip("URL 입력과 저장 옵션을 접거나 펼칩니다.")
        composer_header.addWidget(self.composer_toggle)
        composer_header.addStretch()
        self.analysis_button = QPushButton("분석 결과 / 재분석")
        self.analysis_button.clicked.connect(self.show_analysis)
        composer_header.addWidget(self.analysis_button)
        self.add_button = QPushButton("대기열에 추가")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.add_urls)
        composer_header.addWidget(self.add_button)
        self.composer_layout.addLayout(composer_header)
        self.composer_body = QWidget()
        composer_body_layout = QVBoxLayout(self.composer_body)
        composer_body_layout.setContentsMargins(0, 0, 0, 0)
        composer_body_layout.setSpacing(6)
        self.urls = QPlainTextEdit()
        self.urls.setPlaceholderText("영상 링크를 붙여넣으세요.\n여러 링크는 한 줄에 하나씩 입력합니다.")
        self.urls.setAccessibleName("다운로드할 영상 URL")
        composer_body_layout.addWidget(self.urls)
        options = QHBoxLayout()
        options.setSpacing(8)
        options.addWidget(QLabel("저장 폴더"))
        default = str(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)) / "VideoDownloader")
        self.destination = QLineEdit(str(saved.get("output_dir", default)))
        self.destination.setAccessibleName("저장 폴더")
        options.addWidget(self.destination, 1)
        browse = QPushButton("폴더 선택")
        browse.clicked.connect(self.choose_folder)
        options.addWidget(browse)
        composer_body_layout.addLayout(options)
        quality_help = "대기열 추가 시 URL을 분석하고 영상별 화질을 선택합니다. 실패한 URL은 ‘분석 결과 / 재분석’에 남습니다."
        self.note = QLabel(quality_help)
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        composer_body_layout.addWidget(self.note)
        self.composer_layout.addWidget(self.composer_body)
        layout.addWidget(composer)

        queue_card = QFrame()
        queue_card.setObjectName("card")
        self.queue_layout = QVBoxLayout(queue_card)
        queue_heading = QHBoxLayout()
        queue_title = QLabel("다운로드 목록")
        queue_title.setObjectName("sectionTitle")
        queue_heading.addWidget(queue_title)
        self.summary = QLabel()
        self.summary.setObjectName("summary")
        queue_heading.addWidget(self.summary)
        queue_heading.addStretch()
        self.activity = QLabel()
        self.activity.setObjectName("activity")
        queue_heading.addWidget(self.activity)
        self.queue_layout.addLayout(queue_heading)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.start_button = QPushButton("다운로드 시작")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.controller.start)
        actions.addWidget(self.start_button)
        self.pause_button = QPushButton("현재 항목 후 멈춤")
        self.pause_button.clicked.connect(self.controller.pause)
        actions.addWidget(self.pause_button)
        actions.addStretch()
        self.cancel_button = QPushButton("선택 취소")
        self.cancel_button.clicked.connect(lambda: self.controller.cancel(self.selected_ids()))
        actions.addWidget(self.cancel_button)
        self.retry_button = QPushButton("선택 재시도 / 이어받기")
        self.retry_button.clicked.connect(lambda: self.controller.retry(self.selected_ids()))
        actions.addWidget(self.retry_button)
        self.queue_layout.addLayout(actions)
        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("다운로드 대기열")
        self.table.setHorizontalHeaderLabels(["영상 / 사이트", "상태", "진행률", "속도", "화질", "결과 / 안내"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(132)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(60)
        for column, width in [(0, 210), (1, 85), (2, 125), (3, 90), (4, 90)]:
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.queue_layout.addWidget(self.table, 1)
        self.empty_state = QLabel("아직 추가한 영상이 없습니다.\n위에 링크를 붙여넣고 대기열에 추가해 보세요.", self.table.viewport())
        self.empty_state.setObjectName("emptyState")
        self.empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_state.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.table.viewport().installEventFilter(self)
        utilities = QHBoxLayout()
        utilities.setSpacing(8)
        self.clear_completed_button = QPushButton("완료 항목 정리")
        self.clear_completed_button.setToolTip("완료된 항목만 목록에서 지웁니다. 다운로드한 영상 파일은 유지합니다.")
        self.clear_completed_button.clicked.connect(self.clear_completed)
        utilities.addWidget(self.clear_completed_button)
        self.remove_selected_button = QPushButton("선택 항목 삭제")
        self.remove_selected_button.setToolTip("선택한 항목을 목록에서만 지웁니다. 영상·부분 파일은 유지하며 진행 중인 항목은 제외합니다.")
        self.remove_selected_button.clicked.connect(self.remove_selected)
        utilities.addWidget(self.remove_selected_button)
        self.table.itemSelectionChanged.connect(self.update_selection_actions)
        utilities.addStretch()
        open_button = QPushButton("저장 폴더 열기")
        open_button.clicked.connect(self.open_folder)
        utilities.addWidget(open_button)
        self.details_toggle = QToolButton()
        self.details_toggle.setText("상세 정보")
        self.details_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.details_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.details_toggle.setCheckable(True)
        utilities.addWidget(self.details_toggle)
        self.queue_layout.addLayout(utilities)
        self.details = QPlainTextEdit()
        self.details.setObjectName("details")
        self.details.setReadOnly(True)
        self.details.setAccessibleName("선택한 영상의 상세 정보")
        self.details.setPlaceholderText("항목을 선택하면 실패 사유와 저장 결과를 확인할 수 있습니다.")
        self.details.setFixedHeight(84)
        self.details.hide()
        self.queue_layout.addWidget(self.details)
        layout.addWidget(queue_card, 1)
        self.composer_toggle.toggled.connect(self.toggle_composer)
        self.details_toggle.toggled.connect(self.toggle_details)
        self.statusBar().setSizeGripEnabled(False)
        self.about_button = QToolButton()
        self.about_button.setText("앱 정보 · 라이선스")
        self.about_button.clicked.connect(self.show_about)
        self.support_button = QToolButton()
        self.support_button.setText("문제 해결")
        self.support_button.clicked.connect(self.show_support)
        self.statusBar().addPermanentWidget(self.support_button)
        self.update_button = QToolButton()
        self.update_button.setText("업데이트 확인")
        self.update_button.clicked.connect(self.show_updates)
        self.statusBar().addPermanentWidget(self.update_button)
        self.statusBar().addPermanentWidget(self.about_button)
        self.statusBar().showMessage("완료 파일과 부분 파일은 보존됩니다. 로그인·DRM·재생목록은 지원하지 않습니다.")
        self.controller.changed.connect(self.refresh)
        self.controller.problem.connect(self.statusBar().showMessage)
        screen = self.screen().availableGeometry()
        self.resize(min(1120, screen.width() - 32), min(800, screen.height() - 48))
        self._update_density()
        self.refresh()
        self.urls.setFocus()

    def show_support(self):
        selected = self.selected_ids()
        job = next((job for job in self.controller.jobs if job.id in selected), None)
        if job is None:
            return
        dialog = SupportDialog(job, self)
        dialog.exec()
        dialog.deleteLater()

    def show_updates(self):
        dialog = UpdateDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def show_about(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("앱 정보 · 라이선스")
        dialog.resize(640, 480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"VideoDownloader {__version__}\n한국어 영상 다운로드 · Windows x64"))
        description = QLabel("Copyright (C) 2026 Mackeabit. GNU GPL 3.0 이상(GPL-3.0-or-later)으로 배포하는 자유 소프트웨어이며, "
                             "법이 허용하는 범위에서 어떠한 보증도 없습니다.\n"
                             "소스: https://github.com/Mackeabit/VideoDownloader\n"
                             "포함된 외부 구성요소에는 각자의 라이선스가 적용됩니다. 대응 소스는 같은 릴리스에서 받을 수 있습니다.")
        description.setWordWrap(True)
        layout.addWidget(description)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setAccessibleName("라이선스 고지")
        root = notices_root()
        paths = [root / "LICENSE", root / "THIRD_PARTY_NOTICES.md"]
        if not getattr(sys, "frozen", False):
            paths[1] = root / "docs/THIRD_PARTY_NOTICES.md"
        contents = []
        for path in paths:
            try:
                contents.append(path.read_text(encoding="utf-8"))
            except OSError:
                contents.append(f"{path.name}: 고지 파일을 찾을 수 없습니다. 배포 ZIP 전체를 다시 풀어 주세요.")
        text.setPlainText("\n\n".join(contents))
        layout.addWidget(text, 1)
        buttons = QHBoxLayout()
        licenses = QPushButton("고지 파일 폴더 열기")
        licenses.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(root))))
        buttons.addWidget(licenses)
        buttons.addStretch()
        close = QPushButton("닫기")
        close.clicked.connect(dialog.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()

    def toggle_composer(self, expanded):
        if expanded and self.height() < 700:
            self.details_toggle.setChecked(False)
        self.composer_body.setVisible(expanded)
        self.composer_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

    def toggle_details(self, expanded):
        if expanded and self.height() < 700:
            self.composer_toggle.setChecked(False)
        self.details.setVisible(expanded)
        self.details_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

    def _update_density(self):
        density = (self.height() < 700, self.height() < 560, self.width() < 900)
        if density == self._density:
            return
        self._density = density
        compact, short, narrow = density
        margin = 8 if compact else 22
        self.main_layout.setContentsMargins(margin, margin, margin, margin)
        self.main_layout.setSpacing(6 if compact else 16)
        for layout in (self.composer_layout, self.queue_layout):
            padding = 8 if compact else 16
            layout.setContentsMargins(padding, padding, padding, padding)
            layout.setSpacing(6 if compact else 12)
        self.heading_area.setVisible(not short)
        self.subtitle.setVisible(not compact)
        self.note.setVisible(not compact)
        self.urls.setFixedHeight(48 if compact else 80)
        self.table.setColumnHidden(3, narrow)
        if compact and self.details_toggle.isChecked():
            self.composer_toggle.setChecked(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "details_toggle"):
            self._update_density()

    def eventFilter(self, watched, event):
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self.empty_state.setGeometry(self.table.viewport().rect())
        return super().eventFilter(watched, event)

    def selected_ids(self):
        return {index.data(Qt.ItemDataRole.UserRole) for index in self.table.selectionModel().selectedRows()}

    def clear_completed(self):
        count = self.controller.clear_completed()
        if count is not None:
            self.statusBar().showMessage(f"완료된 {count}개 항목을 목록에서 정리했습니다. 영상 파일은 그대로 유지됩니다.", 8000)

    def update_selection_actions(self):
        ids = self.selected_ids()
        self.remove_selected_button.setEnabled(any(j.id in ids and j is not self.controller.active for j in self.controller.jobs))

    def remove_selected(self):
        ids = self.selected_ids()
        active = self.controller.active
        skipped_active = active is not None and active.id in ids
        count = self.controller.remove_selected(ids)
        if count is not None:
            message = f"선택한 {count}개 항목을 목록에서 삭제했습니다. 영상·부분 파일은 그대로 유지됩니다."
            if skipped_active:
                message += " 진행 중인 항목은 남겨 두었습니다."
            self.statusBar().showMessage(message, 8000)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.destination.text())
        if folder:
            self.destination.setText(folder)

    def add_urls(self):
        urls = [line.strip() for line in self.urls.toPlainText().splitlines() if line.strip()]
        if not urls:
            self.show_analysis()
            return
        try:
            if not self.destination.text().strip():
                raise DownloadFailure("input", "저장 폴더를 선택해 주세요.")
            store = self._analysis_store()
            store.append(urls, str(Path(self.destination.text().strip()).expanduser().resolve()))
        except (DownloadFailure, OSError) as error:
            QMessageBox.warning(self, "입력을 확인해 주세요", redact(error))
            return
        self.urls.clear()
        self.show_analysis()

    def _analysis_store(self):
        if self.intake_store is None:
            try:
                self.intake_store = IntakeStore(self.root / "analysis.json")
            except CorruptState as error:
                if not offer_quarantine(self, error):
                    raise
                self.intake_store = IntakeStore(self.root / "analysis.json")
        return self.intake_store

    def show_analysis(self):
        try:
            store = self._analysis_store()
        except DownloadFailure as error:
            QMessageBox.warning(self, "분석 결과 확인 실패", error.detail)
            return
        if not store.entries:
            self.statusBar().showMessage("추가할 영상 URL을 입력하세요. 저장된 분석 결과가 없습니다.", 5000)
            return
        if self.intake_dialog is None:
            dialog = self.intake_dialog = IntakeDialog(store, self.commit_candidates, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.finished.connect(lambda _: setattr(self, "intake_dialog", None))
        self.intake_dialog.show()
        self.intake_dialog.raise_()
        self.intake_dialog.activateWindow()
        QTimer.singleShot(0, self.intake_dialog.analyze_pending)

    def commit_candidates(self, entries):
        count = self.controller.add_batch([(e.url, {"output_dir": e.output_dir, "max_height": e.max_height}) for e in entries])
        if count is None:
            return None
        options = {"output_dir": self.destination.text().strip()}
        try:
            self.preferences.write_text(json.dumps(options, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            self.statusBar().showMessage(f"{count}개 추가됨 · 기본 설정 저장 실패: {redact(error)}")
            return count
        self.statusBar().showMessage(f"{count}개 추가됨 · 같은 저장 폴더와 화질의 중복 항목은 건너뜁니다.", 8000)
        return count

    def refresh(self):
        jobs = self.controller.jobs
        selected = self.selected_ids()
        blocker = QSignalBlocker(self.table)
        self.table.clearSelection()
        self.table.setRowCount(len(jobs))
        self.empty_state.setVisible(not jobs)
        self.empty_state.setGeometry(self.table.viewport().rect())
        for row, job in enumerate(jobs):
            quality = f"{job.media['width']}×{job.media['height']}" if job.media else (f"≤{job.settings['max_height']}p" if job.settings.get("max_height") else "최고")
            from urllib.parse import urlsplit
            values = [job.title or urlsplit(job.url).hostname, STATES.get(job.state, job.state), "", f"{job.speed / 1048576:.1f} MB/s" if job.speed else "—", quality, job.detail]
            for column, value in enumerate(values):
                if column == 2:
                    bar = self.table.cellWidget(row, column)
                    if bar is None:
                        bar = QProgressBar()
                        bar.setRange(0, 100)
                        self.table.setCellWidget(row, column, bar)
                    bar.setValue(int(job.progress))
                    continue
                item = self.table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row, column, item)
                item.setText(value or "")
                item.setToolTip(value or "")
                if column in {1, 3, 4}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 1:
                    color = {"completed": "#6ee7be", "failed": "#ff9d9d", "cancelled": "#a6b4c6",
                             "interrupted": "#f0c674", "queued": "#b2c1d4"}.get(job.state, "#87baff")
                    item.setForeground(QColor(color))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, job.id)
            if job.id in selected:
                self.table.selectionModel().select(self.table.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        del blocker
        counts = {state: sum(j.state == state for j in jobs) for state in ("completed", "failed", "queued")}
        self.activity.setText("● 다운로드 중" if self.controller.active else "● 준비됨")
        self.summary.setText(f"전체 {len(jobs)}  ·  대기 {counts['queued']}  ·  완료 {counts['completed']}  ·  실패 {counts['failed']}")
        self.start_button.setEnabled(not self.controller.running and bool(counts["queued"]))
        self.pause_button.setEnabled(self.controller.running)
        self.clear_completed_button.setEnabled(any(j.state == "completed" and j is not self.controller.active for j in jobs))
        self.update_selection_actions()
        self.show_detail()
        if self.closing and self.controller.active is None:
            QTimer.singleShot(0, self.close)

    def show_detail(self):
        ids = self.selected_ids()
        jobs = self.controller.jobs
        self.cancel_button.setEnabled(any(j.id in ids and (j.state == "queued" or j is self.controller.active) for j in jobs))
        self.retry_button.setEnabled(any(j.id in ids and j.state in {"failed", "cancelled", "interrupted"} and j is not self.controller.active for j in jobs))
        job = next((j for j in self.controller.jobs if j.id in ids), None)
        self.support_button.setEnabled(job is not None and job.state in {"failed", "cancelled", "interrupted"})
        if job:
            info = f"{job.title or '영상'} · {STATES.get(job.state, job.state)}\n{job.detail}"
            if job.speed:
                info += f"\n다운로드 속도 · {job.speed / 1048576:.1f} MB/s"
            if job.media:
                info += f"\n{job.media['duration']:.1f}초 · {job.media['size'] / 1048576:.1f} MiB · {job.media['container']} · " + ("영상·음성 포함" if job.media.get("audio", True) else "음성 없는 영상")
            info += "\n" + (job.path or job.settings["output_dir"])
            if self.details.toPlainText() != info:
                self.details.setPlainText(info)
        else:
            self.details.clear()

    def open_folder(self):
        ids = self.selected_ids()
        job = next((j for j in self.controller.jobs if j.id in ids), None)
        path = Path(job.path).parent if job and job.path else Path(job.settings["output_dir"] if job else self.destination.text())
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def closeEvent(self, event):
        if self.intake_dialog is not None and self.intake_dialog.task.running:
            self.intake_dialog.reject()
            self.closing = True
            QTimer.singleShot(100, self.close)
            event.ignore()
            return
        if self.intake_dialog is not None:
            self.intake_dialog.reject()
        self.controller.pause()
        if self.controller.active:
            self.closing = True
            self.controller.cancel({self.controller.active.id})
            self.statusBar().showMessage("작업을 취소한 뒤 닫습니다. 부분 파일은 보존합니다.")
            event.ignore()
        else:
            self.controller.save()
            event.accept()


def style(app):
    app.setStyle("Fusion")
    for name in ("Pretendard-Regular.otf", "Pretendard-SemiBold.otf"):
        font_id = QFontDatabase.addApplicationFont(str(fonts_root() / name))
        if font_id < 0 or "Pretendard" not in QFontDatabase.applicationFontFamilies(font_id):
            raise RuntimeError("포함된 글꼴을 불러오지 못했습니다. ZIP 전체를 다시 풀어 주세요.")
    app.setFont(QFont("Pretendard", 10))
    palette = app.palette()
    for role, color in {
        QPalette.ColorRole.Window: "#151f2e", QPalette.ColorRole.WindowText: "#e6edf7",
        QPalette.ColorRole.Base: "#101a29", QPalette.ColorRole.Text: "#e6edf7",
        QPalette.ColorRole.Button: "#233249", QPalette.ColorRole.ButtonText: "#e6edf7",
        QPalette.ColorRole.Highlight: "#315e8c", QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.PlaceholderText: "#91a3bd",
    }.items():
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet("""
        QWidget { color: #e6edf7; }
        QMainWindow, QWidget#workspace, QMessageBox { background: #0d1420; }
        QFrame#card { background: #151f2e; border: 1px solid #2a384b; border-radius: 12px; }
        QLabel { background: transparent; }
        QLabel#heading { font-size: 25px; font-weight: 600; }
        QLabel#appMark { background: transparent; }
        QLabel#version { color: #a6b8d0; background: #192638; border: 1px solid #2d4058; border-radius: 10px; padding: 4px 10px; }
        QLabel#muted, QLabel#summary { color: #9eafc6; font-size: 12px; }
        QLabel#sectionTitle { color: #edf3fc; font-size: 14px; font-weight: 600; }
        QLabel#activity { background: #18382f; color: #8de2bc; border-radius: 8px; padding: 3px 8px; font-size: 11px; }
        QLabel#emptyState { color: #9eafc6; background: transparent; font-size: 14px; }
        QPlainTextEdit, QLineEdit, QComboBox { background: #101a29; border: 1px solid #35465e; border-radius: 7px; padding: 6px; selection-background-color: #315e8c; }
        QPlainTextEdit:focus, QLineEdit:focus, QComboBox:focus { border-color: #79b5ff; }
        QComboBox { padding-right: 24px; }
        QComboBox QAbstractItemView { background: #192638; selection-background-color: #315e8c; }
        QPlainTextEdit#details { background: #101a29; color: #bccce0; font-size: 12px; }
        QPushButton { background: #233249; border: 1px solid #3a4e68; border-radius: 7px; padding: 6px 10px; min-height: 18px; }
        QPushButton:hover { background: #304562; border-color: #6884a7; }
        QPushButton:pressed { background: #17273d; }
        QPushButton:focus, QToolButton:focus { border-color: #91c5ff; }
        QPushButton:disabled { color: #7d90aa; background: #192536; border-color: #2a3a50; }
        QPushButton#primary { background: #397dd0; border-color: #629beb; color: white; font-weight: 600; }
        QPushButton#primary:hover { background: #488ee1; }
        QPushButton#primary:pressed { background: #2b66ae; }
        QPushButton#primary:disabled { background: #203855; border-color: #304c6c; color: #8299b6; }
        QToolButton { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px; color: #b5c8e1; }
        QToolButton:hover { background: #253750; }
        QToolButton#sectionToggle { color: #edf3fc; font-size: 14px; font-weight: 600; }
        QTableWidget { background: #121c2a; alternate-background-color: #182435; border: 1px solid #2d3d53; border-radius: 7px; selection-background-color: #294970; selection-color: #ffffff; }
        QTableWidget::item { padding: 0 6px; border-bottom: 1px solid #223146; }
        QTableWidget::item:selected { background: #294970; }
        QHeaderView { background: #1d2b40; }
        QHeaderView::section { background: #1d2b40; color: #b6c7de; border: none; padding: 6px; font-size: 12px; }
        QProgressBar { border: 1px solid #344961; background: #24364e; color: #eef5ff; border-radius: 5px; text-align: center; margin: 11px 8px; font-size: 11px; }
        QProgressBar::chunk { background: #347dbe; border-radius: 4px; }
        QStatusBar { background: #0d1420; color: #9eafc6; font-size: 11px; padding: 2px 8px; }
        QStatusBar::item { border: none; }
        QScrollBar:vertical { background: #121c2a; width: 12px; margin: 0; }
        QScrollBar:horizontal { background: #121c2a; height: 12px; margin: 0; }
        QScrollBar::handle { background: #435773; border: 3px solid #121c2a; border-radius: 5px; min-width: 24px; min-height: 24px; }
        QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
        QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
        QToolTip { background: #233249; color: #eef5ff; border: 1px solid #597495; padding: 5px; }
    """)


def main():
    app = QApplication(sys.argv[:1])
    app.setApplicationName("VideoDownloader")
    app.setWindowIcon(QIcon(str(icon_path())))
    app.setOrganizationName("PersonalTools")
    style(app)
    if len(sys.argv) == 3 and sys.argv[1] == "--verify-package":
        from .verification import run
        return run(app, Path(sys.argv[2]))
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(root / "application.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "이미 실행 중", "영상 다운로드 앱이 이미 실행 중입니다.")
        return 0
    window = None
    for _ in range(3):
        try:
            window = MainWindow(root)
            break
        except CorruptState as error:
            try:
                if not offer_quarantine(None, error):
                    return 1
            except DownloadFailure as move_error:
                QMessageBox.critical(None, "시작 실패", move_error.detail)
                return 1
        except (OSError, DownloadFailure) as error:
            QMessageBox.critical(None, "시작 실패", redact(error))
            return 1
    if window is None:
        return 1
    window.show()
    try:
        return app.exec()
    finally:
        # Destroy widgets/callbacks while QApplication is still alive. Relying
        # on interpreter finalization can leave Qt callbacks pointing at freed
        # objects in the windowed executable during an ordinary window close.
        window.controller.timer.stop()
        if window.controller.group:
            window.controller.group.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        lock.unlock()
