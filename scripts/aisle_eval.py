#!/usr/bin/env python3
"""Synthetic thrift-store shelves built from eval/items product photos (TEST DATA), scored through /api/v1/items/aisle.
  python3 scripts/aisle_eval.py build
  python3 scripts/aisle_eval.py run --token T [--base URL]
Scores: brands found per scene, and price tags read correctly."""

import argparse, io, json, random, subprocess, time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ITEMS = ROOT / "eval" / "items"
OUT = ROOT / "eval" / "aisle"


def norm(b):
    return (b or "").lower().replace("'", "").replace(" ", "")[:4]


def shelf_scene(entries, rnd, size):
    W, H = 2000, 1600
    bg = Image.new("RGB", (W, H), (150, 110, 70))
    d = ImageDraw.Draw(bg)
    for y in (760, 1540):  # shelf boards
        d.rectangle([0, y, W, y + 50], fill=(110, 75, 45))
    for x in range(0, W, 7):  # wood grain
        d.line([(x, 0), (x + rnd.randint(-20, 20), H)], fill=(140 + rnd.randint(-10, 10), 100, 62), width=1)
    try:
        font = ImageFont.load_default(size=46)
    except TypeError:
        font = ImageFont.load_default()
    for i, e in enumerate(entries):
        r, c = divmod(i, 2)
        im = Image.open(ITEMS / e["file"]).convert("RGB")
        im.thumbnail((820, 640))
        x = 90 + c * 980 + rnd.randint(-30, 30)
        y = 740 + r * 780 - im.size[1]
        bg.paste(im, (x, y))
        if e.get("tag") is not None:  # price sticker next to the item
            tx, ty = x + im.size[0] - 150, y + im.size[1] - 120
            d.rectangle([tx, ty, tx + 170, ty + 80], fill=(250, 240, 120), outline=(60, 60, 60), width=3)
            d.text((tx + 20, ty + 14), f"${e['tag']:g}", fill=(20, 20, 20), font=font)
    bg = bg.resize(size, Image.LANCZOS).filter(ImageFilter.GaussianBlur(0.6))
    buf = io.BytesIO()
    bg.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    truth = json.loads((ITEMS / "truth.json").read_text())
    rnd = random.Random(11)
    order = truth[:]
    rnd.shuffle(order)
    tags = [4, 7, None, 12, 3, None, 6, 15, 5, None, 9, 8]
    scenes = []
    for n in range(3):
        entries = [{"file": t["file"], "brand": t["brand"], "tag": tags[n * 4 + k]} for k, t in enumerate(order[n * 4:(n + 1) * 4])]
        for res, size in (("phone", (2000, 1600)), ("glasses", (1280, 1024))):
            name = f"shelf{n}_{res}.jpg"
            (OUT / name).write_bytes(shelf_scene(entries, random.Random(n), size))
            scenes.append({"file": name, "res": res, "items": entries})
    (OUT / "truth.json").write_text(json.dumps(scenes, indent=1))
    (OUT / "README.md").write_text("TEST DATA: synthetic shelves composed from eval/items product photos with fake price stickers.\n")
    print(len(scenes), "scenes")


def run(base, token):
    scenes = json.loads((OUT / "truth.json").read_text())
    rows = []
    for s in scenes:
        t0 = time.time()
        out = subprocess.run(["curl", "-s", "-H", f"Authorization: Bearer {token}", "-F", f"image=@{OUT / s['file']}",
                              base + "/api/v1/items/aisle"], capture_output=True, text=True).stdout
        dt = time.time() - t0
        try:
            r = json.loads(out)
        except Exception:
            rows.append({"file": s["file"], "found": 0, "n": len(s["items"]), "tags_ok": 0, "error": out[:200]}); continue
        got = [(norm(f["item"].get("brand")), f["item"].get("price_tag_usd")) for f in r["items"]]
        brands = {g[0] for g in got}
        found = sum(1 for e in s["items"] if norm(e["brand"]) in brands)
        tags_ok = sum(1 for e in s["items"] if e["tag"] is not None and any(g[0] == norm(e["brand"]) and g[1] is not None
                                                                         and abs(g[1] - e["tag"]) < 0.01 for g in got))
        n_tags = sum(1 for e in s["items"] if e["tag"] is not None)
        # a price reported for an item that has no sticker in the scene is invented
        invented = sum(1 for e in s["items"] if e["tag"] is None and any(g[0] == norm(e["brand"]) and g[1] is not None for g in got))
        rows.append({"file": s["file"], "res": s["res"], "found": found, "n": len(s["items"]), "tags_ok": tags_ok, "n_tags": n_tags,
                     "invented": invented,
                     "detected": len(r["items"]), "secs": round(dt, 1)})
        print(f"{s['file']:22} brands {found}/{len(s['items'])}  tags {tags_ok}/{n_tags}  invented {invented}  detected {len(r['items'])}  {dt:.1f}s")
    summary = {"found": sum(r["found"] for r in rows), "n": sum(r["n"] for r in rows),
               "tags_ok": sum(r.get("tags_ok", 0) for r in rows), "n_tags": sum(r.get("n_tags", 0) for r in rows),
               "invented": sum(r.get("invented", 0) for r in rows),
               "p50_s": sorted(r.get("secs", 99) for r in rows)[len(rows) // 2]}
    (ROOT / "eval" / "results" / "aisle.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    print(summary)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "run"])
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    ap.add_argument("--token", default="")
    a = ap.parse_args()
    build() if a.cmd == "build" else run(a.base, a.token)
