"""Identify the exact printing by comparing the photo with official card images (DINOv3 embeddings on the Spark).

Reading a collector number off a 720x1280 glasses frame is unreliable; artwork, frame and layout are not.
Candidates are every printing whose name matches what the model read; embeddings of catalog images are cached.
"""

import asyncio
import base64
import io
import json
import re
from pathlib import Path

import httpx
from PIL import Image

from ..config import get_settings
from . import catalog, http

_vec_cache: dict[str, list[float]] = {}


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower().replace("é", "e"))


# Card-name suffixes that mark a different card of the same Pokémon (the read often drops or garbles them:
# "Pikachu V" for Pikachu VMAX, "Dragapult" for Dragapult ex)
SUFFIX = re.compile(r"\b(vmax|vstar|v-union|v|gx|ex|ex\.\d+|lv\.?\s?x|lv\.?\s?\d+|break|prime|legend|δ|star|★)\b", re.I)


def base_name(s: str | None) -> str:
    """The Pokémon itself: "Pikachu VMAX" / "Pikachu V" / "Pikachu ex" -> "pikachu"."""
    return _norm(SUFFIX.sub(" ", (s or "").replace("δ", " ")))


def _cache_dir() -> Path:
    p = Path(get_settings().data_dir) / "embeddings"
    p.mkdir(parents=True, exist_ok=True)
    return p


async def available() -> bool:
    url = get_settings().embed_url
    if not url:
        return False
    try:
        return (await http.client().get(url + "/health", timeout=3)).status_code == 200
    except httpx.HTTPError:
        return False


async def _embed(jpegs: list[bytes]) -> list[list[float]]:
    r = await http.client().post(get_settings().embed_url + "/embed",
                                 json={"images": [base64.b64encode(j).decode() for j in jpegs]}, timeout=60)
    r.raise_for_status()
    return r.json()["vectors"]


async def _candidate_vectors(cands: list[dict]) -> list[tuple[dict, list[float]]]:
    todo = []
    for c in cands:
        if c["id"] not in _vec_cache:
            f = _cache_dir() / f"{c['id']}.json"
            if f.is_file():
                _vec_cache[c["id"]] = json.loads(f.read_text())
            else:
                todo.append(c)

    async def fetch(c):
        try:
            r = await http.client().get(c["image"] + "/low.webp", timeout=15)
            r.raise_for_status()
            buf = io.BytesIO()
            Image.open(io.BytesIO(r.content)).convert("RGB").save(buf, "JPEG", quality=92)
            return c, buf.getvalue()
        except (httpx.HTTPError, OSError):
            return c, None

    got = [x for x in await asyncio.gather(*(fetch(c) for c in todo)) if x[1]]
    for i in range(0, len(got), 32):
        chunk = got[i:i + 32]
        for (c, _), v in zip(chunk, await _embed([j for _, j in chunk])):
            _vec_cache[c["id"]] = v
            (_cache_dir() / f"{c['id']}.json").write_text(json.dumps(v))
    return [(c, _vec_cache[c["id"]]) for c in cands if c["id"] in _vec_cache]


async def match(card_jpeg: bytes, name: str) -> dict | None:
    """Ranked printings for this photo among cards named `name`. None if no candidates."""
    try:
        res = await catalog._get(f"{get_settings().tcgdex_base}/cards", {"name": name}) or []
    except catalog.CatalogError:
        return None
    cands = [c for c in res if _norm(c.get("name")) == _norm(name) and c.get("image")]
    if not cands:
        return None
    pairs = await _candidate_vectors(cands[:120])
    if not pairs:
        return None
    q = (await _embed([card_jpeg]))[0]
    scored = sorted(((sum(a * b for a, b in zip(q, v)), c) for c, v in pairs), key=lambda x: x[0], reverse=True)
    top_sim, top = scored[0]
    margin = top_sim - (scored[1][0] if len(scored) > 1 else 0.0)
    return {"ranked": [{"catalog_id": c["id"], "number": c.get("localId"), "sim": round(s, 4)} for s, c in scored[:6]],
            "top": top["id"], "top_sim": round(top_sim, 4), "margin": round(margin, 4), "n": len(pairs)}


# ---------------------------------------------------------------- whole-catalog index (built by app.index_build)

_index: tuple | None = None  # (matrix float32 [N, D], meta list, name-key array, mtime)


def _load_index():
    global _index
    from .. import index_build

    d = index_build.index_dir()
    vf, mf = d / "vectors.npy", d / "meta.json"
    if not (vf.exists() and mf.exists()):
        return None
    mtime = vf.stat().st_mtime
    if _index is None or _index[3] != mtime:
        import numpy as np

        meta = json.loads(mf.read_text())
        mat = np.load(vf).astype("float32")
        n = min(len(meta), mat.shape[0])
        _index = (mat[:n], meta[:n], [_norm(m["name"]) for m in meta[:n]], mtime)
    return _index


def index_size() -> int:
    idx = _load_index()
    return len(idx[1]) if idx else 0


async def search_index(card_jpeg: bytes, name: str | None) -> dict | None:
    """Match the photo against every indexed card. Returns global and same-name rankings."""
    idx = _load_index()
    if not idx:
        return None
    import numpy as np

    mat, meta, names, _ = idx
    q = np.asarray((await _embed([card_jpeg]))[0], dtype="float32")
    sims = mat @ q
    top = np.argsort(-sims)[:10]
    glob = [{"catalog_id": meta[i]["id"], "name": meta[i]["name"], "number": meta[i]["number"], "sim": round(float(sims[i]), 4)}
            for i in top]
    same: list[dict] = []
    key = _norm(name)
    if key:
        ids = [i for i, nm in enumerate(names) if nm == key]
        if not ids:  # "Alakazam E4 LV.X" read as "Alakazam Lv.X": fall back to names containing the read name
            ids = [i for i, nm in enumerate(names) if key in nm or (len(nm) > 3 and nm in key)]
        ids = sorted(ids, key=lambda i: -sims[i])[:40]
        same = [{"catalog_id": meta[i]["id"], "name": meta[i]["name"], "number": meta[i]["number"], "sim": round(float(sims[i]), 4)}
                for i in ids]
    # the whole family (Pikachu, Pikachu V, Pikachu VMAX, ...), for the attack/HP check when no exact-name printing fits
    family: list[dict] = []
    bkey = base_name(name)
    if bkey:
        fids = sorted((i for i, m in enumerate(meta) if base_name(m["name"]) == bkey), key=lambda i: -sims[i])[:60]
        family = [{"catalog_id": meta[i]["id"], "name": meta[i]["name"], "number": meta[i]["number"], "sim": round(float(sims[i]), 4)}
                  for i in fids]
    # "same_name": the closest 6 printings; "same_name_all": up to 40, for the attack/HP check (Pikachu has 100+)
    return {"global": glob, "same_name": same[:6], "same_name_all": same, "family_all": family, "n": len(meta)}


# ---------------------------------------------------------------- fast detection + geometric re-ranking (embed service)

async def detect(photo: bytes) -> bytes | None:
    """Find and straighten the card with OpenCV (milliseconds). Returns a 500x698 JPEG or None."""
    if not get_settings().embed_url:
        return None
    try:
        r = await http.client().post(get_settings().embed_url + "/detect",
                                     json={"image": base64.b64encode(photo).decode()}, timeout=10)
        r.raise_for_status()
        d = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    return base64.b64decode(d["warped"]) if d.get("found") else None


async def cutout(photo: bytes) -> bytes | None:
    """The item on pure white, squared (BiRefNet on the Spark's GPU, ~0.3 s). None when the mask isn't clean enough to
    sell with: then the listing simply uses the original photo."""
    if not get_settings().embed_url:
        return None
    try:
        r = await http.client().post(get_settings().embed_url + "/cutout", json={"image": base64.b64encode(photo).decode()},
                                     timeout=60)
        r.raise_for_status()
        d = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not d.get("ok") or d.get("confidence", 0) < 0.9 or not 0.04 <= d.get("coverage", 0) <= 0.97:
        return None
    return base64.b64decode(d["image"])


async def _card_image(catalog_id: str, image_base: str) -> bytes | None:
    f = Path(get_settings().data_dir) / "cardimg" / f"{catalog_id}.jpg"
    if f.is_file():
        return f.read_bytes()
    try:
        r = await http.client().get(image_base + "/high.webp", timeout=15)
        r.raise_for_status()
        buf = io.BytesIO()
        Image.open(io.BytesIO(r.content)).convert("RGB").save(buf, "JPEG", quality=90)
    except (httpx.HTTPError, OSError):
        return None
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(buf.getvalue())
    return buf.getvalue()


async def rerank(card_jpeg: bytes, candidate_ids: list[str]) -> dict[str, int]:
    """RANSAC-verified ORB matches between the photo and each candidate's official image (higher = same card)."""
    idx = _load_index()
    if not idx:
        return {}
    images = {m["id"]: m["image"] for m in idx[1]}
    ids = [c for c in dict.fromkeys(candidate_ids) if c in images][:10]
    imgs = await asyncio.gather(*(_card_image(c, images[c]) for c in ids))
    cands = [{"id": c, "image": base64.b64encode(b).decode()} for c, b in zip(ids, imgs) if b]
    if not cands:
        return {}
    try:
        r = await http.client().post(get_settings().embed_url + "/rerank",
                                     json={"query": base64.b64encode(card_jpeg).decode(), "candidates": cands}, timeout=30)
        r.raise_for_status()
        return {x["id"]: x["inliers"] for x in r.json()["results"]}
    except (httpx.HTTPError, ValueError):
        return {}


async def detect_all(photo: bytes) -> list[dict]:
    """Every card-shaped quad in the frame, straightened. [{"quad": [[x,y]*4], "jpeg": bytes}]"""
    if not get_settings().embed_url:
        return []
    try:
        r = await http.client().post(get_settings().embed_url + "/detect_all",
                                     json={"image": base64.b64encode(photo).decode()}, timeout=20)
        r.raise_for_status()
        return [{"quad": c["quad"], "jpeg": base64.b64decode(c["warped"])} for c in r.json()["cards"]]
    except (httpx.HTTPError, ValueError):
        return []


async def search_many(jpegs: list[bytes], k: int = 8) -> list[list[dict]]:
    """Whole-catalog top-k for each image (one batched embedding call)."""
    idx = _load_index()
    if not idx or not jpegs:
        return [[] for _ in jpegs]
    import numpy as np

    mat, meta, _, _ = idx
    out = []
    for i in range(0, len(jpegs), 32):
        q = np.asarray(await _embed(jpegs[i:i + 32]), dtype="float32")
        sims = q @ mat.T
        for row in sims:
            top = np.argsort(-row)[:k]
            out.append([{"catalog_id": meta[j]["id"], "name": meta[j]["name"], "number": meta[j]["number"],
                         "sim": round(float(row[j]), 4)} for j in top])
    return out


async def refine_boxes(photo: bytes, boxes: list[list[float]]) -> list[dict]:
    try:
        r = await http.client().post(get_settings().embed_url + "/refine",
                                     json={"image": base64.b64encode(photo).decode(), "boxes": boxes}, timeout=20)
        r.raise_for_status()
        return [{"quad": c["quad"], "jpeg": base64.b64decode(c["warped"]), "via": f"model {c['how']}"} for c in r.json()["cards"]]
    except (httpx.HTTPError, ValueError):
        return []
