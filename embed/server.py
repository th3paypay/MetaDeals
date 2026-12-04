"""Card image embeddings with DINOv3 (local GPU). POST /embed {images:[base64 jpeg/png/webp]} -> {vectors:[[...]]} (L2-normalised)."""

import base64
import io
import os

import torch
from fastapi import FastAPI
from PIL import Image
from pydantic import BaseModel
from transformers import AutoImageProcessor, AutoModel

MODEL = os.environ.get("EMBED_MODEL", "/m")
dev = "cuda" if torch.cuda.is_available() else "cpu"
proc = AutoImageProcessor.from_pretrained(MODEL)
model = AutoModel.from_pretrained(MODEL, torch_dtype=torch.bfloat16).to(dev).eval()
app = FastAPI()


class In(BaseModel):
    images: list[str]


@torch.inference_mode()
def embed(imgs: list[Image.Image]) -> list[list[float]]:
    batch = proc(images=imgs, return_tensors="pt").to(dev)
    out = model(pixel_values=batch["pixel_values"].to(torch.bfloat16))
    v = out.pooler_output if getattr(out, "pooler_output", None) is not None else out.last_hidden_state[:, 0]
    v = torch.nn.functional.normalize(v.float(), dim=-1)
    return v.cpu().tolist()


@app.get("/health")
def health():
    return {"ok": True, "device": dev, "model": MODEL}


@app.post("/embed")
def embed_route(body: In):
    imgs = [Image.open(io.BytesIO(base64.b64decode(b))).convert("RGB") for b in body.images[:64]]
    return {"vectors": embed(imgs)}


# ---------------------------------------------------------------- fast card detection + geometric re-ranking (OpenCV)
# Detection follows the classic contour -> 4-point polygon -> perspective-warp recipe used by open-source card
# scanners (e.g. PokVault); re-ranking counts RANSAC-verified ORB matches, as in local-feature re-ranking.
import cv2  # noqa: E402
import numpy as np  # noqa: E402

CARD_W, CARD_H = 500, 698  # 63 x 88 mm aspect
_orb = cv2.ORB_create(nfeatures=1500, fastThreshold=10)
_bf = cv2.BFMatcher(cv2.NORM_HAMMING)


def _decode(b: str) -> np.ndarray:
    arr = np.frombuffer(base64.b64decode(b), np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("bad image")
    return img


def _order(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_card(img: np.ndarray):
    """Largest convex 4-sided contour with a card-like aspect ratio. Returns (quad in original pixels, method) or None."""
    h, w = img.shape[:2]
    scale = 1400 / max(h, w)  # 900 px lost glasses cards at arm's length (~3% of a 4032x3024 still, Dec 2)
    small = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img.copy()
    scale = min(scale, 1.0)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    area_img = small.shape[0] * small.shape[1]
    for method, edges in (("canny", cv2.dilate(cv2.Canny(gray, 30, 120), np.ones((3, 3), np.uint8), iterations=2)),
                          ("otsu", cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]),
                          ("adaptive", cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 5))):
        cnts, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:8]:
            area = cv2.contourArea(c)
            # a held card can be as little as ~2% of a glasses frame; near the whole frame is the frame's own edge
            # (a 4032x3024 still is 4:3, inside the card aspect window)
            if area < 0.015 * area_img or area > 0.9 * area_img:
                continue
            approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
            if len(approx) != 4 or not cv2.isContourConvex(approx):
                rect = cv2.minAreaRect(c)  # rounded corners/glare: fall back to the min-area rectangle if it fills the contour
                if area / max(rect[1][0] * rect[1][1], 1) < 0.85:
                    continue
                approx = cv2.boxPoints(rect).reshape(-1, 1, 2)
            q = _order(approx.reshape(4, 2).astype(np.float32))
            # the quad itself, not just the contour, must be card-sized: a min-area rectangle around a ragged
            # whole-frame contour came out as the photo's own border (glasses, Dec 2: a 4032x3024 still "warped"
            # whole and read as "Charizard ex")
            sh, sw = small.shape[:2]
            on_edge = sum([q[:, 0].min() < 3, q[:, 1].min() < 3, q[:, 0].max() > sw - 4, q[:, 1].max() > sh - 4])
            if cv2.contourArea(q) > 0.85 * area_img or on_edge >= 3:
                continue
            wq = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
            hq = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
            ratio = min(wq, hq) / max(wq, hq)
            if 0.62 < ratio < 0.80:
                return q / scale, method
    return None


def warp(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    q = quad.copy()
    if np.linalg.norm(q[1] - q[0]) > np.linalg.norm(q[3] - q[0]):  # landscape: rotate so the card is portrait
        q = np.roll(q, -1, axis=0)
    dst = np.array([[0, 0], [CARD_W - 1, 0], [CARD_W - 1, CARD_H - 1], [0, CARD_H - 1]], np.float32)
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(q, dst), (CARD_W, CARD_H))


class DetectIn(BaseModel):
    image: str


@app.post("/detect")
def detect_route(body: DetectIn):
    img = _decode(body.image)
    found = find_card(img)
    if not found:
        # the multi-card finder digs out small or low-contrast cards (glasses stills, sleeves); take the biggest
        quads = find_cards(img, max_cards=4)
        found = (max(quads, key=lambda q: cv2.contourArea(q.astype(np.float32))), "multi") if quads else None
        if found:
            # it can lock onto part of the card (the art box); look again around it, where the card is now big
            x, y, bw, bh = cv2.boundingRect(found[0].astype(np.int32))
            m = int(0.8 * max(bw, bh))
            x0, y0 = max(0, x - m), max(0, y - m)
            sub = img[y0:min(img.shape[0], y + bh + m), x0:min(img.shape[1], x + bw + m)]
            again = find_card(sub)
            if again and cv2.contourArea(again[0]) > 1.1 * cv2.contourArea(found[0].astype(np.float32)):
                found = (again[0] + np.array([x0, y0], np.float32), "multi+refine")
    if not found:
        return {"found": False}
    quad, method = found
    ok, buf = cv2.imencode(".jpg", warp(img, quad), [cv2.IMWRITE_JPEG_QUALITY, 92])
    return {"found": True, "method": method, "quad": quad.round(1).tolist(), "warped": base64.b64encode(buf.tobytes()).decode()}


def _feats(img: np.ndarray):
    g = cv2.cvtColor(cv2.resize(img, (CARD_W, CARD_H)), cv2.COLOR_BGR2GRAY)
    g = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(g)
    return _orb.detectAndCompute(g, None)


class RerankIn(BaseModel):
    query: str
    candidates: list[dict]  # [{"id": ..., "image": base64}]


@app.post("/rerank")
def rerank_route(body: RerankIn):
    kq, dq = _feats(_decode(body.query))
    out = []
    for c in body.candidates[:12]:
        inliers = 0
        try:
            kc, dc = _feats(_decode(c["image"]))
            if dq is not None and dc is not None and len(kq) >= 8 and len(kc) >= 8:
                pairs = _bf.knnMatch(dq, dc, k=2)
                good = [m for m, n in (p for p in pairs if len(p) == 2) if m.distance < 0.8 * n.distance]
                if len(good) >= 8:
                    src = np.float32([kq[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
                    dst = np.float32([kc[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
                    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 6.0)
                    inliers = int(mask.sum()) if mask is not None else 0
        except Exception:
            inliers = 0
        out.append({"id": c["id"], "inliers": inliers})
    return {"results": out}


# ---------------------------------------------------------------- many cards in one frame (binder page, table at a show)

def _quad_ok(c, area_img, min_frac, max_frac):
    area = cv2.contourArea(c)
    if area < min_frac * area_img or area > max_frac * area_img:
        return None
    approx = cv2.approxPolyDP(c, 0.03 * cv2.arcLength(c, True), True)
    if len(approx) != 4 or not cv2.isContourConvex(approx):
        rect = cv2.minAreaRect(c)
        if area / max(rect[1][0] * rect[1][1], 1) < 0.8:
            return None
        approx = cv2.boxPoints(rect).reshape(-1, 1, 2)
    q = _order(approx.reshape(4, 2).astype(np.float32))
    wq = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    hq = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    ratio = min(wq, hq) / max(wq, hq)
    return (q, area) if 0.60 < ratio < 0.82 else None


def find_cards(img: np.ndarray, max_cards: int = 24):
    """All card-shaped quads in the frame (cards on a table, sleeves in a binder page)."""
    h, w = img.shape[:2]
    scale = min(1.0, 1400 / max(h, w))
    small = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    area_img = small.shape[0] * small.shape[1]
    found = []
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    maps = [cv2.dilate(cv2.Canny(blurred, lo, hi), np.ones((3, 3), np.uint8), iterations=it)
            for lo, hi, it in ((30, 120, 1), (50, 150, 2), (20, 80, 1))]
    maps.append(cv2.adaptiveThreshold(blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 41, 7))
    for m in maps:
        cnts, _ = cv2.findContours(m, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            got = _quad_ok(c, area_img, 0.004, 0.6)
            if got:
                found.append(got)
    # de-duplicate: drop quads that contain 2+ other card centres (a whole binder page / a group), then NMS on IoU
    found.sort(key=lambda x: -x[1])
    centres = [x[0].mean(0) for x in found]
    keep = []
    for i, (q, a) in enumerate(found):
        inside = sum(1 for j, cpt in enumerate(centres) if j != i and found[j][1] < 0.6 * a
                     and cv2.pointPolygonTest(q.reshape(-1, 1, 2), tuple(map(float, cpt)), False) > 0)
        if inside >= 2:
            continue
        box = cv2.boundingRect(q.astype(np.int32))
        dup = False
        for kq, ka, kb in keep:
            x1, y1 = max(box[0], kb[0]), max(box[1], kb[1])
            x2, y2 = min(box[0] + box[2], kb[0] + kb[2]), min(box[1] + box[3], kb[1] + kb[3])
            inter = max(0, x2 - x1) * max(0, y2 - y1)
            if inter / min(box[2] * box[3], kb[2] * kb[3]) > 0.5:
                dup = True
                break
        if not dup:
            keep.append((q, a, box))
        if len(keep) >= max_cards:
            break
    return [(q / scale) for q, _, _ in keep]


@app.post("/detect_all")
def detect_all_route(body: DetectIn):
    img = _decode(body.image)
    out = []
    for q in find_cards(img):
        ok, buf = cv2.imencode(".jpg", warp(img, q), [cv2.IMWRITE_JPEG_QUALITY, 90])
        out.append({"quad": q.round(1).tolist(), "warped": base64.b64encode(buf.tobytes()).decode()})
    return {"cards": out}


class RefineIn(BaseModel):
    image: str
    boxes: list[list[float]]  # pixel [x1, y1, x2, y2] from the vision model


@app.post("/refine")
def refine_route(body: RefineIn):
    """For each rough box, find the exact card outline inside it and straighten it; fall back to the box crop."""
    img = _decode(body.image)
    H, W = img.shape[:2]
    out = []
    for x1, y1, x2, y2 in body.boxes[:24]:
        pw, ph = (x2 - x1) * 0.08, (y2 - y1) * 0.08
        ax1, ay1, ax2, ay2 = int(max(0, x1 - pw)), int(max(0, y1 - ph)), int(min(W, x2 + pw)), int(min(H, y2 + ph))
        sub = img[ay1:ay2, ax1:ax2]
        if sub.size == 0:
            continue
        found = find_card(sub)
        if found and cv2.contourArea(found[0].reshape(-1, 1, 2)) > 0.45 * (x2 - x1) * (y2 - y1):
            quad = found[0] + np.array([ax1, ay1], np.float32)
            card, how = warp(img, quad), "box+outline"
        else:
            quad = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.float32)
            card, how = cv2.resize(img[int(y1):int(y2), int(x1):int(x2)], (CARD_W, CARD_H)), "box"
        ok, buf = cv2.imencode(".jpg", card, [cv2.IMWRITE_JPEG_QUALITY, 90])
        out.append({"quad": quad.round(1).tolist(), "how": how, "warped": base64.b64encode(buf.tobytes()).decode()})
    return {"cards": out}


# ---------------------------------------------------------------- lazily loaded extras (first call loads the model)
# BiRefNet (MIT) cuts an item out of its background for clean listing photos; Whisper large-v3-turbo (MIT) transcribes
# speech for live captions. Both come from the read-only Hugging Face cache mounted at $HF_HOME, offline.
import threading  # noqa: E402

_lock = threading.Lock()
_extra: dict = {}


def _local(repo: str) -> str:
    """Snapshot folder of a model in the mounted HF cache (only the weights/config/code files were downloaded)."""
    root = os.path.join(os.environ.get("HF_HOME", "/hf"), "hub", "models--" + repo.replace("/", "--"))
    with open(os.path.join(root, "refs", "main")) as f:
        return os.path.join(root, "snapshots", f.read().strip())


def _birefnet():
    with _lock:
        if "birefnet" not in _extra:
            from transformers import AutoModelForImageSegmentation
            m = AutoModelForImageSegmentation.from_pretrained(_local("ZhengPeng7/BiRefNet"), trust_remote_code=True)
            _extra["birefnet"] = m.to(dev).eval().half()
        return _extra["birefnet"]


def _whisper():
    with _lock:
        if "whisper" not in _extra:
            from transformers import pipeline
            _extra["whisper"] = pipeline("automatic-speech-recognition", model=_local("openai/whisper-large-v3-turbo"),
                                         torch_dtype=torch.float16, device=dev)
        return _extra["whisper"]


class CutoutIn(BaseModel):
    image: str
    pad: float = 0.08  # white margin around the item, as a fraction of its size


@app.post("/cutout")
@torch.inference_mode()
def cutout_route(body: CutoutIn):
    """Item on pure white, cropped square around it (eBay's preferred main photo). Also returns how much of the frame
    the item fills and how sure the mask is, so the caller can fall back to the original photo."""
    img = Image.open(io.BytesIO(base64.b64decode(body.image))).convert("RGB")
    x = torch.from_numpy(np.asarray(img.resize((1024, 1024)), dtype=np.float32) / 255.0).permute(2, 0, 1)
    x = (x - torch.tensor([0.485, 0.456, 0.406])[:, None, None]) / torch.tensor([0.229, 0.224, 0.225])[:, None, None]
    pred = _birefnet()(x[None].to(dev).half())[-1].sigmoid()[0, 0].float().cpu().numpy()
    mask = cv2.resize(pred, img.size, interpolation=cv2.INTER_LINEAR)
    fg = mask > 0.5
    coverage = float(fg.mean())
    confident = float(((mask < 0.1) | (mask > 0.9)).mean())
    if coverage < 0.01:
        return {"ok": False, "coverage": coverage, "confidence": confident}
    ys, xs = np.where(fg)
    x1, x2, y1, y2 = xs.min(), xs.max(), ys.min(), ys.max()
    side = int(max(x2 - x1, y2 - y1) * (1 + 2 * body.pad))
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    rgb = np.asarray(img, dtype=np.float32)
    a = mask[..., None]
    out = (rgb * a + 255.0 * (1 - a)).clip(0, 255).astype(np.uint8)
    canvas = Image.new("RGB", (side, side), (255, 255, 255))
    canvas.paste(Image.fromarray(out).crop((max(0, cx - side // 2), max(0, cy - side // 2),
                                            min(img.width, cx + side // 2), min(img.height, cy + side // 2))),
                 (max(0, side // 2 - cx), max(0, side // 2 - cy)))
    if side > 1600:
        canvas = canvas.resize((1600, 1600), Image.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=92)
    return {"ok": True, "image": base64.b64encode(buf.getvalue()).decode(), "coverage": round(coverage, 3),
            "confidence": round(confident, 3)}


class AsrIn(BaseModel):
    pcm16: str  # base64 little-endian 16-bit mono PCM at 16 kHz
    language: str | None = None  # None = detect


@app.post("/asr")
def asr_route(body: AsrIn):
    audio = np.frombuffer(base64.b64decode(body.pcm16), dtype=np.int16).astype(np.float32) / 32768.0
    if audio.size < 1600:  # < 0.1 s
        return {"text": "", "language": None, "rms": 0.0}
    rms = float(np.sqrt(np.mean(audio ** 2)))
    if rms < 0.004:  # silence: don't let Whisper hallucinate ("Thank you.")
        return {"text": "", "language": None, "rms": round(rms, 4)}
    kw = {"task": "transcribe"}
    if body.language:
        kw["language"] = body.language
    out = _whisper()({"raw": audio, "sampling_rate": 16000}, generate_kwargs=kw, return_language=True)
    chunks = out.get("chunks") or []
    lang = (chunks[0].get("language") if chunks else None) or body.language
    return {"text": (out.get("text") or "").strip(), "language": lang, "rms": round(rms, 4)}
