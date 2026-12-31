import math
import time

import psutil
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from .icons import symbol
from .storage import human
from .style import tone

COMMANDS = {
    "Select storage": "▣  Storage",
    "Browse vault": "▦  Vault",
    "Discover models": "⌕  Discover",
    "Rescan": "↻  Scan",
    "Cancel scan": "■  Stop scan",
    "Model details": "ⓘ  Details",
    "Edit notes & tags": "✎  Notes & tags",
    "Merge / retry GGUF": "⋈  Merge GGUF",
    "Cancel merge": "■  Stop merge",
    "Toggle favorite": "☆  Favorite",
    "Verify files": "✓  Verify",
    "Open folder": "",
    "Copy path": "⧉",
    "Copy URL": "⧉",
    "Export metadata": "↑  Export",
    "View source": "↗  Source",
    "Use selected drive": "✓  Use drive",
    "Browse folder": "…  Browse",
    "Refresh devices": "↻",
    "Scan library": "⌕  Scan library",
    "Scan entire drive": "⌕  Scan drive",
    "Switch library": "⇄  Switch",
    "Direct HTTPS": "+  URL",
    "Resume / retry": "▶  Resume",
    "Pause": "Ⅱ  Pause",
    "Cancel": "×  Cancel",
    "Priority +": "↑",
    "Resume all": "▶  Resume all",
    "Pause all": "Ⅱ  Pause all",
    "Verify": "✓  Verify",
    "Remove": "−  Remove",
    "Search": "⌕  Search",
    "Inspect repository": "ⓘ  Details",
    "Inspect source": "↗  Inspect",
    "Previous": "←",
    "Next": "→",
    "Queue selected variant": "+  Queue",
    "Save settings": "✓  Save",
    "Skip startup": "Skip",
    "Remove saved token": "×  Remove token",
}


def button(text, fn, primary=False):
    b = QPushButton(COMMANDS.get(text, text))
    if text in COMMANDS:
        b.setAccessibleName(text)
        b.setToolTip(text)
        if text == "Open folder":
            b.setIconSize(QSize(21, 21))
            b.setIcon(
                symbol(
                    text,
                    QColor(
                        QApplication.instance().property("vaultAccent") or "#39ff88"
                    ),
                )
            )
        if len(b.text()) <= 1:
            b.setObjectName("shortcut")
            b.setMinimumWidth(40)
    b.clicked.connect(lambda _=False: fn())
    if primary:
        b.setObjectName("go")
    return b


def label(text="", role=""):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(role)
    return w


def line(layout, *widgets):
    row = QHBoxLayout()
    for w in widgets:
        row.addWidget(w)
    layout.addLayout(row)
    return row


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setAlternatingRowColors(True)
    t.verticalHeader().hide()
    t.horizontalHeader().setStretchLastSection(True)
    t.verticalHeader().setDefaultSectionSize(36)
    return t


def fill(t, rows):
    old = t.currentRow()
    t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for col, val in enumerate(row):
                item = QTableWidgetItem(str(val))
                item.setToolTip(str(val))
                t.setItem(i, col, item)
        if 0 <= old < len(rows):
            t.selectRow(old)
        if rows and not t.property("sized"):
            t.resizeColumnsToContents()
            for i in range(t.columnCount()):
                t.setColumnWidth(i, min(350, t.columnWidth(i)))
            t.setProperty("sized", True)
    finally:
        t.setUpdatesEnabled(True)


def refresh_downloads(t, jobs, rows):
    """Refresh measurements without refocusing a cell or moving the viewport."""
    current = t.currentRow()
    column = t.currentColumn()
    selected = t.item(current, 0) if current >= 0 else None
    selected_id = selected.data(Qt.UserRole) if selected else None
    horizontal = t.horizontalScrollBar()
    vertical = t.verticalScrollBar()
    x, y = horizontal.value(), vertical.value()
    t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(jobs))
        target = -1
        for i, (job, row) in enumerate(zip(jobs, rows)):
            for col, value in enumerate(row):
                item = t.item(i, col)
                if item is None:
                    item = QTableWidgetItem()
                    t.setItem(i, col, item)
                if item.text() != str(value):
                    item.setText(str(value))
                    item.setToolTip(str(value))
            t.item(i, 0).setData(Qt.UserRole, job["id"])
            if job["id"] == selected_id:
                target = i
            meter = t.cellWidget(i, 2)
            if meter is None:
                meter = QProgressBar()
                t.setCellWidget(i, 2, meter)
            meter.setValue(int(row[2].rstrip("%")))
        if rows and not t.property("sized"):
            t.resizeColumnsToContents()
            for col in range(t.columnCount()):
                t.setColumnWidth(col, min(350, t.columnWidth(col)))
            t.setProperty("sized", True)
        if selected_id and target != current:
            t.setCurrentCell(target, column)
        horizontal.setValue(x)
        vertical.setValue(y)
    finally:
        t.setUpdatesEnabled(True)


class NetworkRate:
    """Sample received bytes per adapter, ignoring resets and new interfaces."""

    def __init__(self):
        self.previous = {}
        self.last_time = time.monotonic()

    def sample(self):
        try:
            counters = psutil.net_io_counters(pernic=True, nowrap=False)
        except (OSError, psutil.Error):
            counters = {}
        now = time.monotonic()
        elapsed = now - self.last_time
        self.last_time = now
        previous = self.previous
        self.previous = {name: c.bytes_recv for name, c in counters.items()}
        common = previous.keys() & self.previous.keys()
        if not common or elapsed <= 0:
            return None
        return (
            sum(max(0, self.previous[name] - previous[name]) for name in common)
            / elapsed
        )


class Graph(QWidget):
    def __init__(self, title, *, horizontal=False):
        super().__init__()
        self.title = title
        self.horizontal = horizontal
        self.available = True
        self.values = [0]
        self.accent = QColor("#39ff88")
        self.phase = 0.0
        self.last_frame = time.monotonic()
        self.animation = QTimer(self)
        self.animation.timeout.connect(self.advance)
        self.setMinimumHeight(108)
        self.setMaximumHeight(145)

    def showEvent(self, event):
        super().showEvent(event)
        self.last_frame = time.monotonic()
        self.animation.start(75)

    def hideEvent(self, event):
        self.animation.stop()
        super().hideEvent(event)

    def advance(self):
        now = time.monotonic()
        speed = min(15, math.log2(1 + self.values[-1] / 65536))
        self.phase += min(now - self.last_frame, 0.25) * (9 + 9 * speed)
        self.last_frame = now
        self.update()

    def push(self, n):
        self.available = n is not None
        self.values = (self.values + [n or 0])[-90:]
        self.update()

    def streams(self, width, height):
        if self.horizontal:
            for row, y in enumerate(range(13, height, 16)):
                spacing = 175 + row % 3 * 27
                offset = int(self.phase * (0.6 + (row * 7 % 13) / 12) + row * 71)
                for head in range(width - offset % spacing, -112, -spacing):
                    for tail in range(8):
                        yield head + tail * 14, y, row, tail
        else:
            for col, x in enumerate(range(0, width, 16)):
                head = int(self.phase * (0.6 + (col * 7 % 13) / 12) + col * 71) % (
                    height + 108
                )
                for tail in range(8):
                    yield x, head - tail * 14, col, tail

    def paintEvent(self, event):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), tone("#09110e", self.accent))
        p.setFont(QFont("Consolas", 9))
        glyphs = "013579ABCDEFXZ/:+=<>"
        left = 162
        for x, y, lane, tail in self.streams(w - left, h):
            if 0 <= x < w - left and 0 < y < h:
                ink = QColor(self.accent)
                ink.setAlpha(max(10, (155 if self.values[-1] else 92) - tail * 17))
                p.setPen(ink)
                p.drawText(
                    left + x,
                    y,
                    glyphs[
                        (lane * 31 + tail * 17 + int(self.phase / 16)) % len(glyphs)
                    ],
                )
        p.setPen(self.accent)
        p.drawText(15, 27, self.title)
        p.setFont(QFont("Consolas", 15, QFont.Bold))
        p.drawText(15, 56, human(self.values[-1]) + "/s" if self.available else "—")
        p.setPen(QPen(self.accent, 2))
        peak = max(1, *self.values)
        points = [
            (
                w - int((len(self.values) - i - 1) * w / 89) - 1,
                h - 3 - int(v / peak * (h // 4)),
            )
            for i, v in enumerate(self.values)
        ]
        for a, b in zip(points, points[1:]):
            p.drawLine(*a, *b)
