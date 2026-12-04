#!/usr/bin/env python3
"""Does image matching (DINOv3 embeddings vs official catalog images) pick the right printing among same-name cards?
Uses the true name to build the candidate set, so it measures the matching step alone.
Usage: python3 scripts/match_eval.py [--embed http://127.0.0.1:30030] [--vlm http://127.0.0.1:30020/v1]"""

import argparse, urllib.error, base64, io, json, re, sys, time, urllib.parse, urllib.request
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
CAND = EVAL / "candidates"


def http(url, body=None, raw=False, timeout=120):
    for attempt in range(4):
        try:
            return _http(url, body, raw, timeout)
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))


def _http(url, body=None, raw=False, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "User-Agent": "CardScout-eval/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data)


def b64(img: Image.Image) -> str:
    buf = io.BytesIO(); img.convert("RGB").save(buf, "JPEG", quality=92); return base64.b64encode(buf.getvalue()).decode()


def norm(s): return re.sub(r"[^a-z0-9]+", "", (s or "").lower().replace("é", "e"))


def crop_card(vlm, img: Image.Image) -> Image.Image:
    buf = io.BytesIO(); img.convert("RGB").save(buf, "JPEG", quality=92)
    body = {"model": "card-vlm", "temperature": 0, "max_tokens": 60, "messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
        {"type": "text", "text": 'Locate the trading card. Output JSON {"bbox_2d":[x1,y1,x2,y2]} in 0-1000 normalized coordinates.'}]}]}
    out = http(vlm + "/chat/completions", body)["choices"][0]["message"]["content"]
    n = [int(v) for v in re.findall(r"-?\d+", out[out.find("["):])[:4]]
    W, H = img.size
    return img.crop((int(n[0] / 1000 * W), int(n[1] / 1000 * H), int(n[2] / 1000 * W), int(n[3] / 1000 * H)))


def candidates(name: str) -> list[dict]:
    res = http("https://api.tcgdex.net/v2/en/cards?" + urllib.parse.urlencode({"name": name}))
    out = []
    for c in res:
        if norm(c["name"]) != norm(name) or not c.get("image"):
            continue
        f = CAND / f"{c['id']}.webp"
        if not f.exists():
            try:
                f.write_bytes(http(c["image"] + "/low.webp", raw=True))
            except Exception:
                continue
        out.append({"id": c["id"], "file": f})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--embed", default="http://127.0.0.1:30030")
    ap.add_argument("--vlm", default="http://127.0.0.1:30020/v1")
    a = ap.parse_args()
    CAND.mkdir(parents=True, exist_ok=True)
    truth = json.loads((EVAL / "truth.json").read_text())
    rows = []
    for t in truth:
        cands = candidates(t["name"])
        if not cands:
            print("no candidates", t["id"]); continue
        cvecs = []
        for i in range(0, len(cands), 32):
            chunk = cands[i:i + 32]
            cvecs += http(a.embed + "/embed", {"images": [b64(Image.open(c["file"])) for c in chunk]})["vectors"]
        for cond, ext in (("clean", "png"), ("glasses", "jpg")):
            img = Image.open(EVAL / "images" / f"{t['id']}_{cond}.{ext}")
            t0 = time.time()
            q = crop_card(a.vlm, img) if cond == "glasses" else img
            qv = http(a.embed + "/embed", {"images": [b64(q)]})["vectors"][0]
            sims = sorted(((sum(x * y for x, y in zip(qv, v)), c["id"]) for v, c in zip(cvecs, cands)), reverse=True)
            dt = time.time() - t0
            top, margin = sims[0][1], sims[0][0] - (sims[1][0] if len(sims) > 1 else 0)
            ok = top == t["id"]
            rank = next((i + 1 for i, (_, cid) in enumerate(sims) if cid == t["id"]), None)
            rows.append({"id": t["id"], "cond": cond, "ok": ok, "rank": rank, "n_cands": len(cands), "margin": round(margin, 4), "secs": round(dt, 2)})
            print(f"{'OK ' if ok else 'XX '}{cond:8}{t['id']:16} among {len(cands):3} printings -> {top:16} rank {rank} margin {margin:.3f} {dt:.2f}s")
    for cond in ("clean", "glasses"):
        r = [x for x in rows if x["cond"] == cond]
        print(f"{cond}: top-1 {sum(x['ok'] for x in r)}/{len(r)}, top-3 {sum(1 for x in r if x['rank'] and x['rank'] <= 3)}/{len(r)}, "
              f"avg candidates {sum(x['n_cands'] for x in r) / len(r):.0f}")
    (EVAL / "results" / "match-dinov3.json").write_text(json.dumps(rows, indent=1))


main()
