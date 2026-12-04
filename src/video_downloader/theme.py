"""Light and dark appearance that follows the Windows app theme."""
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette

# Windows 10/11 ship these icon fonts; Fluent Icons first (Windows 11), MDL2 Assets as
# the Windows 10 fallback. Code points below exist in both.
ICON_FAMILIES = ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
GLYPH = {
    "download": "", "check": "", "error": "", "clock": "",
    "sync": "", "pause": "", "cancel": "", "search": "",
    "warning": "", "video": "", "link": "", "chevron": "",
    "music": "",
}

LIGHT = {
    "bg": "#f3f3f3", "surface": "#ffffff", "field": "#fbfbfb", "hover": "#f4f4f4",
    "selected": "#e5effa", "border": "#e5e5e5", "border_strong": "#cfcfcf",
    "text": "#1b1b1b", "text_secondary": "#5c5c5c", "text_muted": "#6b6b6b", "text_disabled": "#a0a0a0",
    "accent": "#005fb8", "accent_hover": "#1a6fc2", "accent_pressed": "#004c93", "on_accent": "#ffffff",
    "accent_disabled": "#bfd5ec", "accent_text": "#005fb8",
    "button": "#ffffff", "button_hover": "#f6f6f6", "button_pressed": "#ececec", "button_disabled": "#f7f7f7",
    "success": "#0f7b0f", "success_bg": "#dff6dd", "danger": "#c42b1c", "danger_bg": "#fde7e9",
    "warning": "#8a5300", "warning_bg": "#fff4ce", "info_bg": "#e0eef9", "neutral_bg": "#ededed",
    "track": "#e1e1e1", "scroll": "#c4c4c4", "hover_wash": "rgba(0, 0, 0, 9)",
}
DARK = {
    "bg": "#202020", "surface": "#2b2b2b", "field": "#303030", "hover": "#333333",
    "selected": "#1f3a4d", "border": "#3a3a3a", "border_strong": "#4d4d4d",
    "text": "#f3f3f3", "text_secondary": "#c8c8c8", "text_muted": "#a0a0a0", "text_disabled": "#6f6f6f",
    "accent": "#60cdff", "accent_hover": "#7ad6ff", "accent_pressed": "#4cb6e6", "on_accent": "#000000",
    "accent_disabled": "#2f5366", "accent_text": "#60cdff",
    "button": "#373737", "button_hover": "#404040", "button_pressed": "#2f2f2f", "button_disabled": "#2f2f2f",
    "success": "#6ccb5f", "success_bg": "#293a24", "danger": "#ff99a4", "danger_bg": "#4a2629",
    "warning": "#fce100", "warning_bg": "#433519", "info_bg": "#1d3546", "neutral_bg": "#3a3a3a",
    "track": "#474747", "scroll": "#5c5c5c", "hover_wash": "rgba(255, 255, 255, 12)",
}

QSS = Template("""
QWidget { color: $text; }
QMainWindow, QWidget#workspace, QDialog, QMessageBox { background: $bg; }
QLabel { background: transparent; }
QLabel#dialogTitle, QLabel#sectionTitle { font-size: 14px; font-weight: 600; }
QLabel#version, QLabel#muted, QLabel#summary { color: $text_muted; font-size: 12px; }
QLabel#emptyTitle { font-size: 15px; font-weight: 600; }
QLabel#emptyBody { color: $text_secondary; font-size: 12px; }
QLabel#emptyIcon { color: $text_muted; }
QFrame#addPanel, QFrame#panel { background: $surface; border: 1px solid $border; border-radius: 10px; }
QPlainTextEdit, QLineEdit { background: $field; border: 1px solid $border_strong; border-radius: 6px;
    padding: 5px 8px; selection-background-color: $accent; selection-color: $on_accent; }
QPlainTextEdit:focus, QLineEdit:focus { border: 1px solid $accent; }
QPlainTextEdit#urlInput { font-size: 13px; }
QPlainTextEdit#report { font-family: Consolas; font-size: 12px; color: $text_secondary; }
QPushButton { background: $button; border: 1px solid $border_strong; border-radius: 6px; padding: 5px 14px; min-height: 20px; }
QPushButton:hover { background: $button_hover; }
QPushButton:pressed { background: $button_pressed; }
QPushButton:focus { border-color: $accent; }
QPushButton:disabled { color: $text_disabled; background: $button_disabled; border-color: $border; }
QPushButton#primary { background: $accent; color: $on_accent; border: 1px solid $accent; font-weight: 600; }
QPushButton#primary:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#primary:pressed { background: $accent_pressed; border-color: $accent_pressed; }
QPushButton#primary:disabled { background: $accent_disabled; border-color: $accent_disabled; color: $on_accent; }
QPushButton#ghost { background: transparent; border: 1px solid transparent; color: $text_secondary; padding: 4px 10px; }
QPushButton#ghost:hover { background: $hover; color: $text; }
QPushButton#ghost:pressed { background: $button_pressed; }
QPushButton#ghost:disabled { color: $text_disabled; background: transparent; }
QPushButton#chip, QComboBox#chip { background: $field; border: 1px solid $border; border-radius: 14px;
    padding: 3px 12px; color: $text_secondary; font-size: 12px; min-height: 20px; }
QPushButton#chip:hover, QComboBox#chip:hover { background: $hover; color: $text; }
QComboBox#chip { padding-right: 26px; }
QComboBox { background: $button; border: 1px solid $border_strong; border-radius: 6px; padding: 3px 26px 3px 10px; min-height: 20px; }
QComboBox:focus { border-color: $accent; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: $surface; border: 1px solid $border_strong; selection-background-color: $selected;
    selection-color: $text; outline: none; padding: 4px; }
QCheckBox { color: $text_secondary; font-size: 12px; spacing: 6px; }
QToolButton#tab { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px 10px;
    color: $text_secondary; font-size: 12px; }
QToolButton#tab:hover { background: $hover; color: $text; }
QToolButton#tab:checked { background: $surface; border-color: $border; color: $text; font-weight: 600; }
QListWidget#jobList { background: $surface; border: 1px solid $border; border-radius: 10px; outline: none; padding: 2px; }
QListWidget#jobList::item { border-bottom: 1px solid $border; }
QWidget#row { background: transparent; }
QWidget#row:hover { background: $hover_wash; }
QListWidget#jobList::item:selected { background: $selected; color: $text; }
QLabel#rowTitle { font-size: 13px; font-weight: 600; }
QLabel#rowDetail { color: $text_secondary; font-size: 12px; }
QLabel#rowDetail[tone="danger"] { color: $danger; }
QLabel#rowDetail[tone="warning"] { color: $warning; }
QLabel#statusIcon { border-radius: 16px; background: $neutral_bg; color: $text_secondary; }
QLabel#statusIcon[tone="accent"] { background: $info_bg; color: $accent_text; }
QLabel#statusIcon[tone="success"] { background: $success_bg; color: $success; }
QLabel#statusIcon[tone="danger"] { background: $danger_bg; color: $danger; }
QLabel#statusIcon[tone="warning"] { background: $warning_bg; color: $warning; }
QProgressBar#rowProgress { background: $track; border: none; border-radius: 2px; }
QProgressBar#rowProgress::chunk { background: $accent; border-radius: 2px; }
QPushButton#rowAction { padding: 3px 12px; font-size: 12px; min-height: 18px; }
QPushButton#rowPrimary { background: $accent; color: $on_accent; border: 1px solid $accent; border-radius: 6px;
    padding: 3px 12px; font-size: 12px; min-height: 18px; font-weight: 600; }
QPushButton#rowPrimary:hover { background: $accent_hover; border-color: $accent_hover; }
QComboBox#rowQuality { font-size: 12px; min-height: 18px; }
QStatusBar { background: $bg; color: $text_muted; font-size: 12px; }
QStatusBar::item { border: none; }
QMenu { background: $surface; border: 1px solid $border_strong; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 6px 28px 6px 12px; border-radius: 4px; }
QMenu::item:selected { background: $hover; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background: $border; margin: 4px 6px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle { background: $scroll; border-radius: 3px; min-width: 24px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: $surface; color: $text; border: 1px solid $border_strong; padding: 5px; }
""")


def is_dark(app):
    return app.styleHints().colorScheme() == Qt.ColorScheme.Dark


def tokens(app):
    return DARK if is_dark(app) else LIGHT


def icon_font(pixel_size):
    font = QFont()
    font.setFamilies(ICON_FAMILIES)
    font.setPixelSize(pixel_size)
    return font


def apply(app):
    colors = tokens(app)
    palette = QPalette()
    for role, name in {
        QPalette.ColorRole.Window: "bg", QPalette.ColorRole.WindowText: "text",
        QPalette.ColorRole.Base: "surface", QPalette.ColorRole.AlternateBase: "hover",
        QPalette.ColorRole.Text: "text", QPalette.ColorRole.Button: "button",
        QPalette.ColorRole.ButtonText: "text", QPalette.ColorRole.Highlight: "accent",
        QPalette.ColorRole.HighlightedText: "on_accent", QPalette.ColorRole.PlaceholderText: "text_muted",
        QPalette.ColorRole.ToolTipBase: "surface", QPalette.ColorRole.ToolTipText: "text",
        QPalette.ColorRole.Link: "accent_text", QPalette.ColorRole.Accent: "accent",
    }.items():
        palette.setColor(role, QColor(colors[name]))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["text_disabled"]))
    app.setPalette(palette)
    app.setStyleSheet(QSS.substitute(colors))


def follow_system(app):
    """Apply now and again whenever Windows switches between light and dark."""
    apply(app)
    if not app.property("vd_theme_watch"):
        app.setProperty("vd_theme_watch", True)
        app.styleHints().colorSchemeChanged.connect(lambda _: apply(app))
