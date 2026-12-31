import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from app.db import State
from app.window import NAV, Window


class Desktop(unittest.TestCase):
    def test_download_viewport_survives_refresh_and_reordering(self):
        from app.widgets import refresh_downloads, table

        app = QApplication.instance() or QApplication([])
        t = table(["File", "Status", "Progress", "Source", "Details"])
        t.resize(410, 240)
        t.show()
        jobs = [{"id": str(i)} for i in range(40)]

        def update(percent):
            rows = [
                (j["id"], "Running", f"{percent}%", "source", "details") for j in jobs
            ]
            refresh_downloads(t, jobs, rows)
            app.processEvents()

        update(10)
        for col in range(5):
            t.setColumnWidth(col, 230)
        t.setCurrentCell(22, 4)
        app.processEvents()
        t.horizontalScrollBar().setValue(1)
        t.verticalScrollBar().setValue(5)
        meter = t.cellWidget(22, 2)
        update(30)
        self.assertIs(meter, t.cellWidget(22, 2))
        self.assertEqual(meter.value(), 30)
        self.assertEqual(t.currentColumn(), 4)
        jobs.reverse()
        update(40)
        self.assertEqual(t.item(t.currentRow(), 0).text(), "22")
        self.assertEqual(t.horizontalScrollBar().value(), 1)
        self.assertEqual(t.verticalScrollBar().value(), 5)
        t.close()

    def test_palette_hues(self):
        import re

        from PySide6.QtGui import QColor

        from app.style import THEMES, style

        for name, accent in THEMES.items():
            if name == "Green Phosphor":
                continue
            for value in re.findall(r"#[0-9a-fA-F]{6}", style(name, 11)):
                color = QColor(value)
                if color.saturation() > 20:
                    self.assertLess(abs(color.hue() - QColor(accent).hue()), 20, value)

    def test_independent_speed_displays(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from app.widgets import Graph, NetworkRate

        app = QApplication.instance() or QApplication([])

        def adapter(n):
            return SimpleNamespace(bytes_recv=n)

        with (
            patch("app.widgets.time.monotonic", side_effect=[0, 1, 3, 4]),
            patch(
                "app.widgets.psutil.net_io_counters",
                side_effect=[
                    {"wifi": adapter(100)},
                    {"wifi": adapter(3100), "usb": adapter(9000)},
                    {"wifi": adapter(10), "usb": adapter(9500)},
                ],
            ),
        ):
            rate = NetworkRate()
            self.assertIsNone(rate.sample())
            self.assertEqual(rate.sample(), 1500)
            self.assertEqual(rate.sample(), 500)
        transfer = Graph("TRANSFER SPEED", horizontal=True)
        download = Graph("NETWORK DOWNLOAD")
        for graph in (transfer, download):
            graph.last_frame = 0
        transfer.push(4 * 1024**2)
        with patch("app.widgets.time.monotonic", return_value=0.1):
            transfer.advance()
            download.advance()
        self.assertGreater(transfer.phase, download.phase)
        self.assertGreater(download.phase, 0)
        for graph in (transfer, download):
            graph.phase = 0
            before = next(graph.streams(340, 110))
            graph.phase = 10
            after = next(graph.streams(340, 110))
            if graph.horizontal:
                self.assertLess(after[0], before[0])
                self.assertEqual(after[1], before[1])
            else:
                self.assertGreater(after[1], before[1])
                self.assertEqual(after[0], before[0])
        app.processEvents()

    def test_space_and_scan_feedback(self):
        import shutil
        from types import SimpleNamespace
        from unittest.mock import patch

        from PySide6.QtTest import QTest

        from app.storage import human, initialize

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "AI_MODEL_VAULT"
            vault = initialize(root)
            db = State(base / "state")
            db.set("boot", False)
            db.set("auto_scan", False)
            w = Window(db)
            errors = []
            w.notice = errors.append
            w.ask = lambda _: True
            w.show()

            def settle():
                deadline = time.monotonic() + 12
                while w.pending and time.monotonic() < deadline:
                    QTest.qWait(50)
                self.assertFalse(w.pending)

            settle()
            w.choose(root)
            w.engine.enqueue(
                vault, [dict(file="test.gguf", url="https://example.test/test.gguf")]
            )
            job = w.engine.jobs(vault)[0]
            part = root / "downloads/incomplete" / (job["id"] + ".part")
            part.write_bytes(b"temporary")
            w.engine.set(job["id"], status="Paused", done=9)
            w.scan()
            self.assertTrue(w.loader.isVisible())
            self.assertTrue(w.stop_scan.isEnabled())
            settle()
            self.assertEqual(w.models[0]["format"], "PARTIAL")
            w.navigate("Downloads")
            w.tick()
            w.jobs_table.selectRow(0)
            usage = SimpleNamespace(total=1000000000, used=500000000, free=500000000)
            with patch.object(shutil, "disk_usage", return_value=usage):
                w.command("cancel")
                self.assertFalse(part.exists())
                self.assertEqual(w.metrics[3].text(), human(usage.free))
                self.assertIn(human(usage.free), w.top.text())
                idx = next(
                    i
                    for i, d in enumerate(w.devices)
                    if root.is_relative_to(Path(d["root"]))
                )
                self.assertEqual(w.device_table.item(idx, 6).text(), human(usage.free))
                usage.free += 50000000
                w.refresh_space()
                self.assertEqual(w.device_table.item(idx, 6).text(), human(usage.free))
            w.tick()
            settle()
            self.assertFalse(w.models)
            with patch(
                "app.window.scan",
                side_effect=lambda root, start, cancel, *args: (
                    None if cancel.wait(2) else []
                ),
            ):
                w.scan()
                w.cancel_scan()
                settle()
                self.assertIn("cancelled", w.activity_text.text())
            with patch(
                "app.window.scan", side_effect=PermissionError("Test read failure")
            ):
                w.scan()
                settle()
                self.assertFalse(w.scanning)
                self.assertFalse(w.loader.isVisible())
                self.assertIn("Test read failure", errors[-1])
            w.detect()
            self.assertTrue(w.loader.isVisible())
            settle()
            w.close()
            app.processEvents()

    def test_click_feedback_and_dialog(self):
        from unittest.mock import Mock

        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QMessageBox

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            db = State(Path(temp))
            db.set("boot", False)
            db.set("theme", "Ice Blue")
            w = Window(db)
            w.show()
            app.processEvents()
            w.play_click = Mock()
            QTest.mouseClick(w.nav["Downloads"], Qt.LeftButton)
            w.play_click.assert_called_once()
            self.assertTrue(Path(w.click_file).is_file())

            def confirm():
                prompt = app.activeModalWidget()
                if dest := os.environ.get("VAULT_DIALOG"):
                    prompt.grab().save(dest)
                QTest.mouseClick(prompt.button(QMessageBox.Yes), Qt.LeftButton)

            QTimer.singleShot(120, confirm)
            self.assertTrue(w.ask("Resume the selected transfers?"))
            self.assertEqual(w.play_click.call_count, 2)
            db.set("click_sound", False)
            w.theme()
            QTest.qWait(50)
            QTest.mouseClick(w.nav["Dashboard"], Qt.LeftButton)
            self.assertEqual(w.play_click.call_count, 2)
            w.close()
            while w.isVisible():
                QTest.qWait(50)

    def test_auto_merge_completed_set_and_export_paths(self):
        import hashlib
        import json

        from test_multipart import tiny

        from app.providers import variants
        from app.storage import initialize

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "AI_MODEL_VAULT"
            vault = initialize(root)
            db = State(Path(temp) / "state")
            db.set("boot", False)
            db.set("auto_merge", True)
            w = Window(db)
            errors = []
            w.notice = errors.append
            data = tiny()
            files = []
            for suffix, part in zip("ab", (data[:150], data[150:])):
                name = "demo.Q4_K.gguf-split-" + suffix
                target = root / "models/GGUF/Direct" / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(part)
                files.append(
                    {
                        "file": name,
                        "url": "https://example.test/" + name,
                        "size": len(part),
                        "sha": hashlib.sha256(part).hexdigest(),
                    }
                )
            w.engine.enqueue(vault, variants(files)["demo.Q4_K.gguf"], root=root)
            for job in w.engine.jobs(vault):
                w.engine.set(
                    job["id"], status="Complete", done=job["size"], stamp="2026-12-30"
                )
            w.choose(root)
            w.show()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                app.processEvents()
                if any(r.get("merged_path") for r in w.models) and not w.pending:
                    break
                time.sleep(0.02)
            result = json.loads((root / "index.json").read_text("utf8"))
            w.close()
            w.timer.stop()
            w.changed.stop()
            app.processEvents()
            self.assertFalse(errors, errors)
            record = next(r for r in result if r.get("multipart"))
            self.assertEqual((root / record["merged_path"]).read_bytes(), data)
            self.assertEqual(
                [f["url"] for f in record["files"]], [f["url"] for f in files]
            )
            self.assertTrue(
                all(f["download_status"] == "Complete" for f in record["files"])
            )

    def test_pages_and_responsive_background_worker(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            db = State(Path(temp))
            db.set("boot", False)
            w = Window(db)
            w.show()
            app.processEvents()
            calls = []
            w.task(
                "Test worker", lambda: time.sleep(0.15), lambda _: calls.append(True)
            )
            for name in NAV:
                w.navigate(name)
                self.assertEqual(w.stack.currentIndex(), NAV.index(name))
            w.navigate("Dashboard")
            until = time.monotonic() + 8
            while (not calls or w.pending) and time.monotonic() < until:
                app.processEvents()
                time.sleep(0.02)
            self.assertTrue(calls)
            self.assertTrue(w.devices)
            if dest := os.environ.get("VAULT_SCREENSHOT"):
                self.assertTrue(w.grab().save(dest))
            w.close()
            app.processEvents()
