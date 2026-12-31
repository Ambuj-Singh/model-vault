import hashlib
import http.server
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.db import State
from app.downloads import Engine, clean
from app.storage import initialize

DATA = bytes(range(256)) * 4096


class Server(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        start = int(self.headers.get("Range", "bytes=0-")[6:-1])
        server.requests.append(start)
        ranged = bool(self.headers.get("Range") and not server.ignore)
        if not ranged:
            start = 0
        self.send_response(206 if ranged else 200)
        if ranged:
            self.send_header(
                "Content-Range",
                f"bytes {start + server.bad_range}-{len(DATA) - 1}/{len(DATA)}",
            )
        self.send_header("Content-Length", str(len(DATA) - start))
        self.send_header("ETag", server.etag)
        self.end_headers()
        data = DATA[start : len(DATA) // 2] if server.cut else DATA[start:]
        self.wfile.write(data)


class Transfers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        home = Path(self.temp.name)
        self.root = home / "vault"
        self.vault = initialize(self.root)
        self.db = State(home / "state")
        self.engine = Engine(self.db)
        self.server.requests = []
        self.server.etag = '"v1"'
        self.server.ignore = False
        self.server.cut = False
        self.server.bad_range = 0
        self.entry = {
            "file": "weights.gguf",
            "url": f"http://127.0.0.1:{self.server.server_port}/file",
            "size": len(DATA),
            "sha": hashlib.sha256(DATA).hexdigest(),
        }
        self.engine.enqueue(self.vault, [self.entry], local=True)

    def job(self):
        return self.engine.jobs(self.vault)[0]

    def transfer(self, event=None):
        self.engine.run(self.root, self.job(), event or threading.Event())
        return self.job()

    def partial(self):
        self.server.cut = True
        j = self.transfer()
        self.assertEqual(j["status"], "Queued", j["error"])
        self.assertEqual(j["done"], len(DATA) // 2)
        self.server.cut = False
        return self.root / "downloads/incomplete" / (j["id"] + ".part")

    def test_success_and_hash(self):
        j = self.transfer()
        self.assertEqual(j["status"], "Complete", j["error"])
        self.assertEqual((self.root / j["dest"]).read_bytes(), DATA)

    def test_full_disk_during_write_preserves_partial(self):
        import errno

        self.partial()
        with patch("app.downloads.os.fsync", side_effect=OSError(errno.ENOSPC, "Full")):
            paused = self.transfer()
        self.assertEqual(paused["status"], "Paused")
        self.assertIn("Drive full", paused["error"])
        self.assertFalse((self.root / paused["dest"]).exists())
        self.assertEqual(self.transfer()["status"], "Complete")

    def test_interrupt_disk_verification(self):
        event = threading.Event()

        def interrupt(path, stop):
            self.assertIs(stop, event)
            stop.set()
            raise InterruptedError()

        with patch("app.downloads.checksum", side_effect=interrupt):
            paused = self.transfer(event)
        self.assertEqual(paused["status"], "Paused")
        self.assertFalse((self.root / paused["dest"]).exists())
        self.assertEqual(self.transfer()["status"], "Complete")
        self.assertEqual(self.server.requests, [0])

    def test_network_interruption_restart_and_remaining_bytes(self):
        self.partial()
        self.engine.set(self.job()["id"], status="Running")
        self.engine = Engine(self.db)
        self.assertEqual(self.job()["status"], "Queued")
        j = self.transfer()
        self.assertEqual(self.server.requests, [0, 524288])
        self.assertEqual(j["status"], "Complete", j["error"])

    def test_reselect_shards_skips_completed_and_resumes_partial(self):
        from app.providers import variants

        self.db.write("DELETE FROM jobs")
        group = variants([dict(self.entry, file="x.gguf-split-" + s) for s in "ab"])[
            "x.gguf"
        ]
        self.engine.enqueue(self.vault, group, local=True, root=self.root)
        a, b = self.engine.jobs(self.vault)
        self.engine.run(self.root, a, threading.Event())
        stamp = (self.root / a["dest"]).stat().st_mtime_ns
        self.server.cut = True
        self.engine.run(self.root, b, threading.Event())
        self.server.cut = False
        self.engine.enqueue(self.vault, group, local=True, root=self.root)
        for job in self.engine.jobs(self.vault):
            self.engine.run(self.root, job, threading.Event())
        self.assertEqual(self.server.requests, [0, 0, len(DATA) // 2])
        self.assertEqual((self.root / a["dest"]).stat().st_mtime_ns, stamp)

    def test_uncommitted_tail_after_process_exit(self):
        path = self.partial()
        with path.open("ab") as f:
            f.write(DATA[524288:524900])
        self.assertEqual(self.transfer()["status"], "Complete")
        self.assertEqual(self.server.requests[-1], 524288)

    def test_terminated_process_resumes_committed_offset(self):
        self.db.set("speed", 256)
        code = (
            "from pathlib import Path\n"
            "import sys,threading\n"
            "from app.db import State\n"
            "from app.downloads import Engine\n"
            "from app.storage import identity\n"
            "root=Path(sys.argv[1]); engine=Engine(State(Path(sys.argv[2])))\n"
            "j=engine.jobs(identity(root))[0]; engine.set(j['id'],status='Running')\n"
            "engine.run(root,j,threading.Event())"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", code, str(self.root), str(self.db.path.parent)]
        )
        try:
            deadline = time.monotonic() + 12
            while (
                not self.job()["done"]
                and child.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            offset = self.job()["done"]
            self.assertGreater(offset, 0)
            self.assertLess(offset, len(DATA))
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(10)
        self.engine = Engine(self.db)
        self.db.set("speed", 0)
        self.assertEqual(self.job()["status"], "Queued")
        self.assertEqual(self.transfer()["status"], "Complete")
        self.assertEqual(self.server.requests, [0, offset])

    def test_device_removed_while_writing(self):
        self.db.set("speed", 256)
        attached = threading.Event()
        attached.set()

        def mounted(_):
            return self.vault if attached.is_set() else None

        with patch("app.downloads.identity", side_effect=mounted):
            worker = threading.Thread(target=self.transfer)
            worker.start()
            deadline = time.monotonic() + 5
            while not self.server.requests and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.15)
            attached.clear()
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(self.job()["status"], "Waiting for storage")
        self.db.set("speed", 0)
        self.assertEqual(self.transfer()["status"], "Complete")

    def test_pause_resume(self):
        self.partial()
        event = threading.Event()
        event.set()
        self.assertEqual(self.transfer(event)["status"], "Paused")
        self.assertEqual(self.transfer()["status"], "Complete")

    def test_changed_validator(self):
        p = self.partial()
        self.server.etag = '"v2"'
        self.assertEqual(self.transfer()["status"], "Restart required")
        self.assertEqual(p.stat().st_size, len(DATA) // 2)

    def test_ignored_range(self):
        p = self.partial()
        self.server.ignore = True
        self.assertEqual(self.transfer()["status"], "Restart required")
        self.assertEqual(p.read_bytes(), DATA[: len(DATA) // 2])

    def test_invalid_range(self):
        self.partial()
        self.server.bad_range = 1
        self.assertEqual(self.transfer()["status"], "Restart required")

    def test_local_corruption(self):
        p = self.partial()
        with p.open("r+b") as f:
            f.write(b"bad")
        self.assertEqual(self.transfer()["status"], "Restart required")
        self.assertEqual(len(self.server.requests), 1)

    def test_wrong_sha(self):
        self.engine.set(self.job()["id"], sha="0" * 64)
        j = self.transfer()
        self.assertEqual(j["status"], "Restart required")
        self.assertFalse((self.root / j["dest"]).exists())

    def test_disconnected_drive_reconnect_new_path(self):
        self.partial()
        moved = self.root.with_name("new_mount")
        self.root.rename(moved)
        self.assertEqual(self.transfer()["status"], "Waiting for storage")
        self.assertFalse(self.root.exists())
        self.root = moved
        self.assertEqual(self.transfer()["status"], "Complete")

    def test_insufficient_space_and_remaining_check(self):
        self.partial()
        with patch("app.downloads.shutil.disk_usage") as usage:
            usage.return_value.free = 1
            self.assertEqual(self.transfer()["status"], "Paused")
            usage.return_value.free = len(DATA) // 2
            self.assertEqual(self.transfer()["status"], "Complete")

    def test_existing_file_preserved(self):
        p = self.root / self.job()["dest"]
        p.parent.mkdir(parents=True)
        p.write_bytes(b"keep")
        self.assertEqual(self.transfer()["status"], "Conflict")
        self.assertEqual(p.read_bytes(), b"keep")

    def test_pause_active_worker_and_resume_via_scheduler(self):
        self.db.set("speed", 256)
        self.engine.tick(self.root, self.vault)
        deadline = time.monotonic() + 5
        while not self.server.requests and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)
        key = self.job()["id"]
        self.engine.stop(key)
        self.engine.work[key][0].join(5)
        paused = self.job()
        self.assertEqual(paused["status"], "Paused")
        self.assertGreater(paused["done"], 0)
        self.db.set("speed", 0)
        self.engine.set(key, status="Queued")
        self.engine.tick(self.root, self.vault)
        self.engine.work[key][0].join(5)
        self.assertEqual(self.job()["status"], "Complete")
        self.assertEqual(self.server.requests, [0, paused["done"]])

    def test_download_selected_shard_sets(self):
        from app.providers import variants

        self.db.write("DELETE FROM jobs")
        for extension in ("gguf", "safetensors"):
            files = [
                dict(self.entry, file=f"model-{i:05}-of-00002.{extension}")
                for i in (1, 2)
            ]
            group = next(iter(variants(files).values()))
            self.engine.enqueue(self.vault, group, local=True)
            self.engine.tick(self.root, self.vault)
            for thread, _ in self.engine.work.values():
                thread.join(10)
        jobs = self.engine.jobs(self.vault)
        self.assertEqual(len(jobs), 4)
        for job in jobs:
            self.assertEqual(job["status"], "Complete", job["error"])
            self.assertEqual((self.root / job["dest"]).read_bytes(), DATA)

    def test_duplicate_and_names(self):
        import sqlite3

        with self.assertRaises(sqlite3.IntegrityError):
            self.engine.enqueue(self.vault, [self.entry], local=True)
        for name in ("..", "AUX.bin", "x:y", "x\\a", "dir/file", "bad."):
            with self.assertRaises(ValueError):
                clean(name)

    def test_fat32(self):
        self.engine.set(self.job()["id"], size=2**32)
        with patch("app.downloads.volume", return_value={"fs": "FAT32"}):
            self.assertIn("FAT32", self.transfer()["error"])
            self.assertEqual(self.server.requests, [])
