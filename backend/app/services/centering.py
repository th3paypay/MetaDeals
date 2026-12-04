"""Measured centering of the card front (border widths on the OpenCV-straightened card), like a grader's ruler.

For each side we walk inward along many scanlines from the card edge until the colour leaves the border colour, and
take the median width. Graders quote centering as the larger share of each axis (e.g. 60/40 left/right). Full-art
cards have no uniform border, and loose crops have background in the "border": both are detected and reported as not
measurable rather than guessed. Accuracy from a phone/glasses photo is about ±2-3 points.
"""

import io

import numpy as np
from PIL import Image

# PSA front-centering limits (worse axis): PSA 10 needs 55/45 or better, 9 -> 60/40, 8 -> 65/35, 7 -> 70/30,
# 6 -> 80/20, 5 -> 85/15 (psacard.com grading standards).
PSA_LIMITS = [(55, "PSA 10"), (60, "PSA 9"), (65, "PSA 8"), (70, "PSA 7"), (80, "PSA 6"), (85, "PSA 5")]
IN_BORDER = 48.0  # colour distance from the border colour that still counts as border (lighting, glare)
SCAN = 0.2  # walk at most this far into the card from each edge


def _runs(strip: np.ndarray, ref: np.ndarray) -> float | None:
    """Border width along one scanline: from where the border starts (the warp can leave a few px of background at
    the very edge) to where it ends (art frame). Both transitions need 3 consecutive pixels to count."""
    d = np.linalg.norm(strip - ref, axis=1)
    inside = d < IN_BORDER
    n = len(inside)
    start = next((i for i in range(min(n - 3, 14)) if inside[i:i + 3].all()), None)
    if start is None:
        return None
    if start > 0 and d[0] > IN_BORDER:
        # background sliver at the edge: JPEG smears that edge over ~2 px, so put the card edge at the midpoint
        half = (d[0] + d[start]) / 2
        start = next((i for i in range(start + 1) if d[i] < half), start)
    end = next((i for i in range(start + 3, n - 3) if not inside[i:i + 3].any()), None)
    return None if end is None else float(end - start)


def _side_widths(img: np.ndarray, ref: np.ndarray, side: str) -> tuple[float, float] | None:
    h, w, _ = img.shape
    lines = range(int((h if side in ("left", "right") else w) * 0.25), int((h if side in ("left", "right") else w) * 0.75), 4)
    widths = []
    for i in lines:
        if side == "left":
            strip = img[i, :int(w * SCAN)]
        elif side == "right":
            strip = img[i, w - int(w * SCAN):][::-1]
        elif side == "top":
            strip = img[:int(h * SCAN), i]
        else:
            strip = img[h - int(h * SCAN):, i][::-1]
        r = _runs(strip, ref)
        if r is not None:
            widths.append(r)
    if len(widths) < 0.5 * len(lines):
        return None
    widths = np.array(widths)
    med = float(np.median(widths))
    agree = float(np.mean(np.abs(widths - med) <= max(2.0, 0.1 * med)))
    return med, agree


def measure(card_jpeg: bytes) -> dict | None:
    """{'lr': '55/45', 'tb': '60/40', 'worst': 60, 'psa_cap': 'PSA 9', 'px': {...}} or None when not measurable."""
    img = np.asarray(Image.open(io.BytesIO(card_jpeg)).convert("RGB"), dtype=np.float32)
    h, w, _ = img.shape
    # border colour: a band 6-10 px in from each edge (inside even a thin border, past any background sliver)
    bands = [img[int(h * .3):int(h * .7), 6:10], img[int(h * .3):int(h * .7), w - 10:w - 6],
             img[6:10, int(w * .3):int(w * .7)], img[h - 10:h - 6, int(w * .3):int(w * .7)]]
    meds = [np.median(b.reshape(-1, 3), axis=0) for b in bands]
    ref = np.median(np.stack(meds), axis=0)
    if any(np.linalg.norm(m - ref) > 50 for m in meds):
        return None  # the edges don't share one border colour: full art, or a loose crop
    sides = {}
    for side in ("left", "right", "top", "bottom"):
        r = _side_widths(img, ref, side)
        if r is None or r[1] < 0.6:
            return None
        sides[side] = r[0]
    dims = {"left": w, "right": w, "top": h, "bottom": h}
    if any(not 0.012 * dims[s] <= v <= 0.15 * dims[s] for s, v in sides.items()):
        return None  # implausible border width
    if max(sides.values()) > 2.2 * float(np.median(list(sides.values()))):
        return None  # one "border" far wider than the rest: usually a same-colour design band (EX-era footer), not
        #              real miscentering; better to say nothing than call a card off-centre wrongly

    def share(a, b):
        return round(max(a, b) / (a + b) * 100)

    lr, tb = share(sides["left"], sides["right"]), share(sides["top"], sides["bottom"])
    worst = max(lr, tb)
    cap = next((g for lim, g in PSA_LIMITS if worst <= lim), "PSA 4 or lower")
    return {"lr": f"{lr}/{100 - lr}", "tb": f"{tb}/{100 - tb}", "worst": worst, "psa_cap": cap,
            "px": {k: round(v, 1) for k, v in sides.items()}, "method": "measured border widths (±2-3 points)"}
