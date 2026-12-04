#!/usr/bin/env python3
"""Multi-card scenes: synthetic binder pages and card-show tables built from official TCGdex scans (TEST DATA).
  python3 scripts/multi_eval.py build
  python3 scripts/multi_eval.py detect [--embed http://127.0.0.1:30030]
  python3 scripts/multi_eval.py run --token <device token> [--base http://127.0.0.1:8088]"""

import argparse, base64, io, json, math, random, sys, time, urllib.request
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
OUT = EVAL / "multi"


def card_pool():
    pool = {}
    for f in (EVAL / "images").glob("*_clean.png"):
        pool[f.name.replace("_clean.png", "")] = f
    for f in (EVAL / "cand_high").glob("*.webp"):
        pool.setdefault(f.stem, f)
    return pool


def persp(img, rnd, k):
    w, h = img.size
    import numpy as np
    src = [(0, 0), (w, 0), (w, h), (0, h)]
    d = [(rnd.uniform(0, k * w), rnd.uniform(0, k * h)), (w - rnd.uniform(0, k * w), rnd.uniform(0, k * h)),
         (w - rnd.uniform(0, k * w), h - rnd.uniform(0, k * h)), (rnd.uniform(0, k * w), h - rnd.uniform(0, k * h))]
    A, B = [], []
    for (x, y), (u, v) in zip(d, src):
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); B.append(u)
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y]); B.append(v)
    c = list(np.linalg.solve(np.array(A, float), np.array(B, float)))
    return img.transform((w, h), Image.PERSPECTIVE, c, Image.BICUBIC)


def finish(img, rnd, size):
    img = img.resize(size, Image.LANCZOS)
    glare = Image.new("L", size, 0)
    gd = ImageDraw.Draw(glare)
    for _ in range(2):
        x, y = rnd.randint(0, size[0]), rnd.randint(0, size[1])
        gd.ellipse([x - 160, y - 70, x + 160, y + 70], fill=rnd.randint(50, 110))
    img = Image.composite(Image.new("RGB", size, (255, 255, 255)), img, glare.filter(ImageFilter.GaussianBlur(45)))
    img = img.filter(ImageFilter.GaussianBlur(rnd.uniform(0.5, 1.0)))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=78); return buf.getvalue()


def binder(ids, pool, rnd, size):
    W, H = 1500, 2000
    page = Image.new("RGB", (W, H), (25, 25, 30))
    cw, ch, gx, gy = 420, 586, 60, 60
    x0, y0 = (W - 3 * cw - 2 * gx) // 2, (H - 3 * ch - 2 * gy) // 2
    for i, cid in enumerate(ids):
        r, c = divmod(i, 3)
        x, y = x0 + c * (cw + gx), y0 + r * (ch + gy)
        pocket = Image.new("RGB", (cw + 24, ch + 24), (200, 205, 215))
        page.paste(pocket, (x - 12, y - 12))
        page.paste(Image.open(pool[cid]).convert("RGB").resize((cw, ch)), (x, y))
    page = persp(page.rotate(rnd.uniform(-4, 4), expand=False, fillcolor=(40, 40, 40)), rnd, 0.05)
    return finish(page, rnd, size)


def table(ids, pool, rnd, size):
    W, H = 2400, 3200
    bg = Image.new("RGB", (W, H), (30, 60, 40))
    d = ImageDraw.Draw(bg)
    for _ in range(400):
        x, y = rnd.randint(0, W), rnd.randint(0, H)
        d.point((x, y), fill=(rnd.randint(20, 60), rnd.randint(50, 90), rnd.randint(30, 60)))
    cols = 3
    for i, cid in enumerate(ids):
        r, c = divmod(i, cols)
        card = Image.open(pool[cid]).convert("RGBA").resize((560, 782))
        card = card.rotate(rnd.uniform(-18, 18), expand=True, resample=Image.BICUBIC)
        x = 120 + c * 760 + rnd.randint(-60, 60)
        y = 100 + r * 820 + rnd.randint(-50, 50)
        bg.paste(card, (x, y), card)
    return finish(persp(bg, rnd, 0.04), rnd, size)


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    pool = card_pool()
    truth_ids = [t["id"] for t in json.loads((EVAL / "truth.json").read_text())]
    rnd = random.Random(7)
    scenes = []
    for n in range(3):
        ids = rnd.sample(truth_ids, 9)
        for res, size in (("glasses", (720, 960)), ("phone", (1536, 2048))):
            name = f"binder{n}_{res}.jpg"
            (OUT / name).write_bytes(binder(ids, pool, random.Random(n), size))
            scenes.append({"file": name, "kind": "binder", "res": res, "ids": ids})
        ids = rnd.sample(truth_ids, 8 + n % 2)
        for res, size in (("glasses", (720, 960)), ("phone", (1536, 2048))):
            name = f"table{n}_{res}.jpg"
            (OUT / name).write_bytes(table(ids, pool, random.Random(100 + n), size))
            scenes.append({"file": name, "kind": "table", "res": res, "ids": ids})
    (OUT / "truth.json").write_text(json.dumps(scenes, indent=1))
    (OUT / "README.md").write_text("TEST DATA: synthetic binder pages and tables composed from official TCGdex scans.\n")
    print(f"{len(scenes)} scenes")


def post(url, body, headers=None, timeout=300):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if not isinstance(body, bytes) else body,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def detect(embed):
    for s in json.loads((OUT / "truth.json").read_text()):
        b = (OUT / s["file"]).read_bytes()
        t0 = time.time()
        r = post(embed + "/detect_all", {"image": base64.b64encode(b).decode()})
        print(f"{s['file']:24} found {len(r['cards']):2} of {len(s['ids'])}  {1000 * (time.time() - t0):.0f} ms")


def run(base, token):
    import uuid
    rows = []
    for s in json.loads((OUT / "truth.json").read_text()):
        b = (OUT / s["file"]).read_bytes()
        bd = uuid.uuid4().hex
        # ebay=false: this benchmark scores identification, so it spends no eBay Browse quota on live asks
        body = (f"--{bd}\r\nContent-Disposition: form-data; name=\"ebay\"\r\n\r\nfalse\r\n"
                f"--{bd}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"x.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n").encode() + b + f"\r\n--{bd}--\r\n".encode()
        t0 = time.time()
        req = urllib.request.Request(base + "/api/v1/scans/multi", data=body, headers={"Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={bd}"})
        r = json.loads(urllib.request.urlopen(req, timeout=600).read())
        dt = time.time() - t0
        got = [c["card"]["catalog_id"] for c in r["cards"] if c.get("card")]
        conf_got = [c["card"]["catalog_id"] for c in r["cards"] if c.get("card") and c["confidence"] >= 0.8]
        right = len(set(got) & set(s["ids"]))
        wrong_conf = [g for g in conf_got if g not in s["ids"]]
        rows.append({"file": s["file"], "n": len(s["ids"]), "found": len(r["cards"]), "right": right, "wrong_confident": wrong_conf, "secs": round(dt, 1)})
        print(f"{s['file']:24} cards {len(s['ids'])} detected {len(r['cards']):2} identified-right {right:2} wrong-but-confident {wrong_conf}  {dt:.1f}s")
    (EVAL / "results" / "multi.json").write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "detect", "run"])
    ap.add_argument("--embed", default="http://127.0.0.1:30030")
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    ap.add_argument("--token", default="")
    a = ap.parse_args()
    build() if a.cmd == "build" else detect(a.embed) if a.cmd == "detect" else run(a.base, a.token)
