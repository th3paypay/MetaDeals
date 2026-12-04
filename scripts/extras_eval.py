#!/usr/bin/env python3
"""Live captions, barcodes and listing cutouts against the running stack. Spark only: no Claude, no eBay calls.

- captions: eight spoken phrases ("Front left", "Rear center", ...) from ALSA's test sounds, streamed in 1 s chunks
  through POST /api/v1/captions; score = share of expected words that come back, plus per-chunk latency
- barcodes: three photos with an ISBN / EAN / UPC through Everyday "what's this?" (claude=false); the answer must name
  the product the barcode identifies
- cutouts: three real item photos through the embed service's BiRefNet /cutout; must pass the listing quality gate
Usage: extras_eval.py --token T [--base URL] [--embed URL]
"""
import argparse, base64, json, re, subprocess, time, urllib.request, wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
EX = ROOT / "eval/extras"
ap = argparse.ArgumentParser(); ap.add_argument("--token", required=True); ap.add_argument("--base", default="http://127.0.0.1:8088")
ap.add_argument("--embed", default="http://127.0.0.1:30030")
a = ap.parse_args()
PHRASES = ["Front_Left", "Front_Right", "Front_Center", "Rear_Left", "Rear_Right", "Rear_Center", "Side_Left", "Side_Right"]


def post(url, body, headers=None):
    r = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **(headers or {})})
    return json.load(urllib.request.urlopen(r, timeout=120))


def load16k(p):
    w = wave.open(str(p)); sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
    x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16 if sw == 2 else np.uint8).astype(np.float32)
    if sw == 1:
        x = (x - 128) * 256
    x = x.reshape(-1, ch).mean(1)
    return np.interp(np.arange(0, len(x), sr / 16000), np.arange(len(x)), x).astype(np.int16)


def speech_stream() -> np.ndarray:
    f = EX / "speech_channels.npy"
    if not f.exists():  # built once from the system's ALSA test sounds, then kept with the eval
        gap = np.zeros(int(16000 * 0.9), dtype=np.int16)
        f.parent.mkdir(parents=True, exist_ok=True)
        np.save(f, np.concatenate([np.concatenate([load16k(f"/usr/share/sounds/alsa/{p}.wav"), gap]) for p in PHRASES]))
    return np.load(f)


# ------------------------------------------------------------------------------------------------ captions
auth = {"Authorization": f"Bearer {a.token}"}
pcm = speech_stream()
sid, lines, lat = None, [], []
for i in range(0, len(pcm), 16000):
    t0 = time.time()
    d = post(a.base + "/api/v1/captions", {"stream_id": sid, "pcm16": base64.b64encode(pcm[i:i + 16000].tobytes()).decode(),
                                          "translate_to": "en"}, auth)
    lat.append(time.time() - t0)
    sid = d["stream_id"]
    lines += [c["text"] for c in d["committed"]]
d = post(a.base + "/api/v1/captions", {"stream_id": sid, "pcm16": "", "final": True}, auth)
lines += [c["text"] for c in d["committed"]]
post(a.base + f"/api/v1/captions/{sid}/stop", {}, auth)
heard = re.findall(r"[a-z]+", " ".join(lines).lower())
want = [w for p in PHRASES for w in p.lower().split("_")]
pool = list(heard)
hit = 0
for w in want:  # bag-of-words recall (each heard word used once)
    if w in pool:
        pool.remove(w); hit += 1
cap = {"word_recall": round(hit / len(want), 2), "chunk_p50_s": round(sorted(lat)[len(lat) // 2], 2), "lines": lines}
print("captions", cap["word_recall"], cap["chunk_p50_s"], "|", " / ".join(lines)[:160])

# ------------------------------------------------------------------------------------------------ barcodes
EXPECT = {"book_isbn.jpg": "head first", "food_ean.jpg": "nutella", "food_upc.jpg": "noodle"}
bar = []
for f, want_text in EXPECT.items():
    out = subprocess.run(["curl", "-s", "-H", f"Authorization: Bearer {a.token}", "-F", "text=what's this?", "-F", "claude=false",
                          "-F", "source=eval", "-F", f"image=@{EX / f}", a.base + "/api/v1/life"], capture_output=True, text=True).stdout
    try:
        r = json.loads(out)
        text = " ".join([p.get("headline") or "" for p in r.get("display_pages") or []] + [r.get("spoken") or ""]).lower()
    except ValueError:
        text = ""
    ok = want_text in text
    bar.append(ok)
    print("barcode", "OK " if ok else "XX ", f, "|", text[:90])

# ------------------------------------------------------------------------------------------------ cutouts
cut = []
for f in ("item0.jpg", "item4.jpg", "item9.jpg"):
    try:
        d = post(a.embed + "/cutout", {"image": base64.b64encode((ROOT / "eval/items" / f).read_bytes()).decode()})
        ok = bool(d.get("ok") and d.get("confidence", 0) >= 0.9 and 0.04 <= d.get("coverage", 0) <= 0.97)
    except Exception as e:
        d, ok = {"error": str(e)}, False
    cut.append(ok)
    print("cutout ", "OK " if ok else "XX ", f, d.get("coverage"), d.get("confidence"))

summary = {"captions_word_recall": cap["word_recall"], "captions_chunk_p50_s": cap["chunk_p50_s"],
           "barcode_ok": sum(bar), "cutout_ok": sum(cut)}
(ROOT / "eval/results").mkdir(exist_ok=True)
(ROOT / "eval/results/extras.json").write_text(json.dumps({"summary": summary, "captions": cap}, indent=1))
print(summary)
