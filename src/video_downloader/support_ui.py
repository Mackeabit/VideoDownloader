"""Troubleshooting and update dialogs; report exports are explicit and previewed."""
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFileDialog, QHBoxLayout,
                              QLabel, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from . import __version__
from .background import SupportTask
from .diagnostics import advice, make_report, report_text, save_report
from .updates import ISSUES_URL, RELEASES_URL


def label(text, name=None):
    widget = QLabel(text)
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    return widget


class TaskDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.task = SupportTask(self)
        self.pending_done = None
        self.task.finished.connect(self.completed)

    def done(self, value):
        if self.task.running:
            self.pending_done = value
            self.task.cancel()
        else:
            super().done(value)

    def completed(self, result):
        if self.pending_done is not None:
            super().done(self.pending_done)
            return
        self.show_result(result)

    def closeEvent(self, event):
        if self.task.running:
            self.done(QDialog.DialogCode.Rejected)
            event.ignore()
        else:
            super().closeEvent(event)


class UpdateDialog(TaskDialog):
    def __init__(self, parent=None, auto_start=True):
        super().__init__(parent)
        self.setWindowTitle("업데이트 확인")
        self.resize(520, 230)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(label(f"사용 중인 버전 · {__version__}", "dialogTitle"))
        self.message = label("GitHub의 최신 공개 릴리스를 확인합니다. 계정이나 다운로드 기록은 전송하지 않습니다.")
        layout.addWidget(self.message, 1)
        self.status = label("", "muted")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.check_button = QPushButton("다시 확인")
        self.check_button.clicked.connect(self.check)
        actions.addWidget(self.check_button)
        actions.addStretch()
        self.release_button = QPushButton("배포 페이지 열기")
        self.release_button.setObjectName("primary")
        self.release_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES_URL)))
        actions.addWidget(self.release_button)
        close = QPushButton("닫기")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        if auto_start:
            QTimer.singleShot(0, self.check)

    def check(self):
        self.check_button.setEnabled(False)
        self.message.setText("새 버전을 확인하고 있습니다…")
        self.status.setText("파일을 자동으로 설치하지 않습니다.")
        self.task.start({"mode": "update"}, timeout_ms=20000)

    def show_result(self, result):
        self.check_button.setEnabled(True)
        status = result.get("status")
        if status == "available":
            self.message.setText(f"새 버전 {result['version']}이 있습니다. 배포 페이지에서 ZIP을 받아 업데이트하세요.")
        elif status == "current":
            self.message.setText("사용 중인 버전보다 새로운 공개 릴리스가 없습니다.")
        elif result.get("reason") == "not_published":
            self.message.setText("공개 릴리스를 찾을 수 없습니다. 저장소가 비공개이거나 아직 배포되지 않았을 수 있습니다.")
        elif result.get("reason") == "rate_limit":
            self.message.setText("GitHub가 요청을 제한했습니다. 잠시 후 다시 확인하세요.")
        else:
            self.message.setText("업데이트를 확인하지 못했습니다. 인터넷 연결을 확인하거나 배포 페이지를 직접 열어 주세요.")
        self.status.setText("기존 대기열과 다운로드 파일은 그대로 유지됩니다.")


class SupportDialog(TaskDialog):
    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.job = replace(job, diagnostic=dict(job.diagnostic))
        self.setWindowTitle("문제 해결")
        self.resize(640, 540)
        self.setMinimumSize(460, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(8)
        title, help_text = advice(self.job)
        layout.addWidget(label(title, "dialogTitle"))
        layout.addWidget(label(help_text))
        self.probe_status = label("링크 재분석은 페이지·영상 정보만 확인합니다. 영상 파일을 저장하지 않습니다.", "muted")
        layout.addWidget(self.probe_status)
        tools = QHBoxLayout()
        self.probe_button = QPushButton("링크 다시 분석")
        self.probe_button.clicked.connect(self.probe)
        tools.addWidget(self.probe_button)
        self.cancel_button = QPushButton("분석 취소")
        self.cancel_button.clicked.connect(lambda: self.task.cancel())
        self.cancel_button.setEnabled(False)
        tools.addWidget(self.cancel_button)
        update = QPushButton("업데이트 확인")
        update.clicked.connect(self.updates)
        tools.addWidget(update)
        tools.addStretch()
        layout.addLayout(tools)
        layout.addSpacing(6)
        layout.addWidget(label("공유할 진단 정보", "sectionTitle"))
        self.include_site = QCheckBox("사이트 이름 포함 (선택)")
        self.include_site.toggled.connect(self.refresh_report)
        layout.addWidget(self.include_site)
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("report")
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("공유할 진단 보고서 미리보기")
        layout.addWidget(self.preview, 1)
        layout.addWidget(label("원본 주소·영상 제목·개인 경로·계정 정보·전체 로그는 포함하지 않습니다. 제보할 때 공개 가능한 재현 주소를 별도로 적어 주세요.", "muted"))
        self.export_status = label("", "muted")
        layout.addWidget(self.export_status)
        actions = QHBoxLayout()
        copy = QPushButton("복사")
        copy.clicked.connect(self.copy_report)
        actions.addWidget(copy)
        save = QPushButton("보고서 저장")
        save.clicked.connect(self.export)
        actions.addWidget(save)
        issue = QPushButton("문제 제보 안내")
        issue.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ISSUES_URL)))
        actions.addWidget(issue)
        actions.addStretch()
        close = QPushButton("닫기")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.refresh_report()

    def refresh_report(self):
        self.report = make_report(self.job, self.include_site.isChecked())
        self.preview.setPlainText(report_text(self.report))

    def copy_report(self):
        QApplication.clipboard().setText(report_text(self.report))
        self.export_status.setText("미리보기의 진단 정보를 복사했습니다. 자동으로 전송하지 않습니다.")

    def export(self):
        name, _ = QFileDialog.getSaveFileName(self, "진단 보고서 저장", "VideoDownloader-diagnostic.json", "JSON (*.json)")
        if not name:
            return
        try:
            save_report(Path(name), self.report)
        except (OSError, ValueError):
            QMessageBox.warning(self, "저장 실패", "진단 보고서를 저장하지 못했습니다. 저장 위치의 권한과 여유 공간을 확인해 주세요.")
        else:
            self.export_status.setText("보고서를 저장했습니다. 공유 전 미리보기 내용을 확인해 주세요.")

    def probe(self):
        self.probe_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.probe_status.setText("영상 정보를 다시 확인하고 있습니다…")
        self.task.start({"mode": "probe", "url": self.job.url, "settings": self.job.settings})

    def show_result(self, result):
        self.probe_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        if result.get("status") == "found":
            heights = ", ".join(str(height) + "p" for height in result.get("heights", [])) or "화질 정보 없음"
            self.probe_status.setText(f"영상 정보를 찾았습니다 · {heights}\n실제 전송·병합 성공을 보장하는 결과는 아닙니다. 목록에서 재시도할 수 있습니다.")
        elif result.get("status") == "failed":
            self.job.diagnostic = {"category": result.get("category"), "http_status": result.get("http_status"), "phase": "extracting"}
            self.job.route = result.get("route", "unknown")
            title, message = advice(self.job)
            self.probe_status.setText(title + "\n" + message)
            self.refresh_report()
        elif result.get("reason") == "cancelled":
            self.probe_status.setText("분석을 취소했습니다. 대기열과 다운로드 파일은 변경하지 않았습니다.")
        else:
            self.probe_status.setText("분석을 마치지 못했습니다. 연결을 확인한 뒤 다시 시도하세요.")

    def updates(self):
        dialog = UpdateDialog(self)
        dialog.exec()
        dialog.deleteLater()
