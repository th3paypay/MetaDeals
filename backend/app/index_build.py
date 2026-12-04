"""Build the whole-catalog visual index: DINOv3 embeddings of every physical English card image on TCGdex.

  python -m app.index_build            # incremental: only embeds cards not indexed yet
Writes <DATA_DIR>/index/{vectors.npy (float16, L2-normalised), meta.json}. Polite to TCGdex: 8 parallel downloads.
"""

import asyncio
import base64
import io
import json
import time
from pathlib import Path

import httpx
import numpy as np
from PIL import Image

from .config import get_settings

DIGITAL_SERIES = {"tcgp"}  # TCG Pocket is a phone game, not physical cards


def index_dir() -> Path:
    p = Path(get_settings().data_dir) / "index"
    p.mkdir(parents=True, exist_ok=True)
    return p


async def main() -> None:
    s = get_settings()
    base = s.tcgdex_base
    out = index_dir()
    meta_f, vec_f = out / "meta.json", out / "vectors.npy"
    meta = json.loads(meta_f.read_text()) if meta_f.exists() else []
    vecs = np.load(vec_f) if vec_f.exists() else np.zeros((0, 1024), np.float16)
    have = {m["id"] for m in meta}
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "CardScout/1.0 (personal)"}) as c:
        digital = set()
        for sid in DIGITAL_SERIES:
            digital |= {x["id"] for x in (await c.get(f"{base}/series/{sid}")).json().get("sets", [])}
        cards = [x for x in (await c.get(f"{base}/cards")).json()
                 if x.get("image") and x["id"].rsplit("-", 1)[0] not in digital and x["id"] not in have]
        print(f"{len(have)} indexed, {len(cards)} to add", flush=True)
        sem = asyncio.Semaphore(8)

        async def fetch(card):
            async with sem:
                for attempt in range(3):
                    try:
                        r = await c.get(card["image"] + "/low.webp")
                        if r.status_code == 200:
                            buf = io.BytesIO()
                            Image.open(io.BytesIO(r.content)).convert("RGB").save(buf, "JPEG", quality=90)
                            return card, buf.getvalue()
                        if r.status_code == 404:
                            return card, None
                    except (httpx.HTTPError, OSError):
                        pass
                    await asyncio.sleep(1 + attempt)
                return card, None

        t0, done = time.time(), 0
        for i in range(0, len(cards), 256):
            batch = [x for x in await asyncio.gather(*(fetch(cd) for cd in cards[i:i + 256])) if x[1]]
            for j in range(0, len(batch), 64):
                chunk = batch[j:j + 64]
                r = await c.post(s.embed_url + "/embed", json={"images": [base64.b64encode(b).decode() for _, b in chunk]}, timeout=120)
                r.raise_for_status()
                v = np.asarray(r.json()["vectors"], np.float16)
                vecs = np.concatenate([vecs, v])
                meta += [{"id": cd["id"], "name": cd["name"], "number": cd.get("localId"), "image": cd["image"]} for cd, _ in chunk]
            done += len(batch)
            np.save(vec_f, vecs)
            meta_f.write_text(json.dumps(meta))
            print(f"{len(meta)} indexed ({done} new, {time.time() - t0:.0f}s)", flush=True)
    print("done", len(meta), vecs.shape, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
