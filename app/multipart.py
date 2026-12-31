"""GGUF set identification and non-destructive, validated merge operations."""

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import uuid
from pathlib import Path
from typing import NamedTuple

from .storage import atomic, identity, inside, volume

NATIVE = re.compile(r"^(.+)-(\d{5})-of-(\d{5})\.gguf$", re.I)
LEGACY = re.compile(r"^(.+\.gguf)(?:-split-([a-z]{1,3})|\.(\d{3,5}))$", re.I)
UTILITY = Path(__file__).resolve().parents[1] / "tools/llama/llama-gguf-split.exe"
CHUNK = 4 * 1024 * 1024


class Part(NamedTuple):
    base: str
    kind: str
    number: int
    count: int


def identify(name):
    name = Path(name).name
    if m := NATIVE.fullmatch(name):
        return Part(m[1] + ".gguf", "native", int(m[2]), int(m[3]))
    if m := LEGACY.fullmatch(name):
        number = (
            int(m[3])
            if m[3]
            else 1
            + sum((ord(c) - 97) * 26**i for i, c in enumerate(reversed(m[2].lower())))
        )
        return Part(m[1], "legacy", number, 0)
    return None


# (elements per block, bytes per block), llama.cpp b13833 gguf-py/gguf/constants.py.
BLOCKS = {
    0: (1, 4),
    1: (1, 2),
    2: (32, 18),
    3: (32, 20),
    6: (32, 22),
    7: (32, 24),
    8: (32, 34),
    9: (32, 36),
    10: (256, 84),
    11: (256, 110),
    12: (256, 144),
    13: (256, 176),
    14: (256, 210),
    15: (256, 292),
    16: (256, 66),
    17: (256, 74),
    18: (256, 98),
    19: (256, 50),
    20: (32, 18),
    21: (256, 110),
    22: (256, 82),
    23: (256, 136),
    24: (1, 1),
    25: (1, 2),
    26: (1, 4),
    27: (1, 8),
    28: (1, 8),
    29: (256, 56),
    30: (1, 2),
    34: (256, 54),
    35: (256, 66),
    39: (32, 17),
    40: (64, 36),
    41: (128, 18),
    42: (64, 18),
    43: (1, 1),
    143: (128, 28),
}


def digest_stream(f, length, guard, advance=lambda n: None, out=None, combined=None):
    digest = hashlib.sha256()
    while length:
        guard()
        block = f.read(min(length, CHUNK))
        if not block:
            raise ValueError("Truncated tensor or shard.")
        if out is not None:
            out.write(block)
        if combined is not None:
            combined.update(block)
        digest.update(block)
        length -= len(block)
        advance(len(block))
    return digest.hexdigest()


def layout(path, guard):
    from .scanner import gguf

    size = path.stat().st_size
    tensors = {}
    with path.open("rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError(f"Missing GGUF signature in {path.name}")
        try:
            meta = gguf(f, size)
            if "tensor_count" not in meta:
                raise ValueError("Unsupported GGUF version.")
            alignment = meta.get("alignment", 32)
            if (
                not isinstance(alignment, int)
                or alignment <= 0
                or alignment > 65536
                or alignment & (alignment - 1)
            ):
                raise ValueError("Invalid GGUF alignment.")
            for _ in range(meta["tensor_count"]):
                guard()
                (n,) = struct.unpack("<Q", f.read(8))
                if not 0 < n <= 65536:
                    raise ValueError("Invalid tensor name length.")
                name = f.read(n).decode()
                (ndim,) = struct.unpack("<I", f.read(4))
                if not 1 <= ndim <= 4 or name in tensors:
                    raise ValueError("Invalid tensor dimensions or duplicate name.")
                dims = struct.unpack("<" + "Q" * ndim, f.read(8 * ndim))
                kind, offset = struct.unpack("<IQ", f.read(12))
                if kind not in BLOCKS:
                    raise ValueError(f"Unsupported tensor type {kind}.")
                block, width = BLOCKS[kind]
                if not all(dims) or dims[0] % block or offset % alignment:
                    raise ValueError("Invalid tensor shape or offset.")
                tensors[name] = (offset, math.prod(dims) // block * width, dims, kind)
            start = (f.tell() + alignment - 1) // alignment * alignment
            end = 0
            for offset, length, _, _ in sorted(tensors.values()):
                if offset < end or start + offset + length > size:
                    raise ValueError("Overlapping or truncated GGUF tensor payload.")
                end = offset + length
            if tensors and size - start - end >= alignment:
                raise ValueError("Unexpected trailing GGUF payload.")
            return meta, {k: (start + v[0], *v[1:]) for k, v in tensors.items()}
        except (struct.error, IndexError, TypeError, UnicodeError) as exc:
            raise ValueError(f"Malformed GGUF header in {path.name}") from exc


def signatures(path, tensors, guard):
    with path.open("rb") as f:
        result = {}
        for name, (offset, length, dims, kind) in tensors.items():
            f.seek(offset)
            result[name] = (dims, kind, digest_stream(f, length, guard))
        return result


def merge(root, record, cancel, report, utility=UTILITY):
    vault = identity(root)
    if not vault:
        raise ValueError("Vault disconnected.")

    def guard():
        if cancel.is_set():
            raise InterruptedError("Merge cancelled. All source parts were retained.")
        if identity(root) != vault:
            raise OSError("Vault disconnected during merge.")

    guard()
    files = sorted(record["files"], key=lambda f: identify(f["path"]).number)
    parts = [identify(f["path"]) for f in files]
    first = parts[0]
    count = first.count or record.get("expected_parts") or len(parts)
    if (
        count < 2
        or [p.number for p in parts] != list(range(1, count + 1))
        or any(
            (p.kind, p.base, p.count) != (first.kind, first.base, first.count)
            for p in parts
        )
    ):
        raise ValueError("Shard sequence is incomplete or inconsistent.")
    paths = [(root / f["path"]).resolve(strict=True) for f in files]
    if len({p.parent for p in paths}) != 1 or any(
        p.name != Path(f["path"]).name for p, f in zip(paths, files)
    ):
        raise ValueError("All shards must be siblings with their original names.")
    dest = inside(
        root, Path("models/GGUF/merged") / str(uuid.UUID(record["id"])) / first.base
    )
    if dest.exists():
        raise FileExistsError(
            "Merged destination already exists. Existing file preserved."
        )
    total = sum(f["size"] for f in files)
    if total > shutil.disk_usage(root).free or (
        volume(root).get("fs", "").upper() == "FAT32" and total >= 2**32
    ):
        raise OSError("Insufficient destination capacity for the merged GGUF.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / (uuid.uuid4().hex + ".merging")
    digests = {}
    tensors = {}
    counts = []
    stamps = []
    done = 0
    joined_hash = hashlib.sha256() if first.kind == "legacy" else None

    def advance(n):
        nonlocal done
        done += n
        report(
            "Checking and joining parts"
            if first.kind == "legacy"
            else "Checking native shards",
            int(45 * done / max(1, total)),
        )

    try:
        from contextlib import nullcontext

        with tmp.open("xb") if first.kind == "legacy" else nullcontext(None) as out:
            for index, (entry, path) in enumerate(zip(files, paths)):
                guard()
                st = path.stat()
                stamps.append((st.st_size, st.st_mtime_ns))
                if st.st_size != entry["size"] or entry.get(
                    "expected_size", st.st_size
                ) not in (None, -1, st.st_size):
                    raise ValueError(f"Size mismatch: {path.name}")
                with path.open("rb") as src:
                    magic = src.read(4)
                    src.seek(0)
                    if (magic == b"GGUF") != (first.kind == "native" or index == 0):
                        raise ValueError(
                            f"Split naming and file signature disagree: {path.name}"
                        )
                    actual = digest_stream(
                        src, st.st_size, guard, advance, out, joined_hash
                    )
                if entry.get("sha256") not in (None, "", "Unknown", actual):
                    raise ValueError(f"Checksum mismatch: {path.name}")
                digests[entry["path"]] = actual
                if first.kind == "native":
                    meta, table = layout(path, guard)
                    if (meta.get("split_no"), meta.get("split_count")) != (
                        index,
                        count,
                    ):
                        raise ValueError(f"Native split metadata mismatch: {path.name}")
                    counts.append(meta.get("split_tensors"))
                    if tensors.keys() & table.keys():
                        raise ValueError("Duplicate tensor across native shards.")
                    tensors.update(signatures(path, table, guard))
        if first.kind == "native":
            if any(c != len(tensors) for c in counts):
                raise ValueError("Native shard tensor set is incomplete.")
            if not utility.is_file():
                raise FileNotFoundError(
                    "The bundled llama-gguf-split utility is missing."
                )
            log = tmp.with_suffix(".merge-log")
            try:
                with log.open("xb") as messages:
                    proc = subprocess.Popen(
                        [str(utility), "--merge", str(paths[0]), str(tmp)],
                        cwd=utility.parent,
                        stdout=messages,
                        stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    try:
                        while proc.poll() is None:
                            guard()
                            written = tmp.stat().st_size if tmp.exists() else 0
                            report(
                                "llama-gguf-split",
                                45 + min(39, int(39 * written / max(1, total))),
                            )
                            cancel.wait(0.15)
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                            proc.wait()
                if proc.returncode:
                    with log.open("rb") as messages:
                        messages.seek(max(0, log.stat().st_size - 1500))
                        raise ValueError(
                            "Native merge failed: "
                            + messages.read().decode(errors="replace")
                        )
            finally:
                if identity(root) == vault:
                    log.unlink(missing_ok=True)
        guard()
        report("Validating merged GGUF", 85)
        meta, table = layout(tmp, guard)
        if not table or meta.get("split_count", 0) > 1:
            raise ValueError("Output is empty or still declares multiple shards.")
        if first.kind == "native" and signatures(tmp, table, guard) != tensors:
            raise ValueError(
                "Merged tensor names, shapes or payloads differ from the sources."
            )
        if first.kind == "legacy" and tmp.stat().st_size != total:
            raise ValueError("Joined length differs from source bytes.")
        with tmp.open("rb") as f:
            output_hash = digest_stream(f, tmp.stat().st_size, guard)
        if joined_hash and output_hash != joined_hash.hexdigest():
            raise ValueError(
                "On-disk merge differs from the concatenated source bytes."
            )
        if stamps != [(p.stat().st_size, p.stat().st_mtime_ns) for p in paths]:
            raise ValueError("A source changed during merge.")
        guard()
        if os.name == "nt":
            os.rename(tmp, dest)
        else:
            os.link(tmp, dest)
            tmp.unlink()
        receipt = {
            "method": first.kind,
            "merged_path": str(dest.relative_to(root)),
            "merged_sha256": output_hash,
            "shard_checksums": digests,
        }
        atomic(
            inside(root, "metadata/models/" + record["id"] + ".merge.json"),
            json.dumps(receipt, indent=2),
        )
        report("Merged and verified", 100)
        return receipt
    finally:
        if identity(root) == vault:
            tmp.unlink(missing_ok=True)
