#!/usr/bin/env python3
"""Benchmark card-reading models on real card images (TCGdex scans) in two conditions:
  clean   - the official scan
  glasses - the scan composited into a 720x1280 frame (the Meta DAT camera stream max) with angle, glare, blur and JPEG

Ground truth (name, collector number, printed set total) comes from TCGdex.
Usage:
  python3 scripts/vlm_eval.py build                               # download + render the dataset into eval/
  python3 scripts/vlm_eval.py run --endpoint http://127.0.0.1:30020/v1 --model card-vlm --label qwen3vl-30b-a3b
  python3 scripts/vlm_eval.py report
"""

import argparse
import base64
import io
import json
import math
import random
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
TCGDEX = "https://api.tcgdex.net/v2/en"

# Spread across eras, rarities and number formats (secret rares, gallery, promos, 1st-gen holo).
CARDS = [
    "base1-4", "base1-58", "base1-2", "base2-7", "base3-4", "neo1-9", "gym2-2", "ecard1-6",
    "ex12-104", "dp3-3", "pl2-103", "hgss1-1", "bw1-114", "xy1-5", "xy12-11", "sm1-138",
    "sm12-194", "swsh1-1", "swsh4-44", "swsh7-215", "swsh9-154", "swsh11-TG05", "swshp-SWSH050",
    "sv01-1", "sv02-254", "sv03.5-199", "sv03.5-25", "sv04.5-234", "sv06-130", "sv08-238",
    # spares used when an id above is missing from TCGdex or has no image
    "ex3-100", "ex8-105", "dp1-130", "bw5-101", "xy7-98", "sm3-150", "swsh3-20", "sv05-162",
]
TARGET = 30

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": ["string", "null"]},
        "number": {"type": ["string", "null"]},
        "set_total": {"type": ["string", "null"]},
        "set_name_guess": {"type": ["string", "null"]},
        "holo_pattern": {"type": "string", "enum": ["none", "holo", "reverse_holo", "full_art", "unknown"]},
        "first_edition_stamp": {"type": "boolean"},
        "language": {"type": "string"},
        "condition": {"type": "string", "enum": ["NM", "LP", "MP", "HP", "DMG", "unknown"]},
        "condition_confidence": {"type": "number"},
        "read_confidence": {"type": "number"},
    },
    "required": ["name", "number", "set_total", "set_name_guess", "holo_pattern", "first_edition_stamp", "language",
                 "condition", "condition_confidence", "read_confidence"],
    "additionalProperties": False,
}

PROMPT = """Read this Pokémon trading card photo. Return JSON only.
name: card name exactly as printed (e.g. "Charizard ex", "Pikachu V").
number: collector number BEFORE the slash at the bottom (e.g. "4", "025", "TG05", "SWSH050"); null if unreadable - do not guess.
set_total: number AFTER the slash (e.g. "102", "TG30"); null for promos without one or if unreadable.
set_name_guess: expansion name from set symbol/code/layout. holo_pattern, first_edition_stamp, language.
condition: NM/LP/MP/HP/DMG from visible wear only (unknown if the photo can't show it), with condition_confidence 0-1.
read_confidence: 0-1 that name+number+set_total are read correctly."""


def get(url: str, raw: bool = False):
    req = urllib.request.Request(url, headers={"User-Agent": "CardScout-eval/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if raw else json.loads(data)


def norm_num(s) -> str:
    s = (str(s) if s is not None else "").strip().lower()
    m = re.match(r"^([a-z]*)0*(\d+)([a-z]*)$", s)
    return f"{m.group(1)}{m.group(2)}{m.group(3)}" if m else s


def norm_name(s) -> str:
    s = (s or "").lower().replace("é", "e").replace("’", "'")
    return re.sub(r"[^a-z0-9]+", "", s)


def glasses_shot(card_png: bytes, seed: int) -> bytes:
    from PIL import Image, ImageDraw, ImageFilter

    rnd = random.Random(seed)
    card = Image.open(io.BytesIO(card_png)).convert("RGBA")
    W, H = 720, 1280
    # background: a table-ish texture with clutter
    bg = Image.new("RGB", (W, H), tuple(rnd.randint(40, 120) for _ in range(3)))
    d = ImageDraw.Draw(bg)
    for _ in range(40):
        x, y = rnd.randint(0, W), rnd.randint(0, H)
        d.rectangle([x, y, x + rnd.randint(20, 200), y + rnd.randint(10, 120)], fill=tuple(rnd.randint(30, 200) for _ in range(3)))
    bg = bg.filter(ImageFilter.GaussianBlur(6))
    # card occupies ~55-75% of frame width, slight perspective + rotation
    target_w = int(W * rnd.uniform(0.55, 0.75))
    card = card.resize((target_w, int(card.height * target_w / card.width)), Image.LANCZOS)
    w, h = card.size
    k = rnd.uniform(0.02, 0.07) * w
    coeffs = _persp([(0, 0), (w, 0), (w, h), (0, h)], [(k, 0), (w - k * 0.3, k * 0.5), (w, h), (0, h - k * 0.4)])
    card = card.transform((w, h), Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    card = card.rotate(rnd.uniform(-8, 8), expand=True, resample=Image.BICUBIC)
    ox, oy = (W - card.width) // 2 + rnd.randint(-30, 30), (H - card.height) // 2 + rnd.randint(-60, 60)
    bg.paste(card, (ox, oy), card)
    # glare: soft white ellipse
    glare = Image.new("L", (W, H), 0)
    gd = ImageDraw.Draw(glare)
    gx, gy = ox + rnd.randint(0, card.width), oy + rnd.randint(0, card.height // 2)
    gd.ellipse([gx - 120, gy - 60, gx + 120, gy + 60], fill=rnd.randint(70, 130))
    glare = glare.filter(ImageFilter.GaussianBlur(40))
    bg = Image.composite(Image.new("RGB", (W, H), (255, 255, 255)), bg, glare)
    bg = bg.filter(ImageFilter.GaussianBlur(rnd.uniform(0.6, 1.2)))
    out = io.BytesIO()
    bg.save(out, "JPEG", quality=72)
    return out.getvalue()


def _persp(src, dst):
    import numpy as np  # noqa: F401  (Pillow needs coefficients; solve 8x8 system)

    A, B = [], []
    for (x, y), (u, v) in zip(dst, src):
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); B.append(u)
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y]); B.append(v)
    import numpy as np
    return list(np.linalg.solve(np.array(A, float), np.array(B, float)))


def build() -> None:
    (EVAL / "images").mkdir(parents=True, exist_ok=True)
    truth = []
    for i, cid in enumerate(CARDS):
        if len(truth) >= TARGET:
            break
        try:
            c = get(f"{TCGDEX}/cards/{cid}")
            png = get(c["image"] + "/high.png", raw=True)
        except Exception as e:
            print(f"skip {cid}: {e}")
            continue
        s = c.get("set") or {}
        total = (s.get("cardCount") or {}).get("official")
        (EVAL / "images" / f"{cid}_clean.png").write_bytes(png)
        (EVAL / "images" / f"{cid}_glasses.jpg").write_bytes(glasses_shot(png, seed=i))
        truth.append({"id": cid, "name": c["name"], "number": c["localId"], "set_total": str(total) if total else None,
                      "set": s.get("name")})
        print(f"{cid:16} {c['name']:28} {c['localId']}/{total}  {s.get('name')}")
    (EVAL / "truth.json").write_text(json.dumps(truth, indent=1))
    (EVAL / "README.md").write_text("# Card-reading benchmark\n\nTEST DATA: official TCGdex scans (clean) and synthetic "
                                    "'glasses' degradations of them. Not real phone photos.\n")


API_KEY = ""
EXTRA: dict = {}


def call_openai(endpoint: str, model: str, img: bytes, mime: str) -> tuple[dict, float]:
    body = {
        "model": model, "temperature": 0, "max_tokens": 600,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(img).decode()}"}},
            {"type": "text", "text": PROMPT}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "card", "schema": SCHEMA, "strict": True}},
        **EXTRA,
    }
    t0 = time.time()
    req = urllib.request.Request(endpoint.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {API_KEY}"} if API_KEY else {})})
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.loads(r.read())
    dt = time.time() - t0
    text = out["choices"][0]["message"]["content"]
    text = re.sub(r"^.*?</think>", "", text, flags=re.S).strip()
    return json.loads(text[text.find("{"): text.rfind("}") + 1]), dt


def run(endpoint: str, model: str, label: str, only: str | None) -> None:
    truth = json.loads((EVAL / "truth.json").read_text())
    rows = []
    for t in truth:
        for cond, ext, mime in (("clean", "png", "image/png"), ("glasses", "jpg", "image/jpeg")):
            if only and cond != only:
                continue
            img = (EVAL / "images" / f"{t['id']}_{cond}.{ext}").read_bytes()
            try:
                got, dt = call_openai(endpoint, model, img, mime)
                err = None
            except Exception as e:
                got, dt, err = {}, 0.0, f"{e.__class__.__name__}: {e}"[:200]
            row = {"id": t["id"], "cond": cond, "secs": round(dt, 2), "error": err, "got": got,
                   "name_ok": norm_name(got.get("name")) == norm_name(t["name"]),
                   "number_ok": norm_num(got.get("number")) == norm_num(t["number"]),
                   "total_ok": (t["set_total"] is None) or norm_num(got.get("set_total")) == norm_num(t["set_total"])}
            row["all_ok"] = row["name_ok"] and row["number_ok"] and row["total_ok"]
            rows.append(row)
            mark = "OK " if row["all_ok"] else "XX "
            print(f"{mark}{cond:8}{t['id']:16} {dt:5.1f}s  want {t['name']} {t['number']}/{t['set_total']}  "
                  f"got {got.get('name')} {got.get('number')}/{got.get('set_total')} {err or ''}")
    (EVAL / "results").mkdir(exist_ok=True)
    (EVAL / "results" / f"{label}.json").write_text(json.dumps({"label": label, "endpoint": endpoint, "model": model, "rows": rows}, indent=1))
    summarize(label, rows)


def summarize(label: str, rows: list[dict]) -> dict:
    out = {"label": label}
    for cond in ("clean", "glasses"):
        r = [x for x in rows if x["cond"] == cond]
        if not r:
            continue
        lat = sorted(x["secs"] for x in r if not x["error"])
        out[cond] = {"n": len(r), "all": sum(x["all_ok"] for x in r), "name": sum(x["name_ok"] for x in r),
                     "number": sum(x["number_ok"] for x in r), "total": sum(x["total_ok"] for x in r),
                     "p50_s": lat[len(lat) // 2] if lat else None, "max_s": lat[-1] if lat else None,
                     "errors": sum(1 for x in r if x["error"])}
        c = out[cond]
        print(f"{label:24} {cond:8} exact {c['all']}/{c['n']}  name {c['name']}  number {c['number']}  total {c['total']}  "
              f"p50 {c['p50_s']}s max {c['max_s']}s errors {c['errors']}")
    return out


def pipeline(base: str, token: str, label: str, cond: str = "glasses") -> None:
    """End to end through the running API: does the full pipeline (read + zoom + catalog + escalation) land on the right printing?"""
    import uuid
    truth = json.loads((EVAL / "truth.json").read_text())
    rows = []
    for t in truth:
        ext, mime = ("jpg", "image/jpeg") if cond == "glasses" else ("png", "image/png")
        img = (EVAL / "images" / f"{t['id']}_{cond}.{ext}").read_bytes()
        b = uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"source\"\r\n\r\neval\r\n--{b}\r\nContent-Disposition: form-data; "
                f"name=\"image\"; filename=\"c.{ext}\"\r\nContent-Type: {mime}\r\n\r\n").encode() + img + f"\r\n--{b}--\r\n".encode()
        req = urllib.request.Request(base.rstrip("/") + "/api/v1/scans", data=body, method="POST", headers={
            "Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={b}"})
        t0 = time.time()
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=300).read())
            got = (r.get("card") or {}).get("catalog_id")
            route = (r.get("identification") or {}).get("route")
            conf = (r.get("identification") or {}).get("confidence")
        except Exception as e:
            got, route, conf = None, [f"error {e}"], 0
        dt = time.time() - t0
        ok = got == t["id"]
        rows.append({"id": t["id"], "got": got, "ok": ok, "secs": round(dt, 2), "route": route, "conf": conf})
        print(f"{'OK ' if ok else 'XX '}{t['id']:16} got {got}  conf {conf}  {dt:.1f}s  {route}")
    n_ok = sum(r["ok"] for r in rows)
    lat = sorted(r["secs"] for r in rows)
    wrong_confident = sum(1 for r in rows if not r["ok"] and r["got"] and (r["conf"] or 0) >= 0.75)
    claude = sum(1 for r in rows if any("claude" in x for x in (r["route"] or [])))
    summary = {"label": label, "cond": cond, "correct": n_ok, "n": len(rows), "p50_s": lat[len(lat) // 2], "max_s": lat[-1],
               "wrong_but_confident": wrong_confident, "used_claude": claude}
    print(summary)
    (EVAL / "results").mkdir(exist_ok=True)
    (EVAL / "results" / f"pipeline-{label}-{cond}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))


def report() -> None:
    lines = ["| model | condition | exact ID | name | number | set total | p50 s | max s |", "|---|---|---|---|---|---|---|---|"]
    pipes = []
    for f in sorted((EVAL / "results").glob("*.json")):
        d = json.loads(f.read_text())
        if isinstance(d, dict) and "summary" in d:
            pipes.append(d["summary"])
            continue
        if not (isinstance(d, dict) and "label" in d):
            continue
        s = summarize(d["label"], d["rows"])
        for cond in ("clean", "glasses"):
            if cond in s:
                c = s[cond]
                lines.append(f"| {d['label']} | {cond} | {c['all']}/{c['n']} | {c['name']} | {c['number']} | {c['total']} | {c['p50_s']} | {c['max_s']} |")
    lines += ["", "Full pipeline through the running API (glasses-quality photos):", "",
              "| setup | exact printing | wrong but confident (>=0.75) | p50 s | max s |", "|---|---|---|---|---|"]
    for p_ in pipes:
        lines.append(f"| {p_['label']} | {p_['correct']}/{p_['n']} | {p_['wrong_but_confident']} | {p_['p50_s']} | {p_['max_s']} |")
    (EVAL / "RESULTS.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "run", "report", "pipeline"])
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    ap.add_argument("--token", default="")
    ap.add_argument("--cond", default="glasses", choices=["clean", "glasses"])
    ap.add_argument("--endpoint", default="http://127.0.0.1:30020/v1")
    ap.add_argument("--model", default="card-vlm")
    ap.add_argument("--label", default="model")
    ap.add_argument("--only", choices=["clean", "glasses"])
    ap.add_argument("--api-key", default="")
    ap.add_argument("--no-think", action="store_true")
    a = ap.parse_args()
    API_KEY = a.api_key
    if a.no_think:
        EXTRA["chat_template_kwargs"] = {"enable_thinking": False}
    if a.cmd == "pipeline":
        pipeline(a.base, a.token, a.label, a.cond)
    else:
        {"build": build, "report": report}.get(a.cmd, lambda: run(a.endpoint, a.model, a.label, a.only))()
