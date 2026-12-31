import csv
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from app.providers import catalog_url, variants
from app.scanner import inventory, scan
from app.storage import identity, initialize, volumes


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.root = self.home / "AI_MODEL_VAULT"
        initialize(self.root)
        self.model = struct.pack("<4sIQQ", b"GGUF", 3, 0, 0)

    def refresh(self):
        return scan(self.root, self.home, threading.Event())

    def test_storage(self):
        self.assertTrue(volumes())
        self.assertTrue(identity(self.root))
        self.assertTrue((self.root / "metadata/checksums").is_dir())

    def test_existing_library_and_offline_exports(self):
        p = self.home / "my.gguf"
        p.write_bytes(self.model)
        (self.home / "random.bin").write_bytes(b"not a model")
        records = self.refresh()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["country"], "Unknown")
        self.assertEqual((self.root / records[0]["files"][0]["path"]).resolve(), p)
        self.assertEqual(
            inventory(self.root),
            json.loads((self.root / "index.json").read_text("utf8")),
        )
        with (self.root / "index.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual(next(iter(csv.DictReader(f)))["name"], "my")
        p.unlink()
        self.assertEqual(self.refresh()[0]["status"], "Missing")

    def test_duplicate_fingerprints(self):
        for n in ("first", "second"):
            (self.home / (n + ".gguf")).write_bytes(self.model)
        rows = self.refresh()
        digests = [r["files"][0]["sha256"] for r in rows]
        self.assertNotEqual(digests[0], "Unknown")
        self.assertEqual(digests[0], digests[1])

    def test_split_and_invalid(self):
        for n in (1, 2):
            (self.home / f"my-{n:05}-of-00002.gguf").write_bytes(self.model)
        rows = self.refresh()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["files"]), 2)
        (self.home / "bad.gguf").write_bytes(b"oops")
        self.assertEqual(
            next(r for r in self.refresh() if r["name"] == "bad")["integrity"],
            "Invalid header",
        )

    def test_sharded_variants(self):
        for ext in ("gguf", "safetensors"):
            files = [{"file": f"model-{i:05}-of-00002.{ext}"} for i in (1, 2)]
            self.assertEqual(len(next(iter(variants(files).values()))), 2)
            self.assertFalse(variants(files[:1]))
        url = catalog_url("Ollama Library", "qwen 3")
        self.assertIn("qwen+3", url)

    def test_cancel_scan(self):
        (self.home / "file.gguf").write_bytes(self.model)
        event = threading.Event()
        event.set()
        self.assertIsNone(scan(self.root, self.home, event))

    def test_ollama_manifest_and_partial(self):
        blobs = self.home / "ollama/blobs"
        manifests = self.home / "ollama/manifests/registry.ollama.ai/library/example"
        blobs.mkdir(parents=True)
        manifests.mkdir(parents=True)
        (blobs / ("sha256-" + "a" * 64)).write_bytes(self.model)
        (manifests / "latest").write_text(
            json.dumps(
                {
                    "layers": [
                        {
                            "mediaType": "application/vnd.ollama.image.model",
                            "digest": "sha256:" + "a" * 64,
                        }
                    ]
                }
            )
        )
        part = self.root / "downloads/incomplete" / "example.part"
        part.write_bytes(b"testing")
        rows = self.refresh()
        self.assertEqual(
            next(r for r in rows if r["platform"] == "Ollama")["name"],
            "registry.ollama.ai/library/example/latest",
        )
        self.assertIn("Incomplete download", {r["status"] for r in rows})
        part.unlink()
        self.assertEqual(len(self.refresh()), 1)

    def test_portable_metadata_after_state_is_left_behind(self):
        p = self.root / "models/GGUF/test.gguf"
        p.write_bytes(self.model)
        import hashlib

        data = {
            "sha256": hashlib.sha256(self.model).hexdigest(),
            "published_checksum": True,
            "download_date": "2026-12-30",
            "repository": "https://huggingface.co/example/test",
        }
        scan(
            self.root,
            self.root,
            threading.Event(),
            {str(p.relative_to(self.root)).casefold(): data},
        )
        moved = self.home / "moved"
        self.root.rename(moved)
        self.root = moved
        record = self.refresh()[0]
        self.assertEqual(record["repository"], data["repository"])
        self.assertEqual(record["integrity"], "Verified SHA256")
        (moved / "models/GGUF/test.gguf").write_bytes(self.model + b"changed")
        self.assertEqual(self.refresh()[0]["integrity"], "Checksum mismatch")

    def test_refuse_nonempty_target(self):
        with self.assertRaises(ValueError):
            initialize(self.home)
