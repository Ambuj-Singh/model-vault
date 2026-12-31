import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.db import State
from app.downloads import stable_url
from app.providers import search, variants


class Providers(unittest.TestCase):
    def test_cache_survives_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State(Path(tmp))
            model = SimpleNamespace(
                id="owner/model",
                downloads=2,
                likes=1,
                last_modified=None,
                tags=[],
                pipeline_tag=None,
            )
            with (
                patch("app.providers.token", return_value=False),
                patch("huggingface_hub.HfApi.list_models", return_value=[model]),
            ):
                first, source = search(state, "model", "downloads", 0)
            state.write("UPDATE cache SET updated=0")
            with (
                patch("huggingface_hub.HfApi.list_models", side_effect=OSError),
                patch("app.providers.token", return_value=False),
            ):
                again, source = search(state, "model", "downloads", 0)
            self.assertEqual(first, again)
            self.assertEqual(source, "Offline cache")

    def test_companions_belong_to_selected_weights(self):
        files = [
            {"file": f}
            for f in [
                "model-00001-of-00002.safetensors",
                "model-00002-of-00002.safetensors",
                "config.json",
                "tokenizer.json",
                "model.safetensors.index.json",
                "other/weights.safetensors",
                "other/config.json",
                "test.gguf",
            ]
        ]
        result = variants(files)
        self.assertEqual(len(result["model.safetensors"]), 5)
        self.assertEqual(len(result["other/weights.safetensors"]), 2)
        self.assertEqual(len(result["test.gguf"]), 1)

    def test_stable_sources(self):
        for url in (
            "https://site/x.gguf?X-Amz-Signature=123",
            "http://site/file.gguf",
            "https://token@site/x",
            "file:///x",
        ):
            with self.assertRaises(ValueError):
                stable_url(url)
