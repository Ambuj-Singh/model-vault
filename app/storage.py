import ctypes
import json
import os
import tempfile
import uuid
from pathlib import Path

import psutil

FORMATS = ("GGUF", "SAFETENSORS", "GPTQ", "AWQ", "ONNX", "OTHER")


def atomic(path, content):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def volumes():
    result = []
    for disk in psutil.disk_partitions():
        try:
            usage = psutil.disk_usage(disk.mountpoint)
        except OSError:
            continue
        label = ctypes.create_unicode_buffer(261)
        guid = ctypes.create_unicode_buffer(261)
        kind = "Mounted"
        if os.name == "nt":
            api = ctypes.windll.kernel32
            api.GetVolumeInformationW(
                disk.mountpoint, label, len(label), None, None, None, None, 0
            )
            api.GetVolumeNameForVolumeMountPointW(disk.mountpoint, guid, len(guid))
            kind = {2: "Removable", 3: "Fixed", 4: "Network"}.get(
                api.GetDriveTypeW(disk.mountpoint), "Mounted"
            )
        result.append(
            {
                "root": disk.mountpoint,
                "label": label.value,
                "id": guid.value or disk.device,
                "fs": disk.fstype,
                "kind": kind,
                "total": usage.total,
                "free": usage.free,
            }
        )
    return result


def volume(path):
    return next(
        (
            d
            for d in sorted(volumes(), key=lambda x: -len(x["root"]))
            if Path(path).resolve().is_relative_to(Path(d["root"]).resolve())
        ),
        {},
    )


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path escapes the vault")
    return path


def identity(root):
    try:
        return str(
            uuid.UUID(json.loads((root / "vault_config.json").read_text())["id"])
        )
    except (ValueError, OSError, KeyError, TypeError):
        return None


def initialize(root):
    if identity(root):
        return identity(root)
    if root.exists() and any(root.iterdir()):
        raise ValueError("Select an empty location or an existing MODEL VAULT library.")
    root.mkdir(parents=True, exist_ok=True)
    for folder in [
        *("models/" + n for n in FORMATS),
        "downloads/incomplete",
        "metadata/models",
        "metadata/model_cards",
        "metadata/checksums",
        "database",
        "exports",
        "logs",
    ]:
        inside(root, folder).mkdir(parents=True, exist_ok=True)
    key = str(uuid.uuid4())
    atomic(root / "vault_config.json", json.dumps({"version": 1, "id": key}, indent=2))
    return key


def human(n):
    if n is None or n < 0:
        return "Unknown"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if unit in ("GiB", "TiB") and (n < 1024 or unit == "TiB"):
            return f"{n:.2f} {unit}"
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
