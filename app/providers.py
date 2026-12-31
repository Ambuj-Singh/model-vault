import json
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

import httpx

from .multipart import identify
from .scanner import EXT, SPLIT

CATALOGS = {
    "ModelScope": "https://modelscope.cn/models?",
    "GitHub Releases": "https://github.com/search?",
    "Ollama Library": "https://ollama.com/search?",
}
CURATED = "failspy/Llama-3-8B-Instruct-abliterated"
SOURCES = json.loads(
    (Path(__file__).resolve().parents[1] / "config/sources.json").read_text("utf-8")
)
PRESETS = [
    "abliterated",
    "abliteration",
    "uncensored",
    "derestricted",
    "refusal removed",
    "abliterated GGUF",
    "abliterated instruct",
]


def token():
    import keyring

    return keyring.get_password("MODEL VAULT", "huggingface") or False


def catalog_url(name, query):
    if name == "GitHub Releases" and re.fullmatch(r"[\w.-]+/[\w.-]+", query):
        return "https://github.com/" + query + "/releases"
    params = {"search": query} if name == "ModelScope" else {"q": query}
    if name == "GitHub Releases":
        params.update(type="repositories")
    return CATALOGS[name] + urlencode(params)


def search(state, query, sort, page, owner="", tag="", params=""):
    from huggingface_hub import HfApi

    key = json.dumps([query, sort, page, owner, tag, params])
    rows = state.rows("SELECT * FROM cache WHERE k=?", (key,))
    if (
        rows
        and time.time() - rows[0]["updated"] < state.get("refresh_hours", 12) * 3600
    ):
        return json.loads(rows[0]["v"]), "Cached"
    try:
        api = HfApi(token=token())
        models = api.list_models(
            search=query or None,
            author=owner or None,
            filter=tag or None,
            num_parameters=params or None,
            sort=sort,
            limit=(page + 1) * 25,
            expand=["downloads", "likes", "lastModified", "tags", "pipeline_tag"],
        )
        result = [
            {
                "name": m.id,
                "downloads": m.downloads,
                "likes": m.likes,
                "updated": str(m.last_modified or "Unknown"),
                "tags": m.tags or [],
                "task": m.pipeline_tag or "Unknown",
            }
            for i, m in enumerate(models)
            if i >= page * 25
        ]
    except Exception:
        if rows:
            return json.loads(rows[0]["v"]), "Offline cache"
        raise
    state.write(
        "INSERT OR REPLACE INTO cache VALUES(?,?,?)",
        (key, json.dumps(result), time.time()),
    )
    return result, "Hugging Face"


def repository(repo):
    from huggingface_hub import HfApi, hf_hub_url

    secret = token()
    info = HfApi(token=secret).model_info(repo, files_metadata=True)
    data = info.card_data.to_dict() if info.card_data else {}
    tags = info.tags or []
    source = "https://huggingface.co/" + repo
    card = "Unknown"
    try:
        with httpx.stream(
            "GET",
            hf_hub_url(repo, "README.md", revision=info.sha),
            headers={"Authorization": "Bearer " + secret} if secret else {},
            follow_redirects=True,
            timeout=8,
        ) as resp:
            if resp.status_code == 200:
                buf = bytearray()
                for chunk in resp.iter_bytes(16384):
                    buf.extend(chunk)
                    if len(buf) >= 192000:
                        break
                card = buf.decode("utf-8", "replace")
    except httpx.HTTPError:
        pass
    meta = {
        "owner": info.author or repo.split("/")[0],
        "repository": source,
        "platform": "Hugging Face",
        "revision": info.sha,
        "license": data.get("license", "Unknown"),
        "base_model": data.get("base_model", "Unknown"),
        "languages": data.get("language", "Unknown"),
        "capabilities": info.pipeline_tag or "Unknown",
        "parameters": getattr(info.safetensors, "total", None) or "Unknown",
        "model_card": card,
        "updated": str(info.last_modified or "Unknown"),
        "release_date": str(info.created_at or "Unknown"),
        "likes": info.likes,
        "downloads": info.downloads,
        "country": "Unknown",
        "classification": [
            t
            for t in tags
            if t.lower()
            in {
                "abliterated",
                "uncensored",
                "instruct",
                "chat",
                "multimodal",
                "quantized",
            }
        ]
        or "Unverified",
    }
    files = []
    meta.update(SOURCES.get(repo, {}))
    meta["publisher"] = meta["owner"]
    meta["family"] = (info.config or {}).get("model_type", "Unknown")
    meta["architecture"] = (info.config or {}).get("architectures", "Unknown")
    meta["text_generation"] = (
        True if info.pipeline_tag == "text-generation" else "Unknown"
    )
    meta["vision"] = (
        True
        if info.pipeline_tag in ("image-text-to-text", "visual-question-answering")
        else "Unknown"
    )
    meta["embedding"] = (
        True
        if info.pipeline_tag in ("feature-extraction", "sentence-similarity")
        else "Unknown"
    )
    meta["description"] = data.get("description", "Unknown")
    companions = {".json", ".model", ".txt", ".tiktoken", ".jinja", ".vocab", ".merges"}
    for f in info.siblings or []:
        ext = Path(f.rfilename).suffix.lower()
        if ext not in EXT | companions and not identify(f.rfilename):
            continue
        files.append(
            {
                "file": f.rfilename,
                "size": f.size,
                "sha": getattr(f.lfs, "sha256", "") or "",
                "repo": repo,
                "revision": info.sha,
                "url": hf_hub_url(repo, f.rfilename, revision=info.sha),
                "meta": meta,
            }
        )
    by_path = {f["file"]: f for f in files}
    for index in files:
        if not index["file"].endswith(".safetensors.index.json"):
            continue
        if index.get("size") is None or index["size"] > 8_000_000:
            raise ValueError("Weight index exceeds the supported metadata size.")
        with httpx.stream(
            "GET",
            index["url"],
            headers={"Authorization": "Bearer " + secret} if secret else {},
            follow_redirects=True,
            timeout=15,
        ) as response:
            response.raise_for_status()
            buf = bytearray()
            for block in response.iter_bytes(32768):
                buf.extend(block)
                if len(buf) > 8_000_000:
                    raise ValueError(
                        "Weight index exceeds the supported metadata size."
                    )
        names = set(json.loads(buf)["weight_map"].values())
        group = index["file"].removesuffix(".index.json")
        for name in names:
            remote = str(PurePosixPath(index["file"]).parent / name)
            if remote not in by_path or not name.endswith(".safetensors"):
                raise ValueError(
                    "The published weight index references a missing shard."
                )
            by_path[remote]["group"] = group
    return meta, files


def variants(files):
    groups = {}
    parts = {}
    for f in files:
        path = Path(f["file"])
        part = identify(path.name)
        if part:
            parts.setdefault((str(path.with_name(part.base)), part.kind), []).append(
                (part, f)
            )
            continue
        if path.suffix.lower() not in EXT:
            continue
        match = SPLIT.match(path.name)
        name = f.get("group") or (
            str(path.with_name(match[1] + match[4])) if match else f["file"]
        )
        groups.setdefault(name, []).append(f)
    for name, group in groups.items():
        m = SPLIT.match(Path(group[0]["file"]).name)
        if m and {int(SPLIT.match(Path(f["file"]).name)[2]) for f in group} != set(
            range(1, int(m[3]) + 1)
        ):
            group.clear()
        if group and Path(group[0]["file"]).suffix.lower() == ".safetensors":
            folder = Path(group[0]["file"]).parent
            companions = [
                dict(f, folder="SAFETENSORS")
                for f in files
                if Path(f["file"]).parent == folder
                and Path(f["file"]).suffix.lower() not in EXT
                and (
                    not f["file"].endswith(".index.json")
                    or Path(f["file"]).name == Path(name).name + ".index.json"
                )
            ]
            group.extend(companions)
    for (name, kind), members in parts.items():
        members.sort(key=lambda item: item[0].number)
        count = members[0][0].count or len(members)
        if (
            count < 2
            or [p.number for p, _ in members] != list(range(1, count + 1))
            or any(p.count not in (0, count) for p, _ in members)
        ):
            continue
        key = name if name not in groups else name + " (" + kind + " parts)"
        groups[key] = [
            dict(
                f,
                folder="GGUF",
                meta={
                    **f.get("meta", {}),
                    "multipart": kind,
                    "part_count": count,
                    "part_number": p.number,
                },
            )
            for p, f in members
        ]
    return {k: v for k, v in groups.items() if v}


def github_release(repo):
    response = httpx.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"Accept": "application/vnd.github+json"},
        timeout=15,
    )
    response.raise_for_status()
    release = response.json()
    meta = {
        "owner": repo.split("/")[0],
        "repository": release["html_url"],
        "platform": "GitHub Releases",
        "revision": release["tag_name"],
        "model_card": release.get("body") or "Unknown",
        "publisher": release.get("author", {}).get("login", "Unknown"),
        "updated": release["published_at"],
        "country": "Unknown",
        "license": "Unknown",
        "base_model": "Unknown",
    }
    files = []
    for asset in release.get("assets", []):
        if Path(asset["name"]).suffix.lower() in EXT or identify(asset["name"]):
            algo, _, digest = (asset.get("digest") or "").partition(":")
            files.append(
                {
                    "file": asset["name"],
                    "size": asset["size"],
                    "repo": repo,
                    "url": asset["url"],
                    "revision": str(asset["id"]),
                    "sha": digest if algo == "sha256" else "",
                    "meta": meta,
                }
            )
    return meta, files
