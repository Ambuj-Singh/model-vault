import hashlib
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.multipart import UTILITY, identify, layout, merge
from app.providers import variants
from app.scanner import scan
from app.storage import initialize


def tiny():
    header = bytearray(struct.pack("<4sIQQ", b"GGUF", 3, 3, 0))
    data = bytearray()
    for i in range(3):
        name = f"test.{i}.weight".encode()
        header.extend(
            struct.pack("<Q", len(name))
            + name
            + struct.pack("<IQIQ", 1, 8, 0, len(data))
        )
        data.extend(bytes([65 + i]) * 32)
    return bytes(header) + bytes(-len(header) % 32) + data


class Multipart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "AI_MODEL_VAULT"
        initialize(self.root)
        self.folder = self.root / "models/GGUF"
        self.event = threading.Event()

    def legacy(self):
        data = tiny()
        parts = [self.folder / ("sample.Q4_K.gguf-split-" + s) for s in "ab"]
        parts[0].write_bytes(data[:150])
        parts[1].write_bytes(data[150:])
        return parts

    def run_merge(self, record):
        return merge(self.root, record, self.event, lambda *_: None)

    def scan(self):
        return scan(self.root, self.root, self.event)

    def test_legacy_roundtrip_and_index(self):
        parts = self.legacy()
        record = self.scan()[0]
        self.assertEqual(record["multipart"], "legacy")
        receipt = self.run_merge(record)
        self.assertEqual((self.root / receipt["merged_path"]).read_bytes(), tiny())
        self.assertTrue(all(p.is_file() for p in parts))
        self.assertEqual(
            next(r for r in self.scan() if r.get("multipart"))["merged_sha256"],
            hashlib.sha256(tiny()).hexdigest(),
        )
        with self.assertRaises(FileExistsError):
            self.run_merge(record)

    def test_wrong_method_and_corruption_rejected(self):
        parts = self.legacy()
        parts[1].write_bytes(tiny())
        record = self.scan()[0]
        with self.assertRaisesRegex(ValueError, "signature disagree"):
            self.run_merge(record)
        parts[1].write_bytes(b"short")
        with self.assertRaisesRegex(ValueError, "Size mismatch"):
            self.run_merge(record)

    def test_cancel_space_and_completeness(self):
        parts = self.legacy()
        record = self.scan()[0]
        with patch("app.multipart.shutil.disk_usage") as du:
            du.return_value.free = 1
            with self.assertRaises(OSError):
                self.run_merge(record)
        self.event.set()
        with self.assertRaises(InterruptedError):
            self.run_merge(record)
        self.event.clear()
        parts[1].unlink()
        self.assertEqual(self.scan()[0]["status"], "Incomplete set")
        self.assertEqual(list(self.root.rglob("*.merging")), [])

    def test_real_native_utility(self):
        original = self.folder / "source.gguf"
        original.write_bytes(tiny())
        subprocess.run(
            [
                str(UTILITY),
                "--split",
                "--split-max-tensors",
                "1",
                str(original),
                str(self.folder / "native"),
            ],
            check=True,
            capture_output=True,
            cwd=UTILITY.parent,
        )
        record = next(r for r in self.scan() if r.get("multipart"))
        self.assertEqual(len(record["files"]), 3)
        result = self.run_merge(record)
        self.assertEqual(result["method"], "native")
        self.assertEqual(
            layout(self.root / result["merged_path"], lambda: None)[0]["tensor_count"],
            3,
        )
        self.assertTrue(all((self.root / f["path"]).exists() for f in record["files"]))

    def test_repository_groups(self):
        files = [{"file": "a.gguf-split-" + s} for s in "ab"]
        self.assertEqual(len(variants(files)["a.gguf"]), 2)
        self.assertFalse(variants(files[:1]))
        self.assertFalse(variants([files[0], {"file": "a.gguf-split-c"}]))
        self.assertFalse(variants([{"file": "x-00001-of-00003.gguf"}]))
        self.assertEqual(identify("x.gguf.002").number, 2)
