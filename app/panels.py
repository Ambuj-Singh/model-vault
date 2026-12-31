import json
import os
import threading
from pathlib import Path

import psutil
from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QInputDialog,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import providers
from .db import connect
from .hardware import devices as hardware
from .multipart import merge
from .scanner import checksum, export
from .storage import atomic, human, identity, initialize, inside, volume, volumes
from .style import THEMES
from .widgets import Graph, NetworkRate, button, fill, label, line, table


class Panels:
    def dashboard(self):
        layout = self.page("Dashboard")
        self.metrics = []
        boxes = []
        for name in (
            "Local models",
            "Model storage",
            "Active transfers",
            "Available space",
        ):
            box = QGroupBox(name)
            metric = label("—", "metric")
            QVBoxLayout(box).addWidget(metric)
            self.metrics.append(metric)
            boxes.append(box)
        line(layout, *boxes)
        self.meter = QProgressBar()
        self.meter.setFormat("Storage utilization  %p%")
        layout.addWidget(self.meter)
        self.graph = Graph("TRANSFER SPEED", horizontal=True)
        self.graph.setToolTip("Combined transfer speed of MODEL VAULT downloads")
        self.network_graph = Graph("NETWORK DOWNLOAD")
        self.network_graph.setToolTip(
            "Incoming traffic across this computer’s network adapters, including MODEL VAULT"
        )
        self.network_rate = NetworkRate()
        self.network_graph.push(self.network_rate.sample())
        meters = line(layout, self.graph, self.network_graph)
        meters.setStretch(0, 1)
        meters.setStretch(1, 1)
        self.distribution = label("", "hint")
        self.distribution.setWordWrap(True)
        layout.addWidget(self.distribution)
        layout.addWidget(label("Recent library activity"))
        self.recent = table(["Model", "Format", "Size", "Availability"])
        layout.addWidget(self.recent)
        line(
            layout,
            button("Select storage", lambda: self.navigate("Storage Manager"), True),
            button("Browse vault", lambda: self.navigate("My Vault")),
            button("Discover models", lambda: self.navigate("Discover Models")),
        )

    def library(self):
        layout = self.page("My Vault")
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter library by name, format or tag")
        self.favs = QCheckBox("Favorites")
        line(
            layout,
            self.filter,
            self.favs,
            button("Rescan", self.scan),
            button("Cancel scan", self.cancel_scan),
        )
        self.inventory_table = table(
            ["Model", "Format", "Size", "Status", "Integrity", "Favorite"]
        )
        layout.addWidget(self.inventory_table)
        self.filter.textChanged.connect(self.show_library)
        self.favs.toggled.connect(self.show_library)
        self.inventory_table.cellDoubleClicked.connect(lambda *_: self.model_details())
        line(
            layout,
            button("Model details", self.model_details, True),
            button("Edit notes & tags", self.annotate),
            button(
                "Merge / retry GGUF", lambda: self.start_merge(self.selected_model())
            ),
        )
        self.merge_label = label("GGUF shards are retained after merging.", "hint")
        self.merge_meter = QProgressBar()
        self.merge_meter.setMaximumWidth(165)
        self.cancel_merge = button("Cancel merge", lambda: self.merge_stop.set())
        self.cancel_merge.setEnabled(False)
        line(layout, self.merge_label, self.merge_meter, self.cancel_merge)

    def start_merge(self, record):
        self.require_storage()
        if self.merging or self.scanning:
            return self.notice("Wait for the current scan or merge to finish.")
        if not record.get("multipart") or record["status"] != "Available":
            return self.notice("Select a complete multipart GGUF model.")
        if record.get("merged_path") and (self.root / record["merged_path"]).is_file():
            return self.notice(
                "Verified merge already exists at " + record["merged_path"]
            )
        root = self.root
        self.merging = True
        self.merge_attempted.add((self.vault, record["id"]))
        self.merge_stop = threading.Event()
        self.cancel_merge.setEnabled(True)

        def report(stage, percent):
            self.merge_progress = (stage, percent)

        report("Preparing " + record["name"], 0)

        def work():
            try:
                result = merge(root, record, self.merge_stop, report)
                return True, "Verified: " + result["merged_path"]
            except Exception as exc:
                return False, str(exc)

        def finished(result):
            self.merging = False
            self.cancel_merge.setEnabled(False)
            ok, msg = result
            self.merge_meter.setValue(100 if ok else 0)
            self.merge_label.setText(msg)
            self.merge_label.setToolTip(msg)
            self.db.log("GGUF merge: " + msg)
            if ok and self.connected() and not self.closing:
                self.scan()
            elif not ok and not self.closing:
                self.notice(msg)

        self.task("Merging GGUF", work, finished)

    def show_library(self):
        self.visible_models = [
            r
            for r in self.models
            if (not self.favs.isChecked() or r["favorite"])
            and self.filter.text().lower()
            in str([r["name"], r["format"], r["tags"]]).lower()
        ]
        fill(
            self.inventory_table,
            [
                (
                    r["name"],
                    r["format"],
                    human(r["size"]),
                    r["status"],
                    r["integrity"],
                    "★" if r["favorite"] else "",
                )
                for r in self.visible_models
            ],
        )
        fill(
            self.recent,
            [
                (r["name"], r["format"], human(r["size"]), r["status"])
                for r in sorted(
                    self.models,
                    key=lambda r: (
                        r.get("download_date", "Unknown") != "Unknown",
                        r.get("download_date", ""),
                        r["last_scan"],
                    ),
                    reverse=True,
                )[:10]
            ],
        )

    def selected_model(self):
        idx = self.inventory_table.currentRow()
        if idx < 0 or idx >= len(self.visible_models):
            raise ValueError("Select a model in My Vault.")
        return self.visible_models[idx]

    def annotate(self, favorite=False):
        r = self.selected_model()
        if self.scanning:
            return self.notice("Wait for the current scan to finish.")
        notes, tags = r["notes"], r["tags"]
        if not favorite:
            notes, ok = QInputDialog.getMultiLineText(
                self, "Model notes", r["name"], notes
            )
            if not ok:
                return
            raw, ok = QInputDialog.getText(
                self, "Model tags", "Comma-separated tags", text=", ".join(tags)
            )
            if not ok:
                return
            tags = [t.strip() for t in raw.split(",") if t.strip()]
        fav = not r["favorite"] if favorite else r["favorite"]
        self.require_storage()
        with connect(inside(self.root, "database/vault.db")) as db:
            db.execute(
                "INSERT OR REPLACE INTO annotations VALUES(?,?,?,?)",
                (r["id"], fav, notes, json.dumps(tags)),
            )
            r.update(favorite=fav, notes=notes, tags=tags)
            db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(r), r["id"]))
        export(self.root, self.models)
        self.show_library()

    def model_details(self):
        r = self.selected_model()
        dlg = QDialog(self)
        dlg.setWindowTitle("Model details")
        dlg.resize(800, 600)
        layout = QVBoxLayout(dlg)
        layout.addWidget(label(r["name"], "brand"))
        tabs = QTabWidget()
        layout.addWidget(tabs)
        specs = table(["Specification", "Value"])
        skip = {"name", "files", "model_card", "id", "fingerprint", "sha256"}
        fields = [k for k in r if k not in skip]
        fill(
            specs,
            [
                (
                    k.replace("_", " ").title(),
                    human(r[k])
                    if k
                    in (
                        "size",
                        "estimated_min_ram",
                        "estimated_recommended_ram",
                        "estimated_vram",
                    )
                    and isinstance(r[k], int)
                    else r[k],
                )
                for k in fields
            ],
        )
        if "compatibility" in fields:
            item = specs.item(fields.index("compatibility"), 1)
            color = (
                self.graph.accent.name()
                if r["compatibility"] == "Likely suitable"
                else "#ffb547"
                if r["compatibility"].startswith("May")
                else "#fa7777"
                if r["compatibility"].startswith("Likely insufficient")
                else "#999999"
            )
            item.setForeground(QColor(color))
        tabs.addTab(specs, "Specifications")
        files = table(["File", "Size", "SHA256", "Present"])
        fill(
            files,
            [
                (f["path"], human(f["size"]), f["sha256"], f["present"])
                for f in r["files"]
            ],
        )
        tabs.addTab(files, "Local files")
        card = QPlainTextEdit()
        card.setReadOnly(True)
        card.setPlainText(str(r.get("model_card", "Unknown")))
        tabs.addTab(card, "Model card")
        machine = table(["Hardware", "Detected"])
        cpu, gpus = hardware()
        ram = psutil.virtual_memory()
        fill(
            machine,
            [
                ("CPU", cpu),
                ("Physical cores", psutil.cpu_count(logical=False)),
                ("Installed RAM", human(ram.total)),
                ("Available RAM", human(ram.available)),
                ("Free storage", human(volume(self.root).get("free"))),
                *[(g["name"], "Dedicated VRAM  " + human(g["vram"])) for g in gpus],
            ],
        )
        tabs.addTab(machine, "This computer")
        path = self.root / r["files"][0]["path"]

        def verify():
            self.require_storage()
            root = self.root
            dlg.accept()

            def work():
                report = []
                for f in r["files"]:
                    digest = checksum(root / f["path"], self.shutdown)
                    expected = f["sha256"]
                    verdict = (
                        "MATCH"
                        if digest == expected
                        else "MISMATCH"
                        if expected != "Unknown"
                        else "Local fingerprint"
                    )
                    report.append(f"{verdict}  {f['path']}\n{digest}")
                return "\n".join(report)

            self.task("Verifying files", work, self.notice)

        def save():
            dest, _ = QFileDialog.getSaveFileName(
                dlg,
                "Export metadata",
                str(self.root / "exports" / (r["id"] + ".json")),
                "JSON (*.json)",
                options=QFileDialog.DontUseNativeDialog,
            )
            if dest:
                atomic(Path(dest), json.dumps(r, indent=2, ensure_ascii=False))

        line(
            layout,
            button("Toggle favorite", lambda: self.annotate(True)),
            button("Verify files", verify),
            button(
                "Open folder",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))),
            ),
            button("Copy path", lambda: QApplication.clipboard().setText(str(path))),
        )
        line(layout, button("Export metadata", save), button("Close", dlg.accept))
        if str(r.get("repository", "")).startswith("https://"):
            layout.addWidget(
                button(
                    "View source",
                    lambda: QDesktopServices.openUrl(QUrl(r["repository"])),
                )
            )
        dlg.exec()

    def storage_page(self):
        layout = self.page("Storage Manager")
        self.device_table = table(
            [
                "Drive",
                "Volume",
                "Type",
                "File system",
                "Capacity",
                "Used",
                "Free",
                "Utilization",
                "Indexed",
            ]
        )
        layout.addWidget(self.device_table)
        self.device_table.setProperty("sized", True)
        self.device_table.horizontalHeader().setMinimumSectionSize(54)
        for col, width in enumerate((7, 11, 12, 14, 14, 14, 14, 15, 10)):
            self.device_table.setColumnWidth(
                col, self.device_table.fontMetrics().horizontalAdvance("0") * width + 8
            )
        self.storage_info = label(
            "Choose a drive or folder for your portable library.", "hint"
        )
        self.storage_info.setWordWrap(True)
        layout.addWidget(self.storage_info)
        line(
            layout,
            button("Use selected drive", self.choose_drive, True),
            button("Browse folder", self.browse),
            button("Refresh devices", self.detect),
        )
        line(
            layout,
            button("Scan library", self.scan),
            button("Scan entire drive", self.scan_drive),
            button("Cancel scan", self.cancel_scan),
        )
        self.saved = QComboBox()
        line(
            layout,
            label("Known libraries"),
            self.saved,
            button("Switch library", self.switch_saved),
        )
        self.refresh_saved()

    def refresh_saved(self):
        self.saved.clear()
        for key, info in self.db.get("libraries", {}).items():
            self.saved.addItem(info["path"], key)
        if self.vault:
            self.saved.setCurrentIndex(self.saved.findData(self.vault))

    def switch_saved(self):
        key = self.saved.currentData()
        if key:
            self.attach_saved(key)

    def choose_drive(self):
        i = self.device_table.currentRow()
        if i < 0:
            return self.notice("Select a storage device.")
        self.choose(Path(self.devices[i]["root"]))

    def browse(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select a storage folder",
            options=QFileDialog.DontUseNativeDialog | QFileDialog.ShowDirsOnly,
        )
        if folder:
            self.choose(Path(folder))

    def choose(self, parent):
        root = (
            parent
            if parent.name.lower() == "ai_model_vault" or identity(parent)
            else parent / "AI_MODEL_VAULT"
        )
        if not identity(root) and not self.ask(
            f"Create a portable vault and inventory in {root}?"
        ):
            return
        if self.scanning or self.merging or self.engine.work:
            return self.notice(
                "Cancel the scan and pause active downloads before switching storage."
            )
        key = initialize(root)
        drive = volume(root)
        libs = self.db.get("libraries", {})
        libs[key] = {
            "path": str(root),
            "volume": drive.get("id", ""),
            "relative": os.path.relpath(root, drive.get("root", root)),
        }
        self.db.set("libraries", libs)
        self.attach_saved(key)

    def scan_drive(self):
        self.require_storage()
        drive = volume(self.root)
        if drive and self.ask(f"Recursively index model files on {drive['root']}?"):
            self.scan(Path(drive["root"]))

    def detect(self, quiet=False):
        for title, future, _ in self.pending:
            if title == "Refreshing storage":
                if not quiet:
                    self.quiet_tasks.discard(future)
                    self.feedback()
                return

        def show(devices):
            row = self.device_table.currentRow()
            selected = self.devices[row]["id"] if 0 <= row < len(self.devices) else None
            self.devices = devices
            fill(
                self.device_table,
                [
                    (
                        d["root"],
                        d["label"] or "—",
                        d["kind"],
                        d["fs"],
                        human(d["total"]),
                        human(d["total"] - d["free"]),
                        human(d["free"]),
                        f"{100 * (1 - d['free'] / max(1, d['total'])):.0f}%",
                        len(self.models)
                        if self.root and self.root.is_relative_to(Path(d["root"]))
                        else "—",
                    )
                    for d in devices
                ],
            )
            for i, d in enumerate(devices):
                meter = QProgressBar()
                meter.setValue(round(100 * (1 - d["free"] / max(1, d["total"]))))
                self.device_table.setCellWidget(i, 7, meter)
            self.device_table.setCurrentCell(
                next((i for i, d in enumerate(devices) if d["id"] == selected), -1), 0
            )
            if self.vault and not self.connected():
                self.attach_saved(self.vault, quiet=True)
            self.refresh_space()

        self.task("Refreshing storage", volumes, show, quiet=quiet)

    def discard_partial(self, key, part):
        self.require_storage()
        if key in self.engine.work:
            raise ValueError(
                "Transfer started during confirmation. Pause it before deleting the partial."
            )
        part.unlink(missing_ok=True)
        self.refresh_jobs = True
        self.rescan_needed = True
        self.refresh_space()

    def downloads_page(self):
        layout = self.page("Downloads")
        self.jobs_table = table(
            [
                "File",
                "Status",
                "Progress",
                "Transferred",
                "Remaining",
                "Speed",
                "ETA",
                "Retries",
                "Source",
                "Message",
                "Avg speed",
            ]
        )
        layout.addWidget(self.jobs_table)
        line(
            layout,
            button("Direct HTTPS", self.direct, True),
            button("Resume / retry", lambda: self.command("resume")),
            button("Pause", lambda: self.command("pause")),
            button("Cancel", lambda: self.command("cancel")),
            button("Priority +", lambda: self.command("priority")),
        )
        line(
            layout,
            button("Resume all", lambda: self.command("all resume")),
            button("Pause all", lambda: self.command("all pause")),
            button("Open folder", lambda: self.command("folder")),
            button("Copy URL", lambda: self.command("url")),
            button("Verify", lambda: self.command("verify")),
            button("Remove", lambda: self.command("remove")),
        )

    def command(self, action):
        if action.startswith("all"):
            for j in self.engine.jobs(self.vault):
                if action == "all pause" and j["status"] in ("Running", "Queued"):
                    self.engine.stop(j["id"])
                if action == "all resume" and j["status"] in (
                    "Paused",
                    "Waiting for storage",
                    "Error",
                ):
                    self.engine.set(j["id"], status="Queued", wake=0, retries=0)
            return
        idx = self.jobs_table.currentRow()
        if idx < 0 or idx >= len(self.jobs_view):
            return self.notice("Select a download.")
        j = self.jobs_view[idx]
        key = j["id"]
        if j["vault"] != self.vault:
            return self.notice("Select a download from the current vault.")
        if action == "url":
            QApplication.clipboard().setText(j["url"])
            return
        self.require_storage()
        part = inside(self.root, "downloads/incomplete/" + key + ".part")
        dest = inside(self.root, j["dest"])
        if action == "folder":
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest.parent)))
        elif action == "priority":
            self.engine.set(key, priority=j["priority"] + 1)
        elif action == "pause" and j["status"] in ("Queued", "Running"):
            self.engine.stop(key)
        elif action == "verify" and j["status"] == "Complete":
            self.task(
                "Verifying download",
                lambda: checksum(dest, self.shutdown),
                lambda h: self.notice(
                    "Checksum matches."
                    if h == (j["sha"] or j["digest"])
                    else "Checksum mismatch."
                ),
            )
        elif action in ("cancel", "remove", "resume"):
            if key in self.engine.work:
                self.engine.stop(key)
                return self.notice(
                    "Pausing the transfer. Once paused, choose the operation again."
                )
            if action == "resume" and j["status"] != "Complete":
                if j["status"] == "Restart required":
                    if not self.ask(
                        "Discard the incompatible partial and restart from byte zero?"
                    ):
                        return
                    self.discard_partial(key, part)
                    self.engine.set(
                        key,
                        done=0,
                        digest="",
                        validator="",
                        size=j["size"] if j["repo"] else -1,
                    )
                self.engine.set(key, status="Queued", wake=0, retries=0, error="")
            elif action == "cancel" and j["status"] != "Complete":
                if part.exists() and self.ask(
                    "Delete the partial download? Choose No to keep it for later."
                ):
                    self.discard_partial(key, part)
                    self.engine.set(key, done=0, digest="", validator="")
                self.engine.set(key, status="Paused", error="Cancelled by user")
            elif action == "remove" and self.ask(
                "Remove queue entry and delete its partial file, if present?"
            ):
                self.discard_partial(key, part)
                self.db.write("DELETE FROM jobs WHERE id=?", (key,))

    def settings_page(self):
        layout = self.page("Settings")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        form.setVerticalSpacing(12)
        self.options = {}

        def field(key, title, w):
            form.addRow(title, w)
            self.options[key] = w

        theme = QComboBox()
        theme.addItems(THEMES)
        theme.setCurrentText(self.db.get("theme", "Green Phosphor"))
        field("theme", "Terminal palette", theme)
        for key, title, default, low, high in [
            ("font", "Font size (pt)", 11, 8, 20),
            ("concurrent", "Concurrent downloads", 2, 1, 8),
            ("speed", "Speed limit per transfer (KiB/s, 0 = unlimited)", 0, 0, 1000000),
            ("retries", "Retry attempts", 4, 0, 20),
            ("refresh_hours", "Search cache lifetime (hours)", 12, 1, 720),
            ("scan_minutes", "Library refresh interval (minutes)", 15, 1, 1440),
            ("retention", "Log retention (days)", 30, 1, 3650),
        ]:
            w = QSpinBox()
            w.setRange(low, high)
            w.setValue(self.db.get(key, default))
            field(key, title, w)
        for key, title, default in [
            ("auto_resume", "Resume interrupted transfers on startup", True),
            (
                "auto_merge",
                "Merge completed GGUF downloads and retain source shards",
                False,
            ),
            ("verify_disk", "Re-read completed download to verify disk contents", True),
            ("auto_scan", "Scan selected storage automatically", True),
            ("boot", "Show startup sequence", True),
            ("crt", "CRT scanlines", False),
            ("click_sound", "Electrical click sound", True),
        ]:
            w = QCheckBox()
            w.setChecked(self.db.get(key, default))
            field(key, title, w)
        for key, title, default in [
            ("download_folder", "Download folder (relative to vault)", "models"),
            ("preferred_quant", "Preferred quantization", "Q4_K_M"),
        ]:
            field(key, title, QLineEdit(self.db.get(key, default)))
        for key, title, values in [
            (
                "preferred_format",
                "Preferred format",
                ["GGUF", "SAFETENSORS", "ONNX", "OTHER"],
            ),
            (
                "provider",
                "Default search provider",
                ["Hugging Face", *providers.CATALOGS, "Direct HTTPS"],
            ),
        ]:
            choice = QComboBox()
            choice.addItems(values)
            choice.setCurrentText(self.db.get(key, values[0]))
            field(key, title, choice)
        for key, title, default in [
            ("keywords", "Discovery presets", providers.PRESETS),
            ("sources", "Saved Hugging Face repositories", list(providers.SOURCES)),
        ]:
            w = QLineEdit(", ".join(self.db.get(key, default)))
            field(key, title, w)
        secret = QLineEdit()
        secret.setEchoMode(QLineEdit.Password)
        secret.setPlaceholderText("Enter a new token to replace the stored credential")
        form.addRow("Hugging Face token", secret)

        def save():
            from .downloads import clean

            folder = self.options["download_folder"].text().strip().replace("\\", "/")
            for part in folder.split("/"):
                clean(part)
            if folder.split("/")[0].lower() in {
                "metadata",
                "database",
                "downloads",
                "exports",
                "logs",
            }:
                raise ValueError(
                    "Choose a model folder outside vault control directories."
                )
            if secret.text():
                import keyring

                keyring.set_password("MODEL VAULT", "huggingface", secret.text())
                secret.clear()
            for k, w in self.options.items():
                v = (
                    w.isChecked()
                    if isinstance(w, QCheckBox)
                    else w.value()
                    if isinstance(w, QSpinBox)
                    else w.currentText()
                    if isinstance(w, QComboBox)
                    else [s.strip() for s in w.text().split(",") if s.strip()]
                    if k in ("keywords", "sources")
                    else w.text().strip()
                )
                self.db.set(k, v)
            self.theme()
            self.db.log("Settings saved")
            self.notice(
                "Settings saved. New discovery presets and sources appear at the next launch."
            )

        form.addRow(button("Save settings", save, True))

        def forget():
            import keyring

            if providers.token() and self.ask(
                "Remove the saved Hugging Face credential?"
            ):
                keyring.delete_password("MODEL VAULT", "huggingface")

        form.addRow(button("Remove saved token", forget))
        scroll.setWidget(content)
        layout.addWidget(scroll)
