#!/usr/bin/env python3
"""A hard, glasses-like test set: what a real Meta Ray-Ban Display still of a held card or a thrift find looks like.

Why: the gate's card set composites the catalog's own scan into a frame, so the image match is near-perfect (0.93),
while real glasses photos score 0.6-0.8 and the first real scans failed. Here:
  cards - the card from a DIFFERENT scan (images.pokemontcg.io, not the TCGdex images the index is built from), held
          small in a 4032x3024 room shot (300-600 px wide, tilted), sometimes in a toploader with glare, then motion
          blur, dimming, sensor noise and JPEG, like a HIGH-quality glasses still in ordinary indoor light
  items - the eval/items product photos shrunk into a cluttered room shot with the same degradations (MEDIUM quality)
Real glasses photos with known answers live in eval/glasses_real (added by hand).

  python3 scripts/glasses_sim.py build          # -> eval/glasses_sim/{cards,items}/*.jpg + truth.json (seeded)
  then run scripts/glasses_sim_run.py inside the api container (no Claude, no eBay for cards)
"""
import json
import random
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval/glasses_sim"
W, H = 4032, 3024


def ptcg_url(cid: str) -> str:
    """TCGdex id -> images.pokemontcg.io (a different scan of the same card)."""
    set_id, num = cid.rsplit("-", 1)
    set_id = {"swsh11": "swsh11tg" if num.startswith("TG") else "swsh11"}.get(set_id, set_id)
    if set_id.startswith("sv0") or set_id.startswith("sv1"):
        set_id = "sv" + set_id[2:].lstrip("0").replace(".5", "pt5")
    if num.isdigit():
        num = str(int(num))
    return f"https://images.pokemontcg.io/{set_id}/{num}_hires.png"


def backgrounds() -> list[Image.Image]:
    """Clutter without cards: the item eval photos, blown up and defocused (rooms, tables, shelves)."""
    out = []
    for f in sorted((ROOT / "eval/items").glob("item*.jpg")):
        im = Image.open(f).convert("RGB").resize((W, H)).filter(ImageFilter.GaussianBlur(14))
        out.append(ImageEnhance.Brightness(im).enhance(0.8))
    return out


def motion_blur(im: Image.Image, rnd: random.Random, length: int) -> Image.Image:
    if length <= 1:
        return im
    dx, dy = rnd.uniform(-1, 1), rnd.uniform(-1, 1)
    acc = im
    for i in range(1, length):
        shifted = ImageChops.offset(im, int(round(dx * i)), int(round(dy * i)))
        acc = Image.blend(acc, shifted, 1.0 / (i + 1))
    return acc


def noise(im: Image.Image, rnd: random.Random, sigma: float) -> Image.Image:
    n = Image.effect_noise(im.size, sigma).convert("RGB")
    return ImageChops.add(ImageChops.subtract(im, Image.new("RGB", im.size, (int(sigma),) * 3)), n, scale=1.0, offset=-128 + int(sigma))


def degrade(im: Image.Image, rnd: random.Random, quality: int) -> bytes:
    im = motion_blur(im, rnd, rnd.randint(2, 10))
    im = im.filter(ImageFilter.GaussianBlur(rnd.uniform(0.8, 2.2)))  # fixed-focus softness
    im = ImageEnhance.Brightness(im).enhance(rnd.uniform(0.5, 0.95))
    im = ImageEnhance.Contrast(im).enhance(rnd.uniform(0.75, 1.0))
    try:
        im = Image.blend(im, Image.effect_noise(im.size, rnd.uniform(18, 40)).convert("RGB"), rnd.uniform(0.04, 0.1))
    except Exception:
        pass
    import io
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def place(bg: Image.Image, obj: Image.Image, width: int, rnd: random.Random, center=None) -> Image.Image:
    obj = obj.convert("RGBA")
    h = int(obj.height * width / obj.width)
    obj = obj.resize((width, h), Image.LANCZOS).rotate(rnd.uniform(-12, 12), expand=True, resample=Image.BICUBIC)
    cx, cy = center or (rnd.randint(int(W * 0.3), int(W * 0.7)), rnd.randint(int(H * 0.3), int(H * 0.7)))
    out = bg.copy()
    out.paste(obj, (cx - obj.width // 2, cy - obj.height // 2), obj)
    return out


def toploader(card: Image.Image, rnd: random.Random) -> Image.Image:
    """A clear plastic sleeve: a pale border around the card and a diagonal glare streak across it."""
    pad = int(card.width * 0.06)
    tl = Image.new("RGBA", (card.width + 2 * pad, card.height + 2 * pad), (225, 228, 232, 150))
    tl.paste(card.convert("RGBA"), (pad, pad))
    glare = Image.new("L", tl.size, 0)
    d = ImageDraw.Draw(glare)
    x = rnd.randint(0, tl.width)
    d.polygon([(x, 0), (x + tl.width // 5, 0), (x - tl.width // 3, tl.height), (x - tl.width // 2, tl.height)], fill=rnd.randint(60, 130))
    white = Image.new("RGBA", tl.size, (255, 255, 255, 255))
    return Image.composite(white, tl, glare.filter(ImageFilter.GaussianBlur(25)))


def build() -> None:
    rnd = random.Random(20261203)
    bgs = backgrounds()
    (OUT / "cards").mkdir(parents=True, exist_ok=True)
    (OUT / "items").mkdir(parents=True, exist_ok=True)
    truth = {"cards": [], "items": []}
    cards = [c["id"] for c in json.loads((ROOT / "eval/truth.json").read_text())]
    # reprint-heavy and same-art extras: where the real glasses scans failed (Dec 2)
    cards += ["ecard1-62", "base2-58", "base4-87", "pl2-112"]
    for cid in cards:
        f = OUT / "cards" / f"{cid}.jpg"
        src = OUT / "src" / f"{cid}.png"
        src.parent.mkdir(exist_ok=True)
        if not src.exists():
            try:
                src.write_bytes(urllib.request.urlopen(urllib.request.Request(ptcg_url(cid), headers={"User-Agent": "cardscout-eval"}), timeout=30).read())
            except Exception as e:
                print("skip", cid, e)
                continue
        card = Image.open(src).convert("RGB")
        if rnd.random() < 0.5:
            card = toploader(card, rnd)
        scene = place(rnd.choice(bgs), card, rnd.randint(300, 600), rnd)
        f.write_bytes(degrade(scene, rnd, quality=rnd.randint(78, 90)))
        truth["cards"].append({"file": f"cards/{cid}.jpg", "id": cid})
        print("card", cid)
    for t in json.loads((ROOT / "eval/items/truth.json").read_text()):
        item = Image.open(ROOT / "eval/items" / t["file"]).convert("RGB")
        scene = place(rnd.choice(bgs), item, rnd.randint(1300, 2000), rnd)
        f = OUT / "items" / t["file"]
        f.write_bytes(degrade(scene, rnd, quality=rnd.randint(60, 75)))
        truth["items"].append({**t, "file": f"items/{t['file']}"})
        print("item", t["file"])
    # hard items: small in a cluttered, dim frame like a real glasses look at a thrift shelf (the item ~20-28% wide)
    # backgrounds: real glasses room photos (eval/glasses_real), not other product shots
    rooms = [Image.open(f).convert("RGB").resize((W, H)) for f in sorted((ROOT / "eval/glasses_real").glob("*.jpg"))] or bgs
    (OUT / "items_hard").mkdir(parents=True, exist_ok=True)
    truth["items_hard"] = []
    for t in json.loads((ROOT / "eval/items/truth.json").read_text()):
        item = Image.open(ROOT / "eval/items" / t["file"]).convert("RGB")
        scene = place(rnd.choice(rooms), item, rnd.randint(800, 1150), rnd)
        scene = ImageEnhance.Brightness(scene).enhance(rnd.uniform(0.55, 0.75))
        f = OUT / "items_hard" / t["file"]
        f.write_bytes(degrade(scene, rnd, quality=rnd.randint(60, 72)))
        truth["items_hard"].append({**t, "file": f"items_hard/{t['file']}"})
    (OUT / "truth.json").write_text(json.dumps(truth, indent=1))
    print(len(truth["cards"]), "cards,", len(truth["items"]), "items")


if __name__ == "__main__":
    {"build": build}[sys.argv[1] if len(sys.argv) > 1 else "build"]()
