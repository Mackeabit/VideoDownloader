"""Shared widgets: link input, folder chip, one list row and the keyed row list."""
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QRect, QSignalBlocker, QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListView, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from .diagnostics import GENERIC_ADVICE, advice, failure_context
from .theme import GLYPH, icon_font

ROW_HEIGHT = 64
ACTIVE = {"starting", "extracting", "downloading", "processing", "verifying"}
JOB_STATES = {"queued": "대기 중", "starting": "시작 중", "extracting": "영상 확인 중", "downloading": "다운로드 중",
              "processing": "병합 중", "verifying": "파일 검사 중", "completed": "완료", "failed": "실패",
              "cancelled": "취소됨", "cancelling": "취소 중", "interrupted": "중단됨"}


def size_text(size):
    if not size:
        return ""
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    return f"{size / 1024 ** 2:.1f} MB" if size >= 1024 ** 2 else f"{max(1, size // 1024)} KB"


def duration_text(seconds):
    if not seconds:
        return ""
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def host(url):
    try:
        return urlsplit(url).hostname or url
    except ValueError:
        return url


def plain_detail(text):
    """Drop the internal "[category] " prefix from a stored failure message."""
    if text.startswith("[") and "] " in text[:24]:
        return text.split("] ", 1)[1]
    return text


def failure_text(job):
    """Short Korean cause for a failed job; the raw engine message stays in the tooltip."""
    title, _ = advice(job)
    if title == GENERIC_ADVICE[0]:
        return plain_detail(job.detail or "") or "실패"
    status = failure_context(job)["http_status"]
    return title + (f" (HTTP {status})" if status else "")


MP3 = "mp3"  # quality item data for "audio only as MP3"
MP3_LABEL = "MP3 · 음성만"


def quality_text(job):
    if job.settings.get("audio_format") == MP3:
        return "MP3"
    if job.media and job.media.get("height"):
        return f"{job.media['height']}p"
    height = job.settings.get("max_height")
    return f"{height}p 이하" if height else "최고 화질"


class ChevronCombo(QComboBox):
    """Combo box that draws its own chevron; the themed drop-down area has no arrow image."""

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setFont(icon_font(10))
        painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
        area = QRect(self.width() - 24, 0, 16, self.height())
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, GLYPH["chevron"])
        painter.end()


class ElidedLabel(QLabel):
    """Single-line label that shortens its text to the available width."""

    def __init__(self, name):
        super().__init__()
        self.setObjectName(name)
        self.full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def set_full_text(self, text):
        if text != self.full:
            self.full = text
            self._elide()

    def _elide(self):
        super().setText(self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideRight, max(0, self.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (event.Type.FontChange, event.Type.StyleChange):
            self._elide()


class UrlEdit(QPlainTextEdit):
    """Link box: Enter adds, Shift+Enter starts a new line; grows up to four lines."""
    submitted = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("urlInput")
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.document().blockCountChanged.connect(self._fit)
        self._fit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def _fit(self, *_):
        lines = min(4, max(1, self.document().blockCount()))
        margins = self.contentsMargins()
        height = lines * self.fontMetrics().lineSpacing() + 2 * self.document().documentMargin() + margins.top() + margins.bottom() + 6
        self.setFixedHeight(int(max(38, height)))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (event.Type.FontChange, event.Type.StyleChange):
            self._fit()


def default_folder():
    return str(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)) / "VideoDownloader")


class FolderPicker(QPushButton):
    """Chip that shows the save folder briefly and opens a folder dialog on click."""
    changed = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.setObjectName("chip")
        self.setAccessibleName("저장 폴더")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._path = ""
        self.clicked.connect(self.choose)
        self.set_path(path)

    def path(self):
        return self._path

    def set_path(self, path):
        self._path = str(path)
        self.setToolTip("저장 폴더 · " + self._path + "\n눌러서 바꿉니다. 새로 추가하는 링크부터 적용됩니다.")
        self.setText("저장 위치 · " + self.short(self._path))
        self.changed.emit(self._path)

    @staticmethod
    def short(path):
        downloads = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation))
        target = Path(path)
        try:
            relative = target.relative_to(downloads)
            return "다운로드" + ("" if not relative.parts else " › " + " › ".join(relative.parts))
        except ValueError:
            parts = target.parts
            return "…\\" + "\\".join(parts[-2:]) if len(parts) > 3 else str(target)

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self.window(), "저장 폴더 선택", self._path)
        if folder:
            self.set_path(str(Path(folder)))


class ItemRow(QWidget):
    """One analysis entry or download job. Actions are created per state."""
    action = Signal(str, str, str)  # kind, identity, action name
    quality_chosen = Signal(str, object)

    def __init__(self, kind, identity):
        super().__init__()
        self.kind, self.identity = kind, identity
        self.setObjectName("row")
        # Styled so the theme can draw a light hover wash over the list's own selection colour.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 12, 8)
        layout.setSpacing(12)
        self.icon = QLabel()
        self.icon.setObjectName("statusIcon")
        self.icon.setFixedSize(32, 32)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon.setFont(icon_font(15))
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        texts.setContentsMargins(0, 0, 0, 0)
        self.title = ElidedLabel("rowTitle")
        self.detail = ElidedLabel("rowDetail")
        self.progress = QProgressBar()
        self.progress.setObjectName("rowProgress")
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        texts.addStretch()
        texts.addWidget(self.title)
        texts.addWidget(self.detail)
        texts.addWidget(self.progress)
        texts.addStretch()
        layout.addLayout(texts, 1)
        self.quality = None
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(6)
        layout.addLayout(self.actions_layout)
        self.buttons = {}
        self._signature = None
        self._tone = None
        self._detail_tone = None

    def sizeHint(self):
        return QSize(320, ROW_HEIGHT)

    def button(self, name):
        return self.buttons.get(name)

    def _set_tone(self, widget, attribute, tone):
        if getattr(self, attribute) != tone:
            setattr(self, attribute, tone)
            widget.setProperty("tone", tone)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _set_actions(self, specs, quality=None):
        """specs: [(name, label, tooltip, primary)]. Rebuilt only when the set changes.

        quality: (found heights, chosen item, whether MP3 is offered); chosen is None, a height or MP3.
        """
        signature = (tuple(specs), quality is not None and (tuple(quality[0]), quality[2]))
        if signature == self._signature:
            if quality is not None and self.quality is not None:
                self._select_quality(quality[1])
            return
        self._signature = signature
        while self.actions_layout.count():
            widget = self.actions_layout.takeAt(0).widget()
            if widget is not None:
                # Hide at once: deletion is deferred until control returns to the event loop.
                widget.hide()
                widget.deleteLater()
        self.buttons, self.quality = {}, None
        if quality is not None:
            heights, chosen, offer_mp3 = quality
            box = self.quality = ChevronCombo(self)
            box.setObjectName("rowQuality")
            box.setAccessibleName("영상별 다운로드 화질 또는 MP3")
            box.setToolTip("이 영상에서 확인된 화질입니다." + ("\nMP3를 고르면 음성만 MP3로 받습니다." if offer_mp3 else ""))
            known = sorted(set(heights), reverse=True)
            box.addItem(f"최고 화질 ({known[0]}p)" if known else "원본 (해상도 정보 없음)", None)
            for height in known[1:]:
                box.addItem(f"{height}p", height)
            if offer_mp3:
                box.insertSeparator(box.count())
                box.addItem(MP3_LABEL, MP3)
            # One width for every row keeps the buttons aligned; a single option is information only.
            box.setFixedWidth(184)
            box.setEnabled(box.count() > 1)
            self._select_quality(chosen)
            box.currentIndexChanged.connect(lambda _: self.quality_chosen.emit(self.identity, box.currentData()))
            self.actions_layout.addWidget(box)
        for name, label, tooltip, primary in specs:
            button = QPushButton(label, self)
            button.setObjectName("rowPrimary" if primary else "rowAction")
            button.setToolTip(tooltip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.clicked.connect(lambda _=False, n=name: self.action.emit(self.kind, self.identity, n))
            self.buttons[name] = button
            self.actions_layout.addWidget(button)
        # Place new controls now; a grab or paint before the next layout pass would
        # otherwise show them at their default geometry.
        self.layout().activate()

    def _select_quality(self, chosen):
        index = max(0, self.quality.findData(chosen))
        if self.quality.currentIndex() != index:
            self.quality.blockSignals(True)
            self.quality.setCurrentIndex(index)
            self.quality.blockSignals(False)

    def _show(self, glyph, tone, title, detail, detail_tone=None, progress=None, tooltip=""):
        self.icon.setText(GLYPH[glyph])
        self._set_tone(self.icon, "_tone", tone)
        self.title.set_full_text(title)
        self.detail.set_full_text(detail)
        self._set_tone(self.detail, "_detail_tone", detail_tone or "")
        if progress is None:
            self.progress.hide()
        else:
            self.progress.setValue(int(progress * 10))
            self.progress.show()
        self.setToolTip(tooltip)

    def update_entry(self, entry, busy, live=True):
        """`live`: this row is the one the analysis task is working on right now."""
        title = entry.title or entry.url
        tooltip = f"{entry.title + chr(10) if entry.title else ''}{entry.url}\n저장 폴더: {entry.output_dir}\n{entry.reason}"
        if entry.status == "analyzing" and live:
            self._show("sync", "accent", title, "영상 정보 확인 중…", tooltip=tooltip)
            self._set_actions([("cancel", "취소", "링크 분석을 멈춥니다. 남은 링크는 목록에 남습니다.", False)])
        elif entry.status == "pending":
            self._show("clock", "neutral", title, "분석 대기 중" + (" · MP3로 받음" if entry.mp3 else ""), tooltip=tooltip)
            specs = [] if busy else [("retry", "분석", "이 링크의 영상 정보를 확인합니다.", False)]
            self._set_actions(specs + [("remove", "제거", "목록에서 지웁니다.", False)])
        elif entry.status == "ready":
            heights = sorted(set(entry.heights), reverse=True)
            if entry.mp3:
                detail = "받을 준비됨 · 음성만 MP3로 받습니다"
            elif heights:
                detail = "받을 준비됨 · " + " · ".join(f"{h}p" for h in heights[:5]) + (" 등" if len(heights) > 5 else "")
            else:
                detail = "받을 준비됨 · 해상도를 미리 알 수 없어 원본으로 받습니다"
            if entry.audio is False:
                detail += " · 음성 없는 영상"
            self._show("music" if entry.mp3 else "video", "accent", title, detail, tooltip=tooltip)
            self._set_actions([("admit", "받기", "고른 화질 또는 MP3로 다운로드 목록에 넣고 바로 받습니다.", False),
                               ("remove", "제거", "분석 결과를 지웁니다.", False)],
                              quality=(entry.heights, MP3 if entry.mp3 else entry.max_height, entry.audio is not False))
        else:
            failed = entry.status == "failed"
            # "analyzing" without a live task: its result could not be saved, so it can only be retried.
            reason = entry.reason if entry.status != "analyzing" else "분석 결과를 저장하지 못해 멈췄습니다. 다시 분석해 주세요."
            self._show("error" if failed else "pause", "danger" if failed else "warning", title,
                       reason, "danger" if failed else None, tooltip=tooltip)
            self._set_actions([("retry", "다시 분석", "이 링크를 다시 확인합니다.", False),
                               ("remove", "제거", "분석 결과를 지웁니다.", False)])

    def update_job(self, job, active):
        title = job.title or host(job.url)
        detail = plain_detail(job.detail or "")
        tooltip = f"{job.title + chr(10) if job.title else ''}{job.url}\n{JOB_STATES.get(job.state, job.state)} · {job.detail}\n{job.path or job.settings.get('output_dir', '')}"
        # A video and an MP3 of one link are separate jobs with the same title: say which one this is.
        mode = "MP3 · " if job.settings.get("audio_format") == MP3 else ""
        if job.state == "completed":
            media = job.media or {}
            parts = ["완료", quality_text(job), size_text(media.get("size")), duration_text(media.get("duration"))]
            if media and not media.get("audio", True):
                parts.append("음성 없음")
            self._show("check", "success", title, " · ".join(p for p in parts if p), tooltip=tooltip)
            self._set_actions([("open", "열기", "저장한 파일을 기본 앱으로 엽니다.", False),
                               ("folder", "폴더", "저장한 폴더를 엽니다.", False)])
        elif job.state == "failed":
            self._show("error", "danger", title, mode + failure_text(job), "danger", tooltip=tooltip)
            self._set_actions([("retry", "다시 시도", "부분 파일이 있으면 이어받습니다.", False),
                               ("support", "문제 해결", "원인 안내와 진단 보고서를 엽니다.", False)])
        elif job.state in {"cancelled", "interrupted"}:
            self._show("pause", "warning", title, mode + (detail or JOB_STATES[job.state]), tooltip=tooltip)
            self._set_actions([("retry", "이어받기", "부분 파일이 있으면 이어서 받습니다.", False),
                               ("remove", "제거", "목록에서 지웁니다. 영상·부분 파일은 남습니다.", False)])
        elif job.state == "queued":
            self._show("clock", "neutral", title, "대기 중 · " + quality_text(job), tooltip=tooltip)
            self._set_actions([("cancel", "취소", "대기열에서 뺍니다.", False)])
        elif job.state == "cancelling":
            self._show("pause", "warning", title, mode + (detail or "취소 중"), tooltip=tooltip)
            self._set_actions([])
        else:
            glyph = "download" if job.state == "downloading" else "sync"
            parts = ["MP3"] if mode and "MP3" not in detail else []
            if job.state == "downloading" and job.progress:
                parts.append(f"{job.progress:.0f}%")
            if job.speed:
                parts.append(f"{job.speed / 1048576:.1f} MB/s")
            parts.append(detail or JOB_STATES.get(job.state, job.state))
            progress = job.progress if job.state == "downloading" and job.progress else (0 if active else None)
            self._show(glyph, "accent", title, " · ".join(parts), progress=progress, tooltip=tooltip)
            self._set_actions([("cancel", "취소", "다운로드를 멈춥니다. 부분 파일은 보존합니다.", False)])


class RowList(QListWidget):
    """ItemRow widgets keyed by (kind, id). Rows are created once and updated in place."""
    action = Signal(str, str, str)
    quality_chosen = Signal(str, object)

    def __init__(self, name, selectable=True):
        super().__init__()
        self.setObjectName("jobList")
        self.setAccessibleName(name)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if selectable
                              else QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Re-lay out rows on resize so their action buttons follow the right edge.
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMinimumHeight(2 * ROW_HEIGHT + 8)
        self.rows = {}
        self.order = []

    def keys(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.selectedItems()]

    def row(self, key):
        entry = self.rows.get(key)
        return entry[1] if entry else None

    def select(self, keys):
        self.clearSelection()
        for index, key in enumerate(self.order):
            if key in keys:
                self.item(index).setSelected(True)

    def _make(self, key):
        row = ItemRow(*key)
        row.action.connect(self.action)
        row.quality_chosen.connect(self.quality_chosen)
        return row

    def sync(self, visible):
        """Show exactly these keys in this order, keeping existing rows and the selection."""
        if visible == self.order:
            return
        selected = set(self.keys())
        blocker = QSignalBlocker(self)
        wanted = set(visible)
        for key in [k for k in self.rows if k not in wanted]:
            item, row = self.rows.pop(key)
            self.takeItem(self.row_index(item))
            dispose(row)
        for index, key in enumerate(visible):
            if key in self.rows:
                item, row = self.rows[key]
                current = self.row_index(item)
                if current != index:
                    # takeItem drops the index widget, so moved rows get a fresh one.
                    self.takeItem(current)
                    self.insertItem(index, item)
                    replacement = self._make(key)
                    self.setItemWidget(item, replacement)
                    dispose(row)
                    self.rows[key] = (item, replacement)
            else:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setSizeHint(QSize(0, ROW_HEIGHT))
                self.insertItem(index, item)
                row = self._make(key)
                self.setItemWidget(item, row)
                self.rows[key] = (item, row)
            self.rows[key][0].setSelected(key in selected)
        self.order = list(visible)
        del blocker

    def row_index(self, item):
        return QListWidget.row(self, item)


def dispose(widget):
    """Index widgets may already be scheduled for deletion by the view."""
    try:
        widget.deleteLater()
    except RuntimeError:
        pass
