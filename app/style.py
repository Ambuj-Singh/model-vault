import re

from PySide6.QtGui import QColor

THEMES = {
    "Green Phosphor": "#39FF88",
    "Amber Terminal": "#FFB547",
    "Ice Blue": "#8edbff",
}


def tone(base, accent):
    """Keep the contrast of the phosphor palette when changing its hue."""
    color = QColor(base)
    if accent.name() == THEMES["Green Phosphor"].lower():
        return color
    return QColor.fromHsl(accent.hslHue(), color.hslSaturation(), color.lightness())


def style(theme, size):
    accent = THEMES.get(theme, THEMES["Green Phosphor"])
    sheet = (
        """
    QWidget {background:#090d0b;color:#cbd7cf;font-family:Consolas,'Courier New';font-size:%dpt;}
    QMainWindow, QDialog {background:#090d0b;}
    QDialog {border:1px solid ACCENT;}
    QDialog QLabel {background:transparent;}
    QMessageBox QLabel#qt_msgbox_label {padding:14px 8px; color:#e3eee8;}
    QDialog QPushButton {min-width:60px;}
    QPushButton#shortcut {font-family:"Segoe UI Symbol";font-size:12pt;padding:4px 9px;min-width:22px;}
    QLineEdit:focus,QPlainTextEdit:focus,QComboBox:focus,QSpinBox:focus,QPushButton:focus {border:1px solid ACCENT;}
    QTabWidget::pane {border:1px solid #35483e;}
    QTabBar::tab {background:#151f1a;color:#adc1b4;padding:8px 13px;}
    QTabBar::tab:selected {color:ACCENT;border-bottom:2px solid ACCENT;}
    QDialog QTreeView,QDialog QListView,QComboBox QAbstractItemView {background:#101813;selection-background-color:ACCENT;selection-color:#090d0b;}
    QDialog QTextEdit {background:#101813;border:1px solid #405b48;padding:6px;}
    QDialog QToolButton {background:#233029;border:1px solid #405b48;padding:4px;}
    QDialog QToolButton:hover {border-color:ACCENT;}
    QFrame#rail {background:#101813;border-right:1px solid #324638;}
    QFrame#rail QLabel {background:transparent;}
    QFrame#activity {background:#142119;border-bottom:1px solid ACCENT;}
    QLabel#operation {background:transparent;color:ACCENT;font-weight:bold;}
    QFrame#activity QProgressBar::chunk {background:ACCENT;}
    QLabel#brand {color:%s;font-weight:bold;font-size:21pt;background:transparent;}
    QLabel#title {font-weight:bold;font-size:23pt;color:#edf4ed;}
    QLabel#hint {color:#8ca595;}
    QLabel#metric {color:%s;font-size:22pt;font-weight:bold;}
    QLabel#status {background:#101813;color:#a1b5a7;padding:8px;border:1px solid #304236;}
    QPushButton {background:#16231b;border:1px solid #405b48;padding:8px 11px;}
    QPushButton:hover {background:#24392b;border-color:%s;}
    QPushButton:checked,QPushButton#go {background:%s;color:#08140c;font-weight:bold;}
    QPushButton#nav {text-align:left;padding:12px;border:0;background:#101813;color:#aabcaf;font-size:NAVSIZEpt;}
    QPushButton#nav:checked {color:%s;background:#203027;border-left:3px solid %s;padding-left:9px;}
    QPushButton:disabled {color:#617267;}
    QLineEdit,QSpinBox,QComboBox,QPlainTextEdit,QTextBrowser,QListWidget {background:#101813;border:1px solid #3b5241;padding:5px;}
    QTableWidget {background:#0e1511;alternate-background-color:#121b15;gridline-color:#26382b;border:1px solid #314637;selection-background-color:#274331;}
    QHeaderView::section {background:#19251c;color:#9dbba6;text-align:left;padding:7px;border:0;border-bottom:1px solid #405846;}
    QGroupBox {border:1px solid #324a39;margin-top:9px;padding-top:9px;}
    QGroupBox::title {color:#a7c6b1;}
    QProgressBar {border:1px solid #344e3d;background:#101813;color:#e7f2e9;text-align:center;}
    QProgressBar::chunk {background:#367747;width:7px;margin:1px;}
    QToolTip {background:#1e3024;color:white;border:1px solid #405b48;}
    QScrollBar {background:#101813;border:0;}
    QScrollBar:horizontal {height:13px;}
    QScrollBar:vertical {width:13px;}
    QScrollBar::handle {background:#405b48;min-height:22px;min-width:22px;}
    QScrollBar::handle:hover {background:ACCENT;}
    QScrollBar::add-line,QScrollBar::sub-line {width:0;height:0;}
    QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
    QCheckBox::indicator {width:14px;height:14px;border:1px solid #617267;background:#101813;}
    QCheckBox::indicator:checked {background:ACCENT;border:3px solid #405b48;width:10px;height:10px;}
    QTableCornerButton::section {background:#19251c;border:none;}
    QAbstractItemView,QLineEdit,QPlainTextEdit,QTextEdit {selection-background-color:#274331;selection-color:#edf4ed;}
    """.replace("ACCENT", accent)
        .replace("NAVSIZE", str(size + 1))
        .replace("font-size:12pt", "font-size:15pt")
        % (size, accent, accent, accent, accent, accent, accent)
    )
    color = QColor(accent)
    return re.sub(r"#[0-9a-fA-F]{6}", lambda match: tone(match[0], color).name(), sheet)
