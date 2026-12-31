import json
import os
import platform
import shutil
import socket
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
from PySide6.QtCore import QEvent, QFileSystemWatcher, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .db import now
from .discovery import Discovery
from .downloads import Engine
from .hardware import devices
from .icons import brand_icon, symbol
from .panels import Panels
from .scanner import inventory, scan
from .storage import human, identity
from .style import THEMES, style
from .widgets import button, fill, label, refresh_downloads, table

NAV = [
    "Dashboard",
    "My Vault",
    "Discover Models",
    "Abliterated Models",
    "Downloads",
    "Storage Manager",
    "Activity Logs",
    "Settings",
]


class Scanlines(QWidget):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(QColor(0, 0, 0, 24))
        for y in range(0, self.height(), 4):
            p.drawLine(0, y, self.width(), y)


class Window(QMainWindow, Panels, Discovery):
    def __init__(self, db):
        super().__init__()
        if os.name == "nt":
            for name in ("consola.ttf", "consolab.ttf", "seguisym.ttf"):
                font = Path(os.environ.get("WINDIR") or "C:/Windows") / "Fonts" / name
                if font.is_file():
                    QFontDatabase.addApplicationFont(str(font))
        self.db = db
        self.engine = Engine(db)
        self.pool = ThreadPoolExecutor(max_workers=5)
        self.pending = []
        self.quiet_tasks = set()
        self.scan_detail = ""
        self.rescan_needed = False
        self.refresh_jobs = True
        self.shutdown = threading.Event()
        self.last_error = ""
        self.scanning = False
        self.merging = False
        self.merge_stop = threading.Event()
        self.merge_progress = ("", 0)
        self.merge_attempted = set()
        self.cancel = threading.Event()
        self.root = None
        self.vault = db.get("default_vault")
        self.models = []
        self.devices = []
        self.jobs_view = []
        self.seen_complete = None
        self.was_connected = False
        self.resume_on_close = []
        self.online = "Checking"
        self.last_sync = "Never"
        self.next_scan = 0
        self.clock = 0
        self.watch = QFileSystemWatcher(self)
        self.changed = QTimer(self)
        self.changed.setSingleShot(True)
        self.watch.directoryChanged.connect(lambda _: self.changed.start(1800))
        self.changed.timeout.connect(self.changed_on_disk)
        self.closing = False
        self.setWindowTitle("MODEL VAULT  /  1.1 Beta")
        self.resize(1240, 790)
        frame = QWidget()
        self.setCentralWidget(frame)
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.top = label("MODEL VAULT   /   1.1 Beta", "status")
        self.top.setWordWrap(True)
        outer.addWidget(self.top)
        self.activity = QFrame()
        self.activity.setObjectName("activity")
        row = QHBoxLayout(self.activity)
        row.setContentsMargins(14, 7, 14, 7)
        self.loader = QProgressBar()
        self.loader.setRange(0, 0)
        self.loader.setFixedSize(124, 12)
        self.activity_text = label("", "operation")
        self.activity_text.setWordWrap(True)
        self.stop_scan = button("Cancel scan", self.cancel_scan)
        row.addWidget(self.loader)
        row.addWidget(self.activity_text, 1)
        row.addWidget(self.stop_scan)
        self.activity.hide()
        outer.addWidget(self.activity)
        self.feedback_timer = QTimer(self)
        self.feedback_timer.setSingleShot(True)
        self.feedback_timer.timeout.connect(self.activity.hide)
        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setMinimumWidth(242)
        side = QVBoxLayout(rail)
        side.setContentsMargins(12, 20, 12, 14)
        branding = QHBoxLayout()
        branding.setSpacing(8)
        self.mark = label("", "logo")
        self.mark.setFixedSize(68, 68)
        branding.addWidget(self.mark)
        branding.addWidget(label("MODEL\nVAULT", "brand"))
        branding.addStretch()
        side.addLayout(branding)
        side.addSpacing(18)
        self.nav = {}
        self.group = QButtonGroup(self)
        for name in NAV:
            b = button("  " + name, lambda name=name: self.navigate(name))
            b.setIconSize(QSize(21, 21))
            b.setAccessibleName(name)
            b.setObjectName("nav")
            b.setCheckable(True)
            self.group.addButton(b)
            self.nav[name] = b
            side.addWidget(b)
        side.addStretch()
        self.host = label(
            f"{platform.machine()}  /  {psutil.cpu_count(logical=False) or '?'} cores\n{human(psutil.virtual_memory().total)} RAM",
            "hint",
        )
        side.addWidget(self.host)
        cpu, gpus = devices()
        self.host.setToolTip(
            cpu + "\n" + "\n".join(g["name"] + " / " + human(g["vram"]) for g in gpus)
        )
        body.addWidget(rail, 0)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.bottom = label("Initializing", "status")
        self.bottom.setWordWrap(True)
        outer.addWidget(self.bottom)
        self.dashboard()
        self.library()
        self.discover_page(False)
        self.discover_page(True)
        self.downloads_page()
        self.storage_page()
        logs = self.page("Activity Logs")
        self.log_table = table(["Time (UTC)", "Event"])
        logs.addWidget(self.log_table)
        self.settings_page()
        self.overlay = Scanlines(frame)
        self.overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.last_click = 0.0
        self.click_file = str(
            Path(__file__).resolve().parents[1] / "assets/electron.wav"
        )
        QApplication.instance().installEventFilter(self)
        self.theme()
        self.navigate("Dashboard")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(500)
        self.detect()
        self.db.write(
            "DELETE FROM logs WHERE at < strftime('%Y-%m-%d', 'now', ?)",
            (f"-{self.db.get('retention', 30)} days",),
        )
        if self.vault:
            try:
                self.attach_saved(self.vault, quiet=True)
            except (sqlite3.Error, OSError, ValueError) as exc:
                self.db.log(f"Library unavailable: {exc}")
                self.vault = None
                self.root = None
                self.navigate("Storage Manager")
                QTimer.singleShot(
                    0,
                    lambda error=str(exc): self.notice(
                        "Could not open the saved library.\n" + error
                    ),
                )
        if self.db.get("boot", True):
            QTimer.singleShot(0, self.boot)

    def boot(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Terminal startup")
        layout = QVBoxLayout(dlg)
        layout.addWidget(label("▦ MODEL VAULT", "brand"))
        msg = label("Opening local state database…")
        layout.addWidget(msg)
        layout.addWidget(button("Skip startup", dlg.accept))
        QTimer.singleShot(350, lambda: msg.setText("Storage manager ready."))
        QTimer.singleShot(850, dlg.accept)
        dlg.exec()

    def theme(self):
        accent = QColor(THEMES.get(self.db.get("theme"), "#39ff88"))
        app = QApplication.instance()
        app.setProperty("vaultAccent", accent.name())
        palette = app.palette()
        palette.setColor(QPalette.Highlight, accent)
        palette.setColor(QPalette.HighlightedText, Qt.black)
        palette.setColor(QPalette.Link, accent)
        app.setPalette(palette)
        self.logo = brand_icon(accent)
        app.setWindowIcon(self.logo)
        self.setWindowIcon(self.logo)
        self.mark.setPixmap(self.logo.pixmap(68, 68))
        for name, b in self.nav.items():
            b.setIcon(symbol(name, accent))
        for b in self.findChildren(QPushButton):
            if b.accessibleName() == "Open folder":
                b.setIcon(symbol("Open folder", accent))
        self.graph.accent = accent
        self.network_graph.accent = accent
        self.click_sound = self.db.get("click_sound", True)
        self.caption(self)
        QApplication.instance().setStyleSheet(
            style(self.db.get("theme", "Green Phosphor"), self.db.get("font", 11))
        )
        self.overlay.setVisible(self.db.get("crt", False))
        self.overlay.raise_()

    def caption(self, window):
        accent = self.graph.accent
        if os.name == "nt" and QApplication.platformName() == "windows":
            import ctypes
            from ctypes import wintypes

            for attr, color in (
                (34, accent.darker(280)),
                (35, accent.darker(850)),
                (36, accent),
            ):
                rgb = wintypes.DWORD(
                    color.red() | color.green() << 8 | color.blue() << 16
                )
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    wintypes.HWND(int(window.winId())),
                    attr,
                    ctypes.byref(rgb),
                    ctypes.sizeof(rgb),
                )

    def play_click(self):
        if os.name == "nt":
            import winsound

            try:
                winsound.PlaySound(
                    self.click_file,
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                )
            except RuntimeError:
                pass

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Show and isinstance(obj, QDialog):
            self.caption(obj)
        if (
            kind
            in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.KeyPress)
            and isinstance(obj, QWidget)
            and obj.isEnabled()
            and self.click_sound
        ):
            if kind == QEvent.KeyPress:
                trigger = (
                    isinstance(obj, QAbstractButton)
                    and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter)
                    and not event.isAutoRepeat()
                )
            else:
                trigger = event.button() == Qt.LeftButton
            now = time.monotonic()
            if trigger and now - self.last_click > 0.01:
                self.last_click = now
                self.play_click()
        return super().eventFilter(obj, event)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "overlay"):
            self.overlay.setGeometry(self.centralWidget().rect())

    def page(self, name):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(11)
        layout.addWidget(label(name, "title"))
        self.stack.addWidget(w)
        return layout

    def navigate(self, name):
        self.stack.setCurrentIndex(NAV.index(name))
        if name == "Downloads":
            self.refresh_jobs = True
        if name == "Storage Manager":
            self.detect(quiet=True)
        self.nav[name].setChecked(True)
        if name == "Activity Logs":
            fill(
                self.log_table,
                [
                    (r["at"], r["message"])
                    for r in self.db.rows(
                        "SELECT * FROM logs ORDER BY rowid DESC LIMIT 500"
                    )
                ],
            )

    def ask(self, msg):
        return self.prompt(msg, True)

    def notice(self, msg):
        self.prompt(msg, False)

    def prompt(self, msg, confirm):
        dialog = QMessageBox(self)
        dialog.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        dialog.setWindowTitle("MODEL VAULT")
        dialog.setIconPixmap(self.logo.pixmap(44, 44))
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(str(msg))
        dialog.setStandardButtons(
            QMessageBox.Yes | QMessageBox.No if confirm else QMessageBox.Ok
        )
        dialog.setDefaultButton(QMessageBox.No if confirm else QMessageBox.Ok)
        dialog.button(QMessageBox.Yes if confirm else QMessageBox.Ok).setObjectName(
            "go"
        )
        result = dialog.exec()
        dialog.deleteLater()
        return result == QMessageBox.Yes

    def safe(self, fn):
        try:
            return fn()
        except Exception as exc:
            self.notice(str(exc))

    def feedback(self, message=""):
        titles = [
            title for title, future, _ in self.pending if future not in self.quiet_tasks
        ]
        self.feedback_timer.stop()
        if not titles and not message:
            self.activity.hide()
            return
        self.loader.setVisible(bool(titles))
        self.stop_scan.setVisible(self.scanning)
        self.stop_scan.setEnabled(not self.cancel.is_set())
        if self.scanning:
            titles.append(
                "Stopping scan…" if self.cancel.is_set() else self.scan_detail
            )
        self.activity_text.setText(
            "   ·   ".join(dict.fromkeys([*titles, *([message] if message else [])]))
        )
        self.activity.show()
        if not titles:
            self.feedback_timer.start(3200)

    def cancel_scan(self):
        if self.scanning:
            self.cancel.set()
            self.feedback()
        else:
            self.feedback("No scan running")

    def task(self, title, fn, callback, quiet=False):
        if self.closing:
            return
        future = self.pool.submit(fn)
        self.pending.append((title, future, callback))
        if quiet:
            self.quiet_tasks.add(future)
        else:
            self.feedback()

    def connected(self):
        return bool(self.root and self.vault and identity(self.root) == self.vault)

    def require_storage(self):
        if not self.connected():
            raise ValueError(
                "Connect and select the intended vault in Storage Manager."
            )

    def attach_saved(self, key, quiet=False):
        info = self.db.get("libraries", {}).get(key)
        if not info or self.scanning or self.merging or self.engine.work:
            if not quiet:
                self.feedback(
                    "Finish the current scan, merge or transfer before switching libraries."
                )
            return
        paths = [Path(info["path"])]
        paths.extend(
            Path(d["root"]) / info["relative"]
            for d in self.devices
            if d["id"] == info["volume"]
        )
        root = next((p for p in paths if identity(p) == key), None)
        if not root:
            if not quiet:
                self.notice("This vault is disconnected.")
            return
        models = inventory(root)
        self.root, self.vault = root, key
        self.was_connected = False
        self.db.set("default_vault", key)
        libs = self.db.get("libraries", {})
        libs[key]["path"] = str(root)
        self.db.set("libraries", libs)
        self.refresh_saved()
        self.models = models
        self.watch_models()
        self.refresh_space()
        self.show_library()
        self.last_sync = max((r["last_scan"] for r in self.models), default="Never")
        self.storage_info.setText(f"{root}   /   {len(self.models)} indexed models")
        self.seen_complete = None
        self.db.log(f"Connected   {root}")
        if self.db.get("auto_scan", True):
            self.scan()
        else:
            from .scanner import export

            export(root, self.models)

    def scan(self, start=None):
        self.require_storage()
        if self.scanning or self.merging:
            self.feedback("Already busy")
            return
        self.scanning = True
        self.scan_detail = "Reading folders…"
        self.cancel = threading.Event()
        root = self.root

        def progress(detail):
            self.scan_detail = detail

        def work():
            sources = {}
            for j in self.engine.jobs(self.vault):
                meta = json.loads(j["meta"])
                if j["status"] == "Complete" or meta.get("multipart"):
                    sources[j["dest"].casefold()] = {
                        **meta,
                        "dest": j["dest"],
                        "download_status": j["status"],
                        "expected_size": j["size"],
                        "url": j["url"],
                        "sha256": j["sha"]
                        or (j["digest"] if j["status"] == "Complete" else "Unknown"),
                        "published_checksum": bool(j["sha"]),
                        "download_date": j["stamp"],
                        "revision": j["revision"] or "Unknown",
                    }
            default = root.parent
            if default == Path(default.anchor):
                default = [
                    root,
                    *[
                        default / name
                        for name in (
                            "AI",
                            "models",
                            "LM Studio",
                            ".lmstudio",
                            ".ollama",
                            "huggingface",
                        )
                        if (default / name).is_dir()
                    ],
                ]
            return scan(root, start or default, self.cancel, sources, progress)

        def loaded(records):
            if records is None or not self.connected():
                message = (
                    "Scan cancelled"
                    if self.connected()
                    else "Scan interrupted • storage disconnected"
                )
                self.db.log(message)
                self.feedback(message)
                return
            if records is not None and self.connected():
                self.models = records
                self.last_sync = now()
                self.show_library()
                self.watch_models()
                self.storage_info.setText(f"{root}   /   {len(records)} indexed models")
                self.db.log(f"Indexed {len(records)} models")
                self.feedback(
                    f"Scan complete   ·   {len(records)} entries   ·   {self.scan_detail}"
                )
                if self.db.get("auto_merge", False) and not self.closing:
                    for r in records:
                        if (
                            r.get("multipart")
                            and not r.get("merged_path")
                            and r["status"] == "Available"
                            and (self.vault, r["id"]) not in self.merge_attempted
                            and all(
                                f["download_status"] == "Complete" for f in r["files"]
                            )
                        ):
                            self.start_merge(r)
                            break

        self.task("Scanning library", work, loaded)
        self.next_scan = time.monotonic() + self.db.get("scan_minutes", 15) * 60

    def changed_on_disk(self):
        if self.closing or not self.db.get("auto_scan", True) or not self.connected():
            return
        if self.scanning:
            self.changed.start(1800)
        else:
            self.scan()

    def watch_models(self):
        directories = {
            self.root / "models",
            self.root / "downloads/incomplete",
            *(self.root / "models").glob("*"),
        }
        directories.update(
            (self.root / f["path"]).parent
            for r in self.models
            for f in r["files"]
            if r.get("format") != "PARTIAL"
        )
        paths = {
            str(p.resolve())
            for p in directories
            if p.is_dir() and p.resolve() != self.root
        }
        current = set(self.watch.directories())
        if current - paths:
            self.watch.removePaths(list(current - paths))
        if paths - current:
            self.watch.addPaths(list(paths - current))

    def poll(self):
        try:
            self.tick()
            self.last_error = ""
        except (OSError, sqlite3.Error, ValueError) as exc:
            message = f"Refresh interrupted • {exc}"
            self.bottom.setText(message)
            if self.last_error != message:
                self.last_error = message
                self.feedback(message)

    def refresh_space(self):
        usage = None
        if self.connected():
            try:
                usage = shutil.disk_usage(self.root)
            except OSError:
                pass
        self.meter.setVisible(bool(usage))
        free = "—"
        if usage:
            free = human(usage.free)
            self.meter.setValue(round(100 * usage.used / max(1, usage.total)))
            self.metrics[3].setToolTip(f"{usage.free:,} bytes available")
            mounts = [
                (i, d)
                for i, d in enumerate(self.devices)
                if self.root.is_relative_to(Path(d["root"]))
            ]
            if mounts:
                i, d = max(mounts, key=lambda pair: len(pair[1]["root"]))
                d.update(free=usage.free, total=usage.total)
                for col, n in enumerate((usage.total, usage.used, usage.free), 4):
                    item = self.device_table.item(i, col)
                    if item:
                        item.setText(human(n))
                        item.setToolTip(f"{n:,} bytes")
                meter = self.device_table.cellWidget(i, 7)
                if meter:
                    meter.setValue(self.meter.value())
                self.device_table.item(i, 8).setText(str(len(self.models)))
        else:
            self.metrics[3].setToolTip("")
        self.metrics[3].setText(free)
        speed = sum(list(self.engine.speeds.values()))
        active = sum(j["status"] == "Running" for j in self.jobs_view)
        self.top.setText(
            f" MODEL VAULT  /  1.1 Beta    {self.root or 'No vault selected'}    {free} free    Network {self.online}    ↓ {active}   {human(speed)}/s"
        )

    def tick(self):
        self.clock += 1
        if self.scanning and not self.closing:
            self.feedback()
        if self.merging:
            stage, value = self.merge_progress
            self.merge_label.setText(stage)
            self.merge_meter.setValue(value)
            self.feedback(f"{stage}  {value}%")
        for item in list(self.pending):
            title, future, callback = item
            if future.done() and item in self.pending:
                self.pending.remove(item)
                quiet = future in self.quiet_tasks
                self.quiet_tasks.discard(future)
                if title == "Scanning library":
                    self.scanning = False
                if self.closing:
                    continue
                try:
                    result = future.result()
                    if not quiet:
                        self.feedback(title + " • Done")
                    callback(result)
                except Exception as exc:
                    # Provider exception text may contain a redirected or signed URL.
                    message = (
                        type(exc).__name__
                        if title
                        in (
                            "Searching repositories",
                            "Reading repository metadata",
                            "Reading release assets",
                        )
                        else str(exc)
                    )
                    self.feedback(f"{title} failed • {message}")
                    self.db.log(f"{title} failed: {message}")
                    if not quiet:
                        self.notice(f"{title} failed.\n{message}")
        if self.closing:
            if not self.pending and not any(
                t.is_alive() for t, _ in self.engine.work.values()
            ):
                if self.db.get("auto_resume", True):
                    for key in self.resume_on_close:
                        self.db.write(
                            "UPDATE jobs SET status='Queued' WHERE id=? AND status='Paused'",
                            (key,),
                        )
                self.timer.stop()
                self.pool.shutdown(wait=False)
                self.close()
            return
        connected = self.connected()
        if self.rescan_needed and connected and not self.scanning and not self.merging:
            self.rescan_needed = False
            self.scan(self.root / "downloads/incomplete")
        if self.was_connected and not connected:
            self.db.write(
                "UPDATE jobs SET status='Waiting for storage' WHERE vault=? AND status='Queued'",
                (self.vault,),
            )
            self.cancel.set()
            self.merge_stop.set()
        if connected and not self.was_connected:
            waiting = self.db.rows(
                "SELECT id FROM jobs WHERE vault=? AND status='Waiting for storage'",
                (self.vault,),
            )
            self.was_connected = True
            if waiting and self.ask(
                f"Vault reconnected. Resume {len(waiting)} waiting transfer(s)?"
            ):
                self.db.write(
                    "UPDATE jobs SET status='Queued',wake=0 WHERE vault=? AND status='Waiting for storage'",
                    (self.vault,),
                )
        self.was_connected = connected
        self.engine.tick(self.root, self.vault)
        if self.clock % 2 == 0 or self.refresh_jobs:
            self.refresh_jobs = False
            jobs = self.engine.jobs(self.vault)
            self.jobs_view = jobs
            speed = sum(list(self.engine.speeds.values()))
            active = sum(j["status"] == "Running" for j in jobs)
            self.graph.push(speed)
            self.network_graph.push(self.network_rate.sample())
            self.refresh_space()
            for metric, value in zip(
                self.metrics,
                [
                    len(self.models),
                    human(sum(r["size"] for r in self.models)),
                    active,
                ],
            ):
                metric.setText(str(value))
            formats = Counter(r["format"] for r in self.models)
            q = Counter(j["status"] for j in jobs)
            duplicate_count = 0
            duplicate_size = 0
            hashes = set()
            for r in self.models:
                for f in r["files"]:
                    fingerprint = f.get("fingerprint", "Unknown")
                    if f["present"] and fingerprint != "Unknown":
                        if fingerprint in hashes:
                            duplicate_count += 1
                            duplicate_size += f["size"]
                        hashes.add(fingerprint)

            def counts(key):
                return (
                    " · ".join(
                        f"{k} ({n})"
                        for k, n in Counter(
                            str(r.get(key, "Unknown")) for r in self.models
                        ).most_common(6)
                    )
                    or "—"
                )

            self.distribution.setText(
                "Formats   "
                + ("  ·  ".join(f"{k} {v}" for k, v in formats.items()) or "—")
                + "\nQueue     "
                + ("  ·  ".join(f"{k} {v}" for k, v in q.items()) or "Empty")
                + f"\nDuplicates   {duplicate_count} files / {human(duplicate_size)}     Favorites   {sum(r['favorite'] for r in self.models)}"
                + "\nParameters   "
                + counts("parameters")
                + "     Origin   "
                + counts("country")
            )
            rows = []
            for j in jobs:
                rate = self.engine.speeds.get(j["id"], 0)
                remain = max(0, j["size"] - j["done"]) if j["size"] >= 0 else -1
                progress = round(100 * j["done"] / j["size"]) if j["size"] > 0 else 0
                rows.append(
                    (
                        j["dest"],
                        j["status"],
                        f"{progress}%",
                        human(j["done"]) + " / " + human(j["size"]),
                        human(remain),
                        human(rate) + "/s",
                        f"{remain / rate:.0f}s" if rate and remain >= 0 else "—",
                        j["retries"],
                        j["repo"] or "HTTPS",
                        j["error"],
                        human(self.engine.averages.get(j["id"], 0)) + "/s",
                    )
                )
            if self.stack.currentIndex() == 4:
                refresh_downloads(self.jobs_table, jobs, rows)
            completed = tuple(
                (j["id"], j["stamp"]) for j in jobs if j["status"] == "Complete"
            )
            if (
                connected
                and not self.scanning
                and (
                    (self.seen_complete is not None and completed != self.seen_complete)
                    or self.db.get("auto_scan", True)
                    and time.monotonic() >= self.next_scan
                )
            ):
                self.seen_complete = completed
                self.scan()
            if not self.scanning or self.seen_complete is None:
                self.seen_complete = completed
            self.bottom.setText(
                "  "
                + (
                    self.pending[-1][0]
                    if self.pending
                    else "Transferring"
                    if active
                    else "Ready"
                )
                + "     /     SQLite ready     /     Sync "
                + self.last_sync
                + "     /     "
                + ("Storage connected" if connected else "Storage offline")
            )
        if self.clock % (6 if self.stack.currentIndex() == 5 else 30) == 0:
            self.detect(quiet=True)
        if self.clock % 120 == 1:

            def network():
                try:
                    with socket.create_connection(("huggingface.co", 443), timeout=3):
                        return "online"
                except OSError:
                    return "unreachable"

            self.task(
                "Checking network",
                network,
                lambda v: setattr(self, "online", v),
                quiet=True,
            )

    def closeEvent(self, event):
        if self.timer.isActive() and (
            self.pending or any(t.is_alive() for t, _ in self.engine.work.values())
        ):
            if not self.closing:
                self.resume_on_close = list(self.engine.work)
            self.closing = True
            self.shutdown.set()
            self.stop_scan.hide()
            self.loader.show()
            self.feedback_timer.stop()
            self.activity_text.setText(
                "Stopping background tasks and saving transfers…"
            )
            self.activity.show()
            for _, future, _ in self.pending:
                future.cancel()
            self.merge_stop.set()
            self.cancel.set()
            for _, stop in self.engine.work.values():
                stop.set()
            self.bottom.setText("Saving partial transfers and closing workers…")
            event.ignore()
        else:
            self.closing = True
            self.watch.blockSignals(True)
            QApplication.instance().removeEventFilter(self)
            self.timer.stop()
            self.changed.stop()
            super().closeEvent(event)
