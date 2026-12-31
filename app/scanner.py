import csv
import hashlib
import io
import json
import os
import re
import struct
import uuid
import zipfile
from pathlib import Path

from .db import connect, now, schema_version
from .hardware import estimate
from .multipart import identify
from .storage import atomic, identity, inside, volume

SPLIT = re.compile(r"^(.*)-(\d{5})-of-(\d{5})(\.[^.]+)$", re.IGNORECASE)
EXT = {".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ggml", ".onnx"}
FIELDS = """family base_model parent_model developer publisher owner description release_date updated
base_organization country tuning_organization tuning_country quantization_publisher quantization_country
country_source country_verification parameters active_parameters architecture quantization context vocabulary
languages capabilities text_generation vision coding reasoning tool_calling embedding classification
estimated_min_ram estimated_recommended_ram estimated_vram cpu_feasibility gpu_feasibility compatibility
platform repository url revision license model_card download_date downloads likes volume_id""".split()


def checksum(path, cancel=None):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(4 * 1024 * 1024):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Verification interrupted")
            digest.update(block)
    return digest.hexdigest()


def gguf(f, size):
    version, tensors, count = struct.unpack("<IQQ", f.read(20))
    if version not in (2, 3):
        return {"integrity": "Unsupported GGUF version"}
    if count > 100000 or tensors > 1000000:
        raise ValueError()
    types = ("B", "b", "H", "h", "I", "i", "f", "?", None, None, "Q", "q", "d")

    def string(keep):
        (n,) = struct.unpack("<Q", f.read(8))
        if n > size - f.tell():
            raise ValueError()
        if keep and n <= 65536:
            return f.read(n).decode("utf-8", "replace")
        f.seek(n, 1)

    result = {"tensor_count": tensors}
    for _ in range(count):
        key = string(True) or ""
        field = {
            "general.architecture": "architecture",
            "general.name": "name",
            "split.no": "split_no",
            "split.count": "split_count",
            "split.tensors.count": "split_tensors",
            "general.alignment": "alignment",
            "general.parameter_count": "parameters",
            "tokenizer.ggml.tokens": "vocabulary",
        }.get(key)
        if key.endswith(".context_length"):
            field = "context"
        (kind,) = struct.unpack("<I", f.read(4))
        if kind == 8:
            value = string(bool(field))
        elif kind == 9:
            subtype, length = struct.unpack("<IQ", f.read(12))
            if length > 10000000 or subtype == 9:
                raise ValueError()
            value = length
            if subtype == 8:
                for _ in range(length):
                    string(False)
            else:
                f.seek(struct.calcsize("<" + types[subtype]) * length, 1)
        else:
            fmt = "<" + types[kind]
            (value,) = struct.unpack(fmt, f.read(struct.calcsize(fmt)))
        if f.tell() > size:
            raise ValueError()
        if field and value is not None:
            result[field] = value
    return result


def inspect(p):
    ext = p.suffix.lower()
    size = p.stat().st_size
    with p.open("rb") as f:
        magic = f.read(4)
        if magic == b"GGUF":
            return {"format": "GGUF", **gguf(f, size)}
        if ext == ".gguf":
            raise ValueError()
        if ext == ".safetensors" or (
            p.parent.name == "blobs"
            and len(magic) == 4
            and 2 <= int.from_bytes(magic, "little") <= 16000000
        ):
            f.seek(0)
            (n,) = struct.unpack("<Q", f.read(8))
            if n > min(size - 8, 16000000):
                raise ValueError()
            header = json.loads(f.read(n))
            tensors = [v for k, v in header.items() if k != "__metadata__"]
            if not tensors or any(
                not 0 <= v["data_offsets"][0] <= v["data_offsets"][1] <= size - 8 - n
                for v in tensors
            ):
                raise ValueError()
            return {"format": "SAFETENSORS"}
        if ext in (".ggml", ".onnx"):
            return {"format": ext[1:].upper()}
        if ext in (".bin", ".pt", ".pth"):
            if magic.startswith(b"PK") and size > 22:
                try:
                    with zipfile.ZipFile(f) as archive:
                        if any(
                            n == "data.pkl" or n.endswith("/data.pkl")
                            for n in archive.namelist()
                        ):
                            return {"format": ext[1:].upper()}
                except zipfile.BadZipFile:
                    pass
            if magic.startswith(b"\x80") and (
                (p.parent / "config.json").is_file()
                or p.name.startswith("pytorch_model")
            ):
                return {"format": ext[1:].upper()}


def inventory(root):
    with connect(inside(root, "database/vault.db")) as db:
        version = schema_version(db)
        if version == 0:
            db.executescript("""
        CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY,size INTEGER,mtime INTEGER,info TEXT);
        CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,data TEXT);
        CREATE TABLE IF NOT EXISTS annotations(id TEXT PRIMARY KEY,fav INTEGER,notes TEXT,tags TEXT);
        PRAGMA user_version=1;
        """)
        if version < 2:
            db.executescript("""
            BEGIN IMMEDIATE;
            CREATE INDEX IF NOT EXISTS file_size ON files(size);
            PRAGMA user_version=2;
            COMMIT;
            """)
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM records")]


def scan(root, start, cancel, provenance=None, progress=lambda detail: None):
    folders = 0
    examined = 0
    skipped = 0

    def inaccessible(error):
        nonlocal skipped
        if not identity(root):
            raise OSError("Vault disconnected during scan") from error
        skipped += 1

    provenance = provenance or {}
    previous = inventory(root)
    prior_sets = {}
    for old_record in previous:
        if old_record["files"] and all(
            identify(f["path"]) for f in old_record["files"]
        ):
            old_path = Path(old_record["files"][0]["path"])
            old_part = identify(old_path.name)
            prior_sets[(old_path.with_name(old_part.base), old_part.kind)] = old_record[
                "id"
            ]
    saved = {
        f["path"]: {
            **{k: r.get(k, "Unknown") for k in FIELDS},
            "sha256": f["sha256"],
            "url": f.get("url", r.get("url", "Unknown")),
            "expected_size": f.get("expected_size", f["size"]),
            "part_count": r["expected_parts"],
            "download_status": f.get("download_status", "Available"),
            "published_checksum": f.get("published_checksum", False),
        }
        for r in previous
        for f in r["files"]
        if r.get("download_date", "Unknown") != "Unknown"
    }
    vol = volume(root).get("id", "Unknown")
    vault = identity(root)
    manifest_names = {}
    shard_names = {}
    with connect(inside(root, "database/vault.db")) as db:
        starts = start if isinstance(start, list) else [start]
        for directory, dirs, names in (
            entry for base in starts for entry in os.walk(base, onerror=inaccessible)
        ):
            if cancel.is_set():
                db.rollback()
                return None
            folders += 1
            examined += len(names)
            progress(
                f"{folders:,} folders  ·  {examined:,} files  ·  {Path(directory).name[:46]}"
            )
            dirs[:] = [
                d
                for d in dirs
                if d.lower()
                not in {
                    ".git",
                    ".venv",
                    "node_modules",
                    "$recycle.bin",
                    "system volume information",
                    "windows",
                }
                and not (Path(directory) / d).is_junction()
                and not (Path(directory) / d).is_symlink()
            ]
            for name in names:
                if cancel.is_set():
                    db.rollback()
                    return None
                p = Path(directory) / name
                if "manifests" in p.parts and not p.is_symlink():
                    try:
                        if p.stat().st_size < 2_000_000:
                            m = json.loads(p.read_bytes())
                            base = next(d for d in p.parents if d.name == "manifests")
                            for layer in m.get("layers", []):
                                digest = layer.get("digest", "")
                                if (
                                    layer.get("mediaType")
                                    == "application/vnd.ollama.image.model"
                                    and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                                ):
                                    blob = (
                                        base.parent / "blobs" / digest.replace(":", "-")
                                    )
                                    manifest_names[os.path.relpath(blob, root)] = (
                                        p.relative_to(base).as_posix()
                                    )
                    except (
                        OSError,
                        ValueError,
                        KeyError,
                        TypeError,
                        AttributeError,
                        StopIteration,
                    ):
                        pass
                if name.endswith(".safetensors.index.json") and not p.is_symlink():
                    try:
                        if p.stat().st_size < 8_000_000:
                            weights = set(
                                json.loads(p.read_bytes())["weight_map"].values()
                            )
                            for w in weights:
                                if Path(w).name == w and w.endswith(".safetensors"):
                                    shard_names[os.path.relpath(p.parent / w, root)] = (
                                        os.path.relpath(
                                            p.with_suffix("").with_suffix(""), root
                                        ),
                                        len(weights),
                                    )
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        pass
                if (
                    p.suffix.lower() not in EXT
                    and not identify(name)
                    and p.parent.name != "blobs"
                    and not (
                        p.suffix.lower() == ".part"
                        and p.parent == root / "downloads/incomplete"
                    )
                ):
                    continue
                try:
                    if p.is_symlink():
                        continue
                    key = os.path.relpath(p, root)
                    st = p.stat()
                    old = db.execute(
                        "SELECT size,mtime FROM files WHERE path=?", (key,)
                    ).fetchone()
                    if old and tuple(old) == (st.st_size, st.st_mtime_ns):
                        continue
                    try:
                        info = (
                            {"format": "PARTIAL", "integrity": "Incomplete download"}
                            if p.suffix.lower() == ".part"
                            else {"format": "GGUF"}
                            if identify(name) and identify(name).kind == "legacy"
                            else inspect(p)
                        )
                    except (
                        ValueError,
                        KeyError,
                        TypeError,
                        IndexError,
                        AttributeError,
                        struct.error,
                    ):
                        info = (
                            {
                                "format": p.suffix[1:].upper(),
                                "integrity": "Invalid header",
                            }
                            if p.suffix
                            else None
                        )
                    if info:
                        config = p.parent / "config.json"
                        if config.is_file() and config.stat().st_size < 2_000_000:
                            try:
                                cfg = json.loads(config.read_bytes())
                                info.update(
                                    {
                                        field: cfg[k]
                                        for k, field in [
                                            ("model_type", "architecture"),
                                            ("max_position_embeddings", "context"),
                                            ("vocab_size", "vocabulary"),
                                        ]
                                        if k in cfg
                                    }
                                )
                                if all(
                                    isinstance(cfg.get(k), int) and cfg[k] > 0
                                    for k in (
                                        "hidden_size",
                                        "num_attention_heads",
                                        "num_hidden_layers",
                                    )
                                ):
                                    info["layers"] = cfg["num_hidden_layers"]
                                    heads = cfg.get(
                                        "num_key_value_heads",
                                        cfg["num_attention_heads"],
                                    )
                                    if isinstance(heads, int):
                                        info["kv_width"] = (
                                            cfg["hidden_size"]
                                            // cfg["num_attention_heads"]
                                            * heads
                                        )
                            except (ValueError, TypeError):
                                pass
                        quant = re.search(
                            r"(?:^|[._-])(Q[2-8](?:_[A-Z0-9]+)*|BF16|FP16)(?=[.-]|$)",
                            p.stem,
                            re.IGNORECASE,
                        )
                        if quant:
                            info["quantization"] = quant[1].upper()
                        db.execute(
                            "INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                            (key, st.st_size, st.st_mtime_ns, json.dumps(info)),
                        )
                    else:
                        db.execute("DELETE FROM files WHERE path=?", (key,))
                except (OSError, ValueError):
                    skipped += 1
                    continue
        groups = {}
        duplicate_sizes = {
            r[0]
            for r in db.execute(
                "SELECT size FROM files GROUP BY size HAVING count(*)>1"
            )
        }
        stamp = now()
        rows = {
            r["path"].casefold(): r
            for r in db.execute("SELECT * FROM files ORDER BY path")
        }
        for folded, source in provenance.items():
            if source.get("multipart") and folded not in rows:
                rows[folded] = {
                    "path": source["dest"],
                    "size": 0,
                    "info": '{"format":"GGUF"}',
                }
        for row in rows.values():
            if cancel.is_set():
                db.rollback()
                return None
            rel = Path(row["path"])
            match = SPLIT.match(rel.name)
            group = rel.with_name(match[1] + match[4]) if match else rel
            expected = int(match[3]) if match else 1
            part = identify(rel.name)
            if part:
                group = rel.with_name(part.base)
            if str(rel) in shard_names:
                index_path, expected = shard_names[str(rel)]
                group = Path(index_path)
            key = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL, str(group) + (("#" + part.kind) if part else "")
                )
            )
            if part:
                key = prior_sets.get((group, part.kind), key)
            info = json.loads(row["info"])
            source = provenance.get(str(rel).casefold(), saved.get(str(rel), {}))
            if part:
                expected = part.count or source.get("part_count") or part.number
                info["multipart"] = part.kind
            exists = (root / rel).is_file()
            if info.get("format") == "PARTIAL" and not exists:
                db.execute("DELETE FROM files WHERE path=?", (str(rel),))
                continue
            if str(rel) in manifest_names:
                info.update(name=manifest_names[str(rel)], platform="Ollama")
            expected_hash = source.get("sha256", "Unknown")
            if (
                exists
                and info.get("format") != "PARTIAL"
                and (row["size"] in duplicate_sizes or expected_hash != "Unknown")
                and not info.get("fingerprint")
            ):
                if cancel.is_set():
                    db.rollback()
                    return None
                try:
                    progress(f"Checking SHA256  ·  {rel.name[:65]}")
                    with (root / rel).open("rb") as stream:
                        digest = hashlib.sha256()
                        while chunk := stream.read(4 * 1024 * 1024):
                            if cancel.is_set():
                                db.rollback()
                                return None
                            digest.update(chunk)
                        info["fingerprint"] = digest.hexdigest()
                    db.execute(
                        "UPDATE files SET info=? WHERE path=?",
                        (json.dumps(info), str(rel)),
                    )
                except OSError:
                    skipped += 1
            if (
                expected_hash != "Unknown"
                and exists
                and info.get("fingerprint")
                and not info.get("integrity")
            ):
                info["integrity"] = (
                    (
                        "Verified SHA256"
                        if source.get("published_checksum")
                        else "Local fingerprint matches"
                    )
                    if expected_hash == info["fingerprint"]
                    else "Checksum mismatch"
                )
            if key not in groups:
                groups[key] = {
                    **dict.fromkeys(FIELDS, "Unknown"),
                    **source,
                    **info,
                    "id": key,
                    "name": info.get("name", group.stem),
                    "files": [],
                    "size": 0,
                    "integrity": info.get("integrity", "Unverified"),
                    "status": "Incomplete download"
                    if info.get("format") == "PARTIAL"
                    else "Available",
                    "last_scan": stamp,
                    "volume_id": vol,
                    "favorite": False,
                    "notes": "",
                    "tags": [],
                    "expected_parts": expected,
                }
            record = groups[key]
            record["expected_parts"] = max(expected, record["expected_parts"])
            exists = (root / rel).is_file()
            record["files"].append(
                {
                    "path": str(rel),
                    "size": row["size"],
                    "sha256": source.get("sha256", info.get("fingerprint", "Unknown")),
                    "fingerprint": info.get("fingerprint", "Unknown"),
                    "published_checksum": source.get("published_checksum", False),
                    "present": exists,
                    "expected_size": source.get("expected_size", row["size"]),
                    "url": source.get("url", "Unknown"),
                    "download_status": "Missing"
                    if not exists and source.get("download_status") == "Complete"
                    else source.get(
                        "download_status", "Available" if exists else "Missing"
                    ),
                }
            )
            if info.get("integrity") and record["integrity"] not in (
                "Checksum mismatch",
                "Invalid header",
                "Invalid GGUF header",
            ):
                record["integrity"] = info["integrity"]
            record["size"] += row["size"]
            if not exists:
                record["status"] = "Missing"
        if cancel.is_set() or identity(root) != vault:
            db.rollback()
            return None
        progress("Updating inventory…")
        db.execute("DELETE FROM records")
        for key, r in groups.items():
            if cancel.is_set():
                db.rollback()
                return None
            if len(r["files"]) < r["expected_parts"]:
                r["status"] = "Incomplete set"
            if r.get("multipart"):
                receipt = inside(root, "metadata/models/" + key + ".merge.json")
                if receipt.exists():
                    details = json.loads(receipt.read_text("utf-8"))
                    if inside(root, details["merged_path"]).is_file():
                        r.update(details)
                if not all(f["present"] for f in r["files"]) or r["expected_parts"] < 2:
                    r["status"] = "Incomplete set"
            r.update(estimate(r))
            ann = db.execute(
                "SELECT fav,notes,tags FROM annotations WHERE id=?", (key,)
            ).fetchone()
            if ann:
                r.update(favorite=bool(ann[0]), notes=ann[1], tags=json.loads(ann[2]))
            db.execute(
                "INSERT OR REPLACE INTO records VALUES (?,?)", (key, json.dumps(r))
            )
    if identity(root) != vault:
        return None
    export(root, list(groups.values()))
    for r in groups.values():
        if identity(root) != vault:
            return None
        if r.get("download_date", "Unknown") == "Unknown":
            continue
        model_file = inside(root, "metadata/models/" + r["id"] + ".json")
        data = {
            k: r[k]
            for k in [
                "id",
                "name",
                "files",
                "revision",
                "repository",
                "license",
                "download_date",
            ]
        }
        contents = json.dumps(data, indent=2, ensure_ascii=False)
        if not model_file.exists() or model_file.read_text("utf-8") != contents:
            atomic(model_file, contents)
        card = inside(root, "metadata/model_cards/" + r["id"] + ".md")
        if r.get("model_card", "Unknown") != "Unknown" and not card.exists():
            atomic(card, r["model_card"])
        hashes = inside(root, "metadata/checksums/" + r["id"] + ".sha256")
        text = "".join(
            f"{f['sha256']}  {f['path']}\n"
            for f in r["files"]
            if f["sha256"] != "Unknown"
        )
        if text and (not hashes.exists() or hashes.read_text("utf-8") != text):
            atomic(hashes, text)
    progress(f"{examined:,} files checked  ·  {skipped:,} skipped")
    return list(groups.values())


def export(root, records):
    atomic(
        inside(root, "index.json"), json.dumps(records, indent=2, ensure_ascii=False)
    )
    out = io.StringIO(newline="")
    cols = [
        "id",
        "name",
        "format",
        "size",
        "status",
        "integrity",
        "files",
        "multipart",
        "expected_parts",
        "merged_path",
        "merged_sha256",
        "shard_checksums",
        "favorite",
        "notes",
        "tags",
        "last_scan",
        *FIELDS,
    ]
    writer = csv.DictWriter(out, cols, extrasaction="ignore")
    writer.writeheader()
    for r in records:
        values = {
            k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
            for k, v in r.items()
        }
        writer.writerow(
            {
                k: (
                    "'" + v
                    if isinstance(v, str)
                    and v.startswith(("=", "+", "-", "@", "\t", "\r"))
                    else v
                )
                for k, v in values.items()
            }
        )
    atomic(inside(root, "index.csv"), "\ufeff" + out.getvalue())
