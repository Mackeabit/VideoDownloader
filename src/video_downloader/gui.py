"""Korean desktop UI; downloads go through QueueController, link analysis through IntakeController."""
import json
from pathlib import Path
import sys

from PySide6.QtCore import QCoreApplication, QEvent, QLockFile, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QFontDatabase, QIcon, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu,
    QMessageBox, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout, QWidget)

from . import __version__, theme
from .errors import CorruptState, DownloadFailure, quarantine, redact
from .intake import IntakeStore, UnreadableInbox, download_options
from .intake_ui import IntakeController, IntakeDialog
from .queue import QueueController
from .rows import JOB_STATES, ROW_HEIGHT, FolderPicker, RowList, UrlEdit, default_folder, duration_text, size_text
from .runtime import data_root, fonts_root, icon_path, notices_root
from .support_ui import SupportDialog, UpdateDialog

STATES = JOB_STATES
RETRYABLE = {"failed", "cancelled", "interrupted"}
FILTERS = [("all", "전체"), ("active", "진행 중"), ("done", "완료"), ("problem", "실패·중단")]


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


def describe(job):
    """Full text for one job (details dialog and tests)."""
    info = f"{job.title or '영상'} · {STATES.get(job.state, job.state)}\n{job.detail}"
    if job.settings.get("audio_format") == "mp3" and not job.media:
        info += "\n받을 형식 · MP3 (음성만)"
    if job.speed:
        info += f"\n다운로드 속도 · {job.speed / 1048576:.1f} MB/s"
    if job.media and job.media.get("container") == "mp3":
        info += f"\nMP3 (음성만) · {duration_text(job.media.get('duration'))} · {size_text(job.media.get('size'))}"
    elif job.media:
        info += (f"\n{job.media.get('width')}×{job.media.get('height')} · {duration_text(job.media.get('duration'))} · "
                 f"{size_text(job.media.get('size'))} · {job.media.get('container')} · "
                 + ("영상·음성 포함" if job.media.get("audio", True) else "음성 없는 영상"))
    info += "\n" + (job.path or job.settings.get("output_dir", "")) + "\n" + job.url
    return info


def category(state):
    if state == "completed":
        return "done"
    return "problem" if state in RETRYABLE else "active"


class MainWindow(QMainWindow):
    def __init__(self, root=None):
        super().__init__()
        self.setWindowTitle("영상 다운로드 · VideoDownloader")
        self.setWindowIcon(QIcon(str(icon_path())))
        self.setMinimumSize(760, 440)
        self.setAcceptDrops(True)
        self.root = Path(root) if root else data_root()
        self.closing = False
        # Verification drives admission without launching download workers.
        self.start_after_admission = True
        self.paused_by_user = False
        self.filter = "all"
        self.preferences = self.root / "preferences.json"
        saved = self._load_preferences()
        self.controller = QueueController(self.root, self)
        try:
            self.intake_store = IntakeStore(self.root / "analysis.json")
        except CorruptState as error:
            # The download list does not depend on the analysis list; ask about the file on first use.
            self.intake_store = UnreadableInbox(error)
        self.intake = IntakeController(self.intake_store, self.commit_candidates, self)

        central = QWidget()
        central.setObjectName("workspace")
        self.setCentralWidget(central)
        layout = self.main_layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 12, 20, 6)
        layout.setSpacing(12)

        # The window title bar already shows the app icon and name; this row only carries app actions.
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addStretch()
        version = QLabel(f"v{__version__}")
        version.setObjectName("version")
        top.addWidget(version)
        top.addSpacing(6)
        self.update_button = QPushButton("업데이트 확인")
        self.update_button.setObjectName("ghost")
        self.update_button.clicked.connect(self.show_updates)
        top.addWidget(self.update_button)
        self.about_button = QPushButton("정보")
        self.about_button.setObjectName("ghost")
        self.about_button.setToolTip("앱 정보와 라이선스")
        self.about_button.clicked.connect(self.show_about)
        top.addWidget(self.about_button)
        layout.addLayout(top)

        panel = QFrame()
        panel.setObjectName("addPanel")
        panel_layout = self.panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 12, 14, 12)
        panel_layout.setSpacing(10)
        entry_row = QHBoxLayout()
        entry_row.setSpacing(8)
        self.urls = UrlEdit()
        self.urls.setPlaceholderText("영상 페이지 링크를 붙여넣고 Enter · 여러 개는 줄마다 하나씩 (Shift+Enter)")
        self.urls.setAccessibleName("다운로드할 영상 URL")
        self.urls.submitted.connect(self.add_urls)
        entry_row.addWidget(self.urls, 1)
        self.add_button = QPushButton("추가")
        self.add_button.setObjectName("primary")
        self.add_button.setMinimumWidth(84)
        self.add_button.setToolTip("링크를 분석하고 화질을 고르는 창을 엽니다 (Enter)")
        self.add_button.clicked.connect(self.add_urls)
        entry_row.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignTop)
        panel_layout.addLayout(entry_row)
        options = QHBoxLayout()
        options.setSpacing(8)
        self.destination = FolderPicker(saved.get("output_dir") or default_folder())
        self.destination.changed.connect(lambda _: self.save_preferences())
        options.addWidget(self.destination)
        options.addStretch()
        panel_layout.addLayout(options)
        layout.addWidget(panel)

        header = QHBoxLayout()
        header.setSpacing(4)
        self.tabs = {}
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        for key, _ in FILTERS:
            tab = QToolButton()
            tab.setObjectName("tab")
            tab.setCheckable(True)
            tab.setChecked(key == "all")
            tab.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self.tab_group.addButton(tab)
            self.tabs[key] = tab
            header.addWidget(tab)
        header.addStretch()
        self.review_button = QPushButton()
        self.review_button.setToolTip("링크 분석 결과와 화질 선택 창을 엽니다.")
        self.review_button.clicked.connect(self.show_intake)
        header.addWidget(self.review_button)
        self.start_button = QPushButton("다운로드 시작")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.start_downloads)
        header.addWidget(self.start_button)
        self.pause_button = QPushButton("이번 영상 후 멈춤")
        self.pause_button.setToolTip("지금 받는 영상을 마친 뒤 멈춥니다.")
        self.pause_button.clicked.connect(self.pause_downloads)
        header.addWidget(self.pause_button)
        layout.addLayout(header)

        self.list = RowList("다운로드 목록")
        self.list.action.connect(self.row_action)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.show_menu)
        self.list.itemSelectionChanged.connect(self.update_selection_actions)
        self.list.itemDoubleClicked.connect(self.activate)
        layout.addWidget(self.list, 1)
        self.empty_state = QWidget(self.list.viewport())
        self.empty_state.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        empty = QVBoxLayout(self.empty_state)
        empty.setSpacing(6)
        empty.addStretch()
        self.empty_icon = QLabel(theme.GLYPH["download"])
        self.empty_icon.setObjectName("emptyIcon")
        self.empty_icon.setFont(theme.icon_font(32))
        self.empty_title = QLabel()
        self.empty_title.setObjectName("emptyTitle")
        self.empty_body = QLabel()
        self.empty_body.setObjectName("emptyBody")
        for label in (self.empty_icon, self.empty_title, self.empty_body):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            empty.addWidget(label)
        empty.addStretch()
        self.list.viewport().installEventFilter(self)

        footer = QHBoxLayout()
        footer.setSpacing(4)
        self.summary = QLabel()
        self.summary.setObjectName("summary")
        footer.addWidget(self.summary)
        footer.addStretch()
        self.remove_selected_button = QPushButton("선택 제거")
        self.remove_selected_button.setObjectName("ghost")
        self.remove_selected_button.setToolTip("선택한 항목을 목록에서만 지웁니다. 영상·부분 파일은 유지하며 진행 중인 항목은 제외합니다.")
        self.remove_selected_button.clicked.connect(self.remove_selected)
        footer.addWidget(self.remove_selected_button)
        self.clear_completed_button = QPushButton("완료 항목 정리")
        self.clear_completed_button.setObjectName("ghost")
        self.clear_completed_button.setToolTip("완료된 항목만 목록에서 지웁니다. 다운로드한 영상 파일은 유지합니다.")
        self.clear_completed_button.clicked.connect(self.clear_completed)
        footer.addWidget(self.clear_completed_button)
        self.open_button = QPushButton("저장 폴더 열기")
        self.open_button.setObjectName("ghost")
        self.open_button.clicked.connect(self.open_folder)
        footer.addWidget(self.open_button)
        layout.addLayout(footer)
        self.statusBar().setSizeGripEnabled(False)

        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.urls.setFocus)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste_link)
        remove = QShortcut(QKeySequence.StandardKey.Delete, self.list, activated=self.remove_selected)
        remove.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.controller.changed.connect(self.refresh)
        self.controller.problem.connect(self.statusBar().showMessage)
        self.intake.changed.connect(self.refresh)
        self.intake.message.connect(lambda text: self.statusBar().showMessage(text, 12000))
        self.intake_dialog = IntakeDialog(self.intake, self.admit_entries, self)
        screen = self.screen().availableGeometry()
        self.resize(min(1120, screen.width() - 32), min(800, screen.height() - 48))
        self.refresh()
        self.urls.setFocus()
        if any(e.status == "pending" for e in self.intake_store.entries):
            QTimer.singleShot(0, self.intake.analyze_pending)
        if self.intake_store.entries:
            self.statusBar().showMessage(f"이전에 추가한 링크 {len(self.intake_store.entries)}개가 남아 있습니다. "
                                         "분석 결과에서 화질을 고르고 받으세요.", 12000)
        elif isinstance(self.intake_store, UnreadableInbox):
            self.statusBar().showMessage("저장된 분석 결과(analysis.json)를 읽을 수 없습니다. "
                                         "다운로드 목록은 그대로 쓸 수 있고, 링크를 추가할 때 정리 방법을 묻습니다.")

    # Preferences -------------------------------------------------------------------
    def _load_preferences(self):
        try:
            saved = json.loads(self.preferences.read_text(encoding="utf-8")) if self.preferences.exists() else {}
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        if not isinstance(saved.get("output_dir"), str):
            saved.pop("output_dir", None)
        return saved

    def save_preferences(self):
        options = {"output_dir": self.destination.path().strip()}
        try:
            self.preferences.write_text(json.dumps(options, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            self.statusBar().showMessage("기본 설정 저장 실패: " + redact(error))
            return False
        return True

    # Dialogs -----------------------------------------------------------------------
    def show_support(self, job=None):
        if job is None:
            job = next((j for j in self.controller.jobs if j.id in self.selected_ids() and j.state in RETRYABLE), None)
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
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        head = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(QSize(40, 40), self.devicePixelRatioF()))
        head.addWidget(mark)
        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel(f"VideoDownloader {__version__}")
        name.setObjectName("dialogTitle")
        names.addWidget(name)
        platform = QLabel("한국어 영상 다운로드 · Windows x64")
        platform.setObjectName("muted")
        names.addWidget(platform)
        head.addLayout(names, 1)
        layout.addLayout(head)
        description = QLabel("Copyright (C) 2026 Mackeabit. GNU GPL 3.0 이상(GPL-3.0-or-later)으로 배포하는 자유 소프트웨어이며, "
                             "법이 허용하는 범위에서 어떠한 보증도 없습니다.\n"
                             "소스: https://github.com/Mackeabit/VideoDownloader\n"
                             "포함된 외부 구성요소에는 각자의 라이선스가 적용됩니다. 대응 소스는 같은 릴리스에서 받을 수 있습니다.")
        description.setWordWrap(True)
        description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(description)
        text = QPlainTextEdit()
        text.setObjectName("report")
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
        close.setObjectName("primary")
        close.clicked.connect(dialog.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()

    def show_info(self, identity):
        job = self.job(identity)
        text = describe(job) if job else ""
        if text:
            box = QMessageBox(QMessageBox.Icon.NoIcon, "항목 정보", "", QMessageBox.StandardButton.Close, self)
            # Titles come from web pages: never let one be read as rich text.
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(text)
            box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.exec()
            box.deleteLater()

    # Adding links ------------------------------------------------------------------
    def add_urls(self):
        urls = [line.strip() for line in self.urls.toPlainText().splitlines() if line.strip()]
        if not urls:
            self.statusBar().showMessage("영상 페이지 링크를 입력하세요.", 5000)
            self.urls.setFocus()
            return
        if isinstance(self.intake_store, UnreadableInbox) and not self.recover_inbox():
            return
        try:
            folder = self.destination.path().strip()
            if not folder:
                raise DownloadFailure("input", "저장 폴더를 선택해 주세요.")
            self.intake_store.append(urls, str(Path(folder).expanduser().resolve()))
        except (DownloadFailure, OSError) as error:
            QMessageBox.warning(self, "입력을 확인해 주세요", redact(error))
            return
        self.urls.clear()
        self.intake.analyze_pending()
        self.refresh()
        self.show_intake()

    def recover_inbox(self):
        """Offer to move an unreadable analysis.json aside; True when links can be added again."""
        try:
            if not offer_quarantine(self, self.intake_store.error):
                return False
            store = IntakeStore(self.root / "analysis.json")
        except DownloadFailure as error:
            QMessageBox.warning(self, "분석 목록을 열 수 없습니다", error.detail)
            return False
        self.intake_store = self.intake.store = store
        self.statusBar().clearMessage()
        return True

    def show_intake(self):
        self.intake_dialog.present()

    def paste_link(self):
        text = QApplication.clipboard().text().strip()
        if text:
            existing = self.urls.toPlainText().strip()
            self.urls.setPlainText((existing + "\n" if existing else "") + text)
            self.urls.moveCursor(QTextCursor.MoveOperation.End)
        self.urls.setFocus()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()

    def dropEvent(self, event):
        data = event.mimeData()
        links = [u.toString() for u in data.urls() if u.scheme() in {"http", "https"}] if data.hasUrls() else []
        if not links and data.hasText():
            links = [line.strip() for line in data.text().splitlines() if line.strip()]
        if links:
            existing = self.urls.toPlainText().strip()
            self.urls.setPlainText("\n".join(([existing] if existing else []) + links))
            event.acceptProposedAction()
            self.add_urls()

    def commit_candidates(self, entries):
        count = self.controller.add_batch([(e.url, download_options(e)) for e in entries])
        if count is None:
            return None
        message = f"{count}개 추가됨 · 같은 저장 폴더와 화질의 중복 항목은 건너뜁니다."
        if not self.save_preferences():
            message = f"{count}개 추가됨 · 기본 설정 저장 실패"
        self.statusBar().showMessage(message, 8000)
        if count and self.start_after_admission and not self.controller.running and not self.paused_by_user:
            self.controller.start()
        return count

    def admit_entries(self, identities):
        """Move analyzed entries to the download list; downloading starts right away."""
        self.paused_by_user = False
        count = self.intake.admit_ids(identities)
        if count and self.filter not in {"all", "active"}:
            self.set_filter("all")
        return count

    # Queue actions -----------------------------------------------------------------
    def start_downloads(self):
        self.paused_by_user = False
        self.controller.start()

    def pause_downloads(self):
        self.paused_by_user = True
        self.controller.pause()
        self.statusBar().showMessage("지금 받는 영상을 마치면 멈춥니다. 다운로드 시작으로 다시 이어 갑니다.", 8000)

    def job(self, identity):
        return next((j for j in self.controller.jobs if j.id == identity), None)

    def row_action(self, kind, identity, name):
        job = self.job(identity)
        if job is None:
            return
        if name == "cancel":
            self.controller.cancel({identity})
        elif name == "retry":
            self.paused_by_user = False
            if self.controller.retry({identity}) and not self.controller.running:
                self.controller.start()
        elif name == "remove":
            self.remove_ids({identity})
        elif name == "support":
            self.show_support(job)
        elif name == "open" and job.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(job.path))
        elif name == "folder":
            self.open_folder(job)

    def activate(self, item):
        _, identity = item.data(Qt.ItemDataRole.UserRole)
        job = self.job(identity)
        if job and job.state == "completed":
            self.row_action("job", identity, "open")
        else:
            self.show_info(identity)

    @property
    def order(self):
        return self.list.order

    def selected_ids(self):
        return {identity for _, identity in self.list.keys()}

    def select_jobs(self, identities):
        self.list.select({("job", identity) for identity in identities})

    def row(self, kind, identity):
        return self.list.row((kind, identity))

    def removable(self, job):
        return job is not self.controller.active

    def update_selection_actions(self):
        jobs = self.selected_ids()
        self.remove_selected_button.setEnabled(any(j.id in jobs and self.removable(j) for j in self.controller.jobs))

    def remove_ids(self, jobs):
        active = self.controller.active
        skipped_active = active is not None and active.id in jobs
        count = self.controller.remove_selected(jobs) if jobs else 0
        if count:
            message = f"{count}개 항목을 목록에서 지웠습니다. 영상·부분 파일은 그대로 유지됩니다."
            if skipped_active:
                message += " 진행 중인 항목은 남겨 두었습니다."
            self.statusBar().showMessage(message, 8000)

    def remove_selected(self):
        self.remove_ids(self.selected_ids())

    def clear_completed(self):
        count = self.controller.clear_completed()
        if count is not None:
            self.statusBar().showMessage(f"완료된 {count}개 항목을 목록에서 정리했습니다. 영상 파일은 그대로 유지됩니다.", 8000)

    def cancel_selected(self):
        self.controller.cancel(self.selected_ids())

    def retry_selected(self):
        self.paused_by_user = False
        if self.controller.retry(self.selected_ids()) and not self.controller.running:
            self.controller.start()

    def show_menu(self, position):
        item = self.list.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.list.clearSelection()
            item.setSelected(True)
        _, identity = item.data(Qt.ItemDataRole.UserRole)
        jobs = [j for j in self.controller.jobs if j.id in self.selected_ids()]
        single = self.job(identity)
        menu = QMenu(self)
        open_file = menu.addAction("열기", lambda: self.row_action("job", identity, "open"))
        open_file.setEnabled(bool(single and single.state == "completed" and single.path))
        menu.addAction("폴더 열기", lambda: self.open_folder(single))
        menu.addSeparator()
        retry = menu.addAction("다시 시도 · 이어받기", self.retry_selected)
        retry.setEnabled(any(j.state in RETRYABLE and j is not self.controller.active for j in jobs))
        cancel = menu.addAction("취소", self.cancel_selected)
        cancel.setEnabled(any(j.state == "queued" or (j is self.controller.active and j.state != "cancelling")
                              for j in jobs))
        support = menu.addAction("문제 해결", lambda: self.show_support(single))
        support.setEnabled(bool(single and single.state in RETRYABLE))
        menu.addSeparator()
        url = single.url if single else ""
        menu.addAction("링크 복사", lambda: QApplication.clipboard().setText(url))
        menu.addAction("정보 보기", lambda: self.show_info(identity))
        menu.addSeparator()
        remove = menu.addAction("목록에서 제거", self.remove_selected)
        remove.setEnabled(self.remove_selected_button.isEnabled())
        try:
            menu.exec(self.list.viewport().mapToGlobal(position))
        finally:
            # A menu per right-click: drop it with its callbacks instead of keeping it under the window.
            menu.deleteLater()

    def open_folder(self, job=None):
        if job is None or job is False:
            ids = self.selected_ids()
            job = next((j for j in self.controller.jobs if j.id in ids), None)
        path = Path(job.path).parent if job and job.path else Path(job.settings["output_dir"] if job else self.destination.path())
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # Rendering ---------------------------------------------------------------------
    def set_filter(self, key):
        self.filter = key
        self.tabs[key].setChecked(True)
        self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.height() < 600
        if compact != getattr(self, "_compact", None):
            self._compact = compact
            self.main_layout.setContentsMargins(16, 6 if compact else 12, 16, 2 if compact else 6)
            self.main_layout.setSpacing(6 if compact else 12)
            self.panel_layout.setContentsMargins(12, 8, 12, 8) if compact else self.panel_layout.setContentsMargins(14, 12, 14, 12)
            self.panel_layout.setSpacing(6 if compact else 10)

    def eventFilter(self, watched, event):
        if watched is self.list.viewport() and event.type() == QEvent.Type.Resize:
            self.empty_state.setGeometry(self.list.viewport().rect())
        return super().eventFilter(watched, event)

    def refresh(self):
        jobs = self.controller.jobs
        entries = self.intake_store.entries
        counts = {key: 0 for key, _ in FILTERS}
        for job in jobs:
            counts["all"] += 1
            counts[category(job.state)] += 1
        for key, label in FILTERS:
            self.tabs[key].setText(f"{label} {counts[key]}" if counts[key] or key == "all" else label)
        visible = [("job", j.id) for j in jobs if self.filter == "all" or category(j.state) == self.filter]
        self.list.sync(visible)
        for _, identity in visible:
            job = self.job(identity)
            self.list.row(("job", identity)).update_job(job, job is self.controller.active)
        self.empty_state.setVisible(not visible)
        self.empty_state.setGeometry(self.list.viewport().rect())
        if not jobs:
            self.empty_title.setText("링크를 붙여넣어 시작하세요")
            self.empty_body.setText("영상이 있는 페이지 주소를 위 입력칸에 넣고 Enter를 누르세요. 창에 끌어다 놓아도 됩니다.\n"
                                    "분석이 끝나면 영상마다 확인된 화질을 골라 받습니다. "
                                    "로그인이 필요한 영상, DRM, 재생목록은 지원하지 않습니다.")
        else:
            self.empty_title.setText("이 탭에 표시할 항목이 없습니다")
            self.empty_body.setText("다른 탭을 눌러 전체 목록을 확인하세요.")
        queued = sum(j.state == "queued" for j in jobs)
        ready = sum(e.status == "ready" for e in entries)
        waiting = sum(e.status in {"pending", "analyzing"} for e in entries)
        self.review_button.setText(f"분석 결과 · 준비 {ready}" if ready else
                                   "분석 결과 · 분석 중" if waiting else f"분석 결과 {len(entries)}")
        self.review_button.setVisible(bool(entries))
        running = self.controller.running
        self.start_button.setText(f"다운로드 시작 ({queued})" if queued else "다운로드 시작")
        self.start_button.setVisible(not running and queued > 0)
        self.pause_button.setVisible(running)
        self.pause_button.setEnabled(running)
        self.start_button.setEnabled(not running and queued > 0)
        completed = [j for j in jobs if j.state == "completed"]
        self.clear_completed_button.setEnabled(any(j is not self.controller.active for j in completed))
        parts = []
        if self.controller.active is not None:
            parts.append("받는 중")
        elif running:
            parts.append("준비 중")
        if queued:
            parts.append(f"대기 {queued}")
        if completed:
            total = sum((j.media or {}).get("size") or 0 for j in completed)
            parts.append(f"완료 {len(completed)}" + (f" · {size_text(total)}" if total else ""))
        if self.intake.busy:
            parts.append("링크 분석 중")
        self.summary.setText("  ·  ".join(parts) if parts else "준비됨")
        self.update_selection_actions()
        if self.closing and self.controller.active is None and not self.intake.task.running:
            QTimer.singleShot(0, self.close)

    def row_height(self):
        return ROW_HEIGHT

    def closeEvent(self, event):
        # From the first close request nothing new may start: a download that ends while the
        # workers stop must not launch the next one, and the analysis window cannot admit.
        self.controller.pause()
        self.intake.shutdown()
        self.intake_dialog.hide()
        if self.intake.task.running or self.controller.active:
            if not self.closing:
                self.closing = True
                self.centralWidget().setEnabled(False)
            if self.controller.active:
                self.controller.cancel({self.controller.active.id})
                self.statusBar().showMessage("작업을 취소한 뒤 닫습니다. 부분 파일은 보존합니다.")
            if self.intake.task.running:
                QTimer.singleShot(100, self.close)
            event.ignore()
            return
        self.controller.save()
        event.accept()


def style(app):
    app.setStyle("Fusion")
    for name in ("Pretendard-Regular.otf", "Pretendard-SemiBold.otf"):
        font_id = QFontDatabase.addApplicationFont(str(fonts_root() / name))
        if font_id < 0 or "Pretendard" not in QFontDatabase.applicationFontFamilies(font_id):
            raise RuntimeError("포함된 글꼴을 불러오지 못했습니다. ZIP 전체를 다시 풀어 주세요.")
    app.setFont(QFont("Pretendard", 10))
    theme.follow_system(app)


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
