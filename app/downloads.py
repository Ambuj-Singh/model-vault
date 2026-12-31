import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .db import connect, now
from .providers import token
from .scanner import checksum
from .storage import identity, inside, volume


class Hold(Exception):
    def __init__(self, state, reason):
        self.state = state
        super().__init__(reason)


def clean(name):
    if hasattr(os.path, "isreserved") and os.path.isreserved(name):
        raise ValueError("Unsafe file name")
    if (
        not name
        or name in (".", "..")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or name.endswith((" ", "."))
        or name.split(".")[0].upper()
        in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *("COM" + str(i) for i in range(10)),
            *("LPT" + str(i) for i in range(10)),
        }
    ):
        raise ValueError("Unsafe file name")
    return name


def stable_url(url, local=False):
    p = urlsplit(url)
    if (
        not p.hostname
        or p.username
        or p.password
        or p.query
        or p.fragment
        or not (
            p.scheme == "https"
            or local
            and p.scheme == "http"
            and p.hostname == "127.0.0.1"
        )
    ):
        raise ValueError(
            "Use a permanent HTTPS file URL without credentials, query or fragment."
        )
    return url


class Engine:
    def __init__(self, state):
        self.db = state
        self.work = {}
        self.speeds = {}
        self.averages = {}
        self.db.write(
            "UPDATE jobs SET status=? WHERE status='Running'",
            ("Queued" if state.get("auto_resume", True) else "Paused",),
        )

    def enqueue(self, vault, entries, local=False, root=None):
        remaining = 0
        with connect(self.db.path) as db:
            for e in entries:
                url = stable_url(e["url"], local)
                parts = e["file"].split("/")
                for part in parts:
                    clean(part)
                ext = Path(parts[-1]).suffix.upper()[1:]
                folder = e.get("folder", ext)
                folder = (
                    folder
                    if folder in ("GGUF", "SAFETENSORS", "ONNX", "GPTQ", "AWQ")
                    else "OTHER"
                )
                repo = e.get("repo", "")
                directory = self.db.get("download_folder", "models")
                prefix = [clean(p) for p in directory.replace("\\", "/").split("/")]
                dest = Path(
                    *prefix,
                    folder,
                    *(clean(p) for p in (repo.split("/") if repo else ["Direct"])),
                    *parts,
                )
                existing = db.execute(
                    "SELECT * FROM jobs WHERE vault=? AND dest=?",
                    (vault, str(dest)),
                ).fetchone()
                if root and e.get("meta", {}).get("multipart"):
                    target = inside(root, dest)
                    if existing and (existing["url"], existing["revision"]) == (
                        url,
                        e.get("revision", ""),
                    ):
                        if existing["status"] == "Complete" and not target.exists():
                            db.execute(
                                "UPDATE jobs SET status='Queued',done=0,digest='',validator='',retries=0,wake=0 WHERE id=?",
                                (existing["id"],),
                            )
                        elif existing["status"] in (
                            "Paused",
                            "Error",
                            "Waiting for storage",
                            "Complete",
                        ):
                            db.execute(
                                "UPDATE jobs SET status='Queued',retries=0,wake=0 WHERE id=?",
                                (existing["id"],),
                            )
                        partial = inside(
                            root, "downloads/incomplete/" + existing["id"] + ".part"
                        )
                        if not target.exists():
                            remaining += max(
                                0,
                                (e.get("size") or 0)
                                - (partial.stat().st_size if partial.exists() else 0),
                            )
                        continue
                    if not target.exists():
                        remaining += e.get("size") or 0
                if (
                    existing
                    and e.get("folder") == "SAFETENSORS"
                    and (existing["url"], existing["revision"])
                    == (url, e.get("revision", ""))
                ):
                    continue
                db.execute(
                    """INSERT INTO jobs(id,vault,url,dest,repo,revision,size,sha,meta)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        uuid.uuid4().hex,
                        vault,
                        url,
                        str(dest),
                        repo,
                        e.get("revision", ""),
                        e.get("size") or -1,
                        e.get("sha", "") or "",
                        json.dumps(e.get("meta", {})),
                    ),
                )
            if root and (
                identity(root) != vault or remaining > shutil.disk_usage(root).free
            ):
                raise ValueError(
                    "Storage is disconnected or lacks space for the remaining parts."
                )

    def jobs(self, vault):
        return self.db.rows(
            "SELECT * FROM jobs WHERE vault=? ORDER BY priority DESC,rowid", (vault,)
        )

    def set(self, key, **values):
        self.db.write(
            "UPDATE jobs SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
            (*values.values(), key),
        )

    def stop(self, key):
        if key in self.work:
            self.work[key][1].set()
        else:
            self.set(key, status="Paused")

    def tick(self, root, vault):
        for key, (thread, event) in list(self.work.items()):
            if not thread.is_alive():
                self.db.write(
                    "UPDATE jobs SET status='Paused',error='Worker interrupted. Resume to verify the saved partial.' WHERE id=? AND status='Running'",
                    (key,),
                )
                del self.work[key]
                self.speeds.pop(key, None)
        if not root or identity(root) != vault:
            return
        limit = self.db.get("concurrent", 2)
        for job in self.jobs(vault):
            if len(self.work) >= limit:
                break
            if (
                job["status"] == "Queued"
                and job["wake"] <= time.time()
                and job["id"] not in self.work
            ):
                event = threading.Event()
                thread = threading.Thread(
                    target=self.run, args=(root, job, event), daemon=True
                )
                self.work[job["id"]] = (thread, event)
                self.set(job["id"], status="Running", error="")
                try:
                    thread.start()
                except RuntimeError:
                    self.work.pop(job["id"], None)
                    self.set(
                        job["id"],
                        status="Error",
                        error="Unable to start worker. Retry the transfer.",
                    )

    def run(self, root, j, event):
        key = j["id"]
        try:
            self.transfer(root, j, event)
        except Hold as exc:
            self.set(key, status=exc.state, error=str(exc))
        except Exception as exc:
            if identity(root) != j["vault"]:
                self.set(
                    key,
                    status="Waiting for storage",
                    error="Reconnect this vault, then resume.",
                )
            elif event.is_set():
                self.set(
                    key,
                    status="Paused",
                    error="Transfer interrupted. Partial retained.",
                )
            elif isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                self.set(
                    key, status="Paused", error="Drive full. Free space and resume."
                )
            elif isinstance(
                exc, httpx.HTTPStatusError
            ) and exc.response.status_code in (401, 403, 404):
                self.set(
                    key,
                    status="Error",
                    error=f"HTTP {exc.response.status_code}. Check source access and credentials.",
                )
            elif isinstance(exc, httpx.HTTPError):
                retry = j["retries"] + 1
                self.set(
                    key,
                    status="Queued" if retry <= self.db.get("retries", 4) else "Error",
                    retries=retry,
                    wake=time.time() + min(300, 2 ** min(8, retry)),
                    error=type(exc).__name__,
                )
            else:
                self.set(
                    key,
                    status="Error",
                    error=type(exc).__name__
                    + ": check storage, permissions and source.",
                )
        finally:
            self.speeds.pop(key, None)
            self.averages.pop(key, None)
            row = self.db.rows("SELECT status FROM jobs WHERE id=?", (key,))
            if row:
                self.db.log(f"{row[0]['status']}  {j['dest']}")

    def transfer(self, root, j, event):
        key = j["id"]

        def guard():
            if identity(root) != j["vault"]:
                raise Hold(
                    "Waiting for storage", "Reconnect the selected vault and resume."
                )
            if event.is_set():
                raise Hold("Paused", "Partial data retained.")

        guard()
        filesystem = volume(root).get("fs", "").upper()
        if filesystem == "FAT32" and j["size"] >= 2**32:
            raise Hold("Error", "File exceeds the FAT32 limit.")
        part = inside(root, "downloads/incomplete/" + key + ".part")
        dest = inside(root, j["dest"])
        if dest.exists():
            if (j["sha"] or j["digest"] and j["done"] == j["size"]) and checksum(
                dest, event
            ) == (j["sha"] or j["digest"]):
                self.set(key, status="Complete", done=dest.stat().st_size, stamp=now())
                return
            raise Hold(
                "Conflict", "Destination already exists. Existing file preserved."
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        offset = part.stat().st_size if part.exists() else 0
        size = j["size"]
        hasher = hashlib.sha256()
        uncommitted = 0
        if offset:
            with part.open("rb") as f:
                remaining = j["done"]
                while remaining:
                    guard()
                    block = f.read(min(remaining, 4 * 1024 * 1024))
                    if not block:
                        raise Hold(
                            "Restart required",
                            "Saved checkpoint extends past the partial file.",
                        )
                    hasher.update(block)
                    remaining -= len(block)
                if j["digest"] and j["digest"] != hasher.hexdigest():
                    raise Hold(
                        "Restart required",
                        "Partial data differs from the saved checkpoint.",
                    )
            uncommitted = offset - j["done"]
            offset = j["done"]
        elif j["done"]:
            raise Hold("Restart required", "Saved partial file is missing.")
        if offset and not j["validator"] and not (j["sha"] and j["revision"]):
            raise Hold("Restart required", "Source has no usable resume validator.")
        if offset != size or not offset or uncommitted:
            headers = {"Accept-Encoding": "identity"}
            if urlsplit(j["url"]).hostname == "api.github.com" and j["repo"]:
                headers["Accept"] = "application/octet-stream"
            if offset:
                headers["Range"] = f"bytes={offset}-"
                if j["validator"]:
                    headers["If-Range"] = j["validator"]
            if j["repo"] and urlsplit(j["url"]).hostname == "huggingface.co":
                secret = token()
                if secret:
                    headers["Authorization"] = "Bearer " + secret
            with (
                httpx.Client(follow_redirects=True, timeout=20) as client,
                client.stream("GET", j["url"], headers=headers) as response,
            ):
                if offset and response.status_code in (200, 412, 416):
                    raise Hold(
                        "Restart required",
                        "Source changed or declined the requested byte range.",
                    )
                response.raise_for_status()
                if (
                    response.headers.get("Content-Encoding", "identity").lower()
                    != "identity"
                ):
                    raise Hold("Error", "Source returned an encoded representation.")
                etag = response.headers.get("etag", "")
                validator = (
                    etag
                    if etag and not etag.startswith("W/")
                    else response.headers.get("Last-Modified", "")
                )
                if offset and j["validator"] and j["validator"] != validator:
                    raise Hold("Restart required", "Remote validator changed.")
                if offset or response.status_code == 206:
                    match = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+)",
                        response.headers.get("Content-Range", ""),
                    )
                    if (
                        response.status_code != 206
                        or not match
                        or int(match[1]) != offset
                        or int(match[2]) + 1 != int(match[3])
                    ):
                        raise Hold("Restart required", "Invalid Content-Range.")
                    total = int(match[3])
                else:
                    total = int(response.headers.get("Content-Length", size))
                if size >= 0 and total != size:
                    raise Hold("Restart required", "Remote size changed.")
                size = total
                if size < 0 and not j["sha"]:
                    raise Hold(
                        "Error", "Source supplies neither size nor a trusted checksum."
                    )
                if filesystem == "FAT32" and size >= 2**32:
                    raise Hold("Error", "File exceeds the FAT32 limit.")
                if size - offset > shutil.disk_usage(root).free:
                    raise Hold("Paused", "Insufficient space for remaining bytes.")
                guard()
                self.set(key, size=size, validator=validator)
                start = last = time.monotonic()
                done = offset
                last_bytes = offset
                cap = self.db.get("speed", 0) * 1024
                with part.open("r+b" if part.exists() else "xb") as f:
                    f.seek(offset)
                    try:
                        for block in response.iter_raw(256 * 1024):
                            guard()
                            if size >= 0 and done + len(block) > size:
                                raise Hold("Error", "Response exceeds expected size.")
                            overlap = min(uncommitted, len(block))
                            if overlap and f.read(overlap) != block[:overlap]:
                                raise Hold(
                                    "Restart required",
                                    "Uncommitted partial data differs from the source.",
                                )
                            uncommitted -= overlap
                            f.write(block[overlap:])
                            hasher.update(block)
                            done += len(block)
                            elapsed = max(0.001, time.monotonic() - start)
                            self.averages[key] = (done - offset) / elapsed
                            if time.monotonic() - last >= 0.6:
                                self.speeds[key] = (done - last_bytes) / max(
                                    0.001, time.monotonic() - last
                                )
                                last_bytes = done
                                f.flush()
                                os.fsync(f.fileno())
                                self.set(key, done=done, digest=hasher.hexdigest())
                                last = time.monotonic()
                            if cap:
                                deadline = start + (done - offset) / cap
                                while time.monotonic() < deadline:
                                    event.wait(
                                        min(0.5, max(0, deadline - time.monotonic()))
                                    )
                                    guard()
                    finally:
                        f.flush()
                        os.fsync(f.fileno())
                        self.set(key, done=done, digest=hasher.hexdigest())
                if size >= 0 and done != size:
                    raise httpx.ReadError("Short response")
        guard()
        digest = hasher.hexdigest()
        if size >= 0 and part.stat().st_size != size:
            raise Hold(
                "Restart required", "Partial length differs from the remote object."
            )
        if j["sha"] and digest.lower() != j["sha"].lower():
            raise Hold("Restart required", "SHA256 mismatch. Partial retained.")
        if self.db.get("verify_disk", True) and checksum(part, event) != digest:
            raise Hold("Restart required", "On-disk checksum mismatch.")
        guard()
        count = part.stat().st_size
        self.set(key, done=count, size=count, digest=digest)
        if os.name == "nt":
            os.rename(part, dest)
        else:
            os.link(part, dest)
            part.unlink()
        self.set(key, status="Complete", stamp=now(), error="")
