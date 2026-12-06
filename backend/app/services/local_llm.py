"""Local model on the DGX Spark (vLLM, OpenAI-compatible): free, private, ~2 s per card read."""

import base64
import io
import json
import re
import time

import httpx
from PIL import Image

from ..config import get_settings
from . import http

_health: tuple[bool, float] = (False, 0.0)


async def available() -> bool:
    global _health
    if time.time() - _health[1] < 20:
        return _health[0]
    s = get_settings()
    if not s.local_vlm_url:
        _health = (False, time.time())
        return False
    try:
        r = await http.client().get(s.local_vlm_url.rstrip("/") + "/models", timeout=3, headers=_auth())
        ok = r.status_code == 200
    except httpx.HTTPError:
        ok = False
    _health = (ok, time.time())
    return ok


def _auth() -> dict:
    key = get_settings().local_vlm_api_key
    return {"Authorization": f"Bearer {key}"} if key else {}


def _image_part(image: bytes, mime: str = "image/jpeg") -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(image).decode()}"}}


EFFORTS = {"off", "low", "high", "xhigh"}
# Qwen4 slips a CJK character into ~4% of English replies; one retry with a new seed clears it
CJK_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")


def reasoning_effort() -> str:
    """The configured effort, or "" to send none. Qwen4 rejects "medium" (HTTP 400): it maps to "high"."""
    e = get_settings().local_vlm_reasoning_effort.strip().lower()
    e = "high" if e == "medium" else e
    if e and e not in EFFORTS:
        raise ValueError(f"LOCAL_VLM_REASONING_EFFORT must be one of {sorted(EFFORTS)}, got {e!r}")
    return e


async def chat(messages: list[dict], *, schema: dict | None = None, tools: list[dict] | None = None,
               max_tokens: int = 800, timeout: float = 60) -> tuple[dict, dict]:
    """Returns (assistant message, usage)."""
    s = get_settings()
    effort = reasoning_effort()
    thinking = effort not in ("", "off")
    if thinking:
        # high effort thinks for thousands of tokens before the answer: callers' small budgets (20 for a number,
        # 60 for a box) would end every reply inside the reasoning
        max_tokens = max(max_tokens, s.local_vlm_min_max_tokens_tools if tools else s.local_vlm_min_max_tokens)
        timeout = max(timeout, s.local_vlm_reasoning_timeout)
    body: dict = {"model": s.local_vlm_model, "messages": messages, "temperature": 0, "max_tokens": max_tokens}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema, "strict": True}}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if s.local_vlm_extra_body:
        body.update(json.loads(s.local_vlm_extra_body))
    if effort:
        body["reasoning_effort"] = effort
        kw = body.get("chat_template_kwargs")
        if isinstance(kw, dict) and "enable_thinking" in kw:  # never both: the effort decides
            body["chat_template_kwargs"] = {k: v for k, v in kw.items() if k != "enable_thinking"} or None
            if body["chat_template_kwargs"] is None:
                del body["chat_template_kwargs"]
    url = s.local_vlm_url.rstrip("/") + "/chat/completions"
    for attempt in range(2):
        r = await http.client().post(url, json=body, timeout=timeout, headers=_auth())
        r.raise_for_status()
        data = r.json()
        choice = data["choices"][0]
        msg, content = choice["message"], choice["message"].get("content") or ""
        if not effort or attempt:
            break
        if choice.get("finish_reason") == "length" or not (content.strip() or msg.get("tool_calls")):
            # cut off mid-thought: once more with room to finish (under the server's 65536-token context)
            body["max_tokens"] = min(body["max_tokens"] * 2, 56000)
        elif CJK_RE.search(content):
            body["seed"] = int(time.time() * 1000) % 2**31
        else:
            break
    return msg, data.get("usage") or {}


BOX_RE = re.compile(r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]")


def parse_boxes(text: str) -> list[list[int]]:
    """Every [x1,y1,x2,y2] group in a model reply. Parsing groups (not a flat number stream) keeps stray digits in
    labels like "N64" or "SX-70" from shifting every box after them."""
    return [[int(float(v)) for v in m.groups()] for m in BOX_RE.finditer(re.sub(r"^.*?</think>", "", text or "", flags=re.S))]


def parse_json(text: str) -> dict:
    text = re.sub(r"^.*?</think>", "", text or "", flags=re.S)
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


# The model pretty-prints JSON by default (a newline and indent per field): ~30 extra tokens at ~20 ms each. Asked for one
# line it gives the same card answers ~0.6 s faster (5 glasses-like cards, Dec 3: 3.53 -> 2.95 s per read). Card reads
# only: on item reads it cost brands (gate, Dec 3: items 12 -> 10/12).
ONE_LINE = "\nAnswer with minified JSON on a single line (no spaces or line breaks between fields)."


async def vision_json(image: bytes, prompt: str, schema: dict, max_tokens: int = 400, one_line: bool = False) -> tuple[dict, dict]:
    msg, usage = await chat([{"role": "user", "content": [_image_part(image), {"type": "text", "text": prompt + (ONE_LINE if one_line else "")}]}],
                            schema=schema, max_tokens=max_tokens)
    return parse_json(msg.get("content") or ""), usage


async def locate_card(image: bytes, source: bytes | None = None) -> bytes | None:
    """Crop the card out of the photo (JPEG bytes), using the model's grounding box. With `source` (the same photo at
    full resolution) the box is cut from that, with a small margin so OpenCV can find the card's edges."""
    msg, _ = await chat([{"role": "user", "content": [
        _image_part(image),
        {"type": "text", "text": 'Locate the trading card. Output JSON {"bbox_2d":[x1,y1,x2,y2]} in 0-1000 normalized coordinates.'}]}],
        max_tokens=60)
    content = msg.get("content") or ""
    # the model answers '[{"bbox_2d": [558, 449, 692, 682], ...}]': read the numbers inside the box's own brackets
    # (taking digits from the first "[" picked up the "2" of "bbox_2d" and cut every crop into a wrong strip)
    m = re.search(r"bbox_2d\"?\s*:\s*\[([^\]]*)\]", content) or re.search(r"\[\s*(-?\d+(?:\s*,\s*-?\d+){3})\s*\]", content)
    nums = [int(float(v)) for v in re.findall(r"-?\d+(?:\.\d+)?", m.group(1))][:4] if m else []
    if len(nums) != 4:
        return None
    small = Image.open(io.BytesIO(image))
    if (nums[2] - nums[0]) / 1000 * small.width < 40 or (nums[3] - nums[1]) / 1000 * small.height < 60:
        return None
    img = Image.open(io.BytesIO(source or image)).convert("RGB")
    W, H = img.size
    pad = 0.06 if source else 0.0
    bw, bh = nums[2] - nums[0], nums[3] - nums[1]
    x1, y1, x2, y2 = ((nums[0] - pad * bw) / 1000 * W, (nums[1] - pad * bh) / 1000 * H,
                      (nums[2] + pad * bw) / 1000 * W, (nums[3] + pad * bh) / 1000 * H)
    buf = io.BytesIO()
    img.crop((int(max(0, x1)), int(max(0, y1)), int(min(W, x2)), int(min(H, y2)))).save(buf, "JPEG", quality=92)
    return buf.getvalue()


FOCUS_PROMPT = ('Find the one item the person is looking at: the main object in focus, nearest the center of the photo '
                '(not the blurred background, not a screen, wall or furniture). Output JSON {"bbox_2d":[x1,y1,x2,y2]} '
                "in 0-1000 normalized coordinates.")


async def focus_item(image: bytes, source: bytes | None = None) -> tuple[bytes, float] | None:
    """The item the wearer is looking at, cut out of a cluttered glasses photo (with a 12% margin for context) and
    brightened when dark: eBay's image search and the model both did far better on it than on the whole frame (a
    white horse figurine in a dark room came back as "vintage photo slides"; a bag in front of a mixer as the mixer).
    Returns (crop, share of the photo it covers) or None."""
    from PIL import ImageOps, ImageStat

    msg, _ = await chat([{"role": "user", "content": [_image_part(image), {"type": "text", "text": FOCUS_PROMPT}]}],
                        max_tokens=60)
    content = msg.get("content") or ""
    m = re.search(r"bbox_2d\"?\s*:\s*\[([^\]]*)\]", content) or re.search(r"\[\s*(-?\d+(?:\s*,\s*-?\d+){3})\s*\]", content)
    nums = [int(float(v)) for v in re.findall(r"-?\d+(?:\.\d+)?", m.group(1))][:4] if m else []
    if len(nums) != 4 or nums[2] <= nums[0] or nums[3] <= nums[1]:
        return None
    img = Image.open(io.BytesIO(source or image)).convert("RGB")  # cut from the full-res photo when there is one
    W, H = img.size
    bw, bh = nums[2] - nums[0], nums[3] - nums[1]
    share = bw * bh / 1e6
    pad = 0.12
    box = (int(max(0, (nums[0] - pad * bw) / 1000 * W)), int(max(0, (nums[1] - pad * bh) / 1000 * H)),
           int(min(W, (nums[2] + pad * bw) / 1000 * W)), int(min(H, (nums[3] + pad * bh) / 1000 * H)))
    if box[2] - box[0] < 64 or box[3] - box[1] < 64:
        return None
    crop = img.crop(box)
    if ImageStat.Stat(crop.convert("L")).mean[0] < 90:  # a dim room: stretch the levels so details show
        crop = ImageOps.autocontrast(crop, cutoff=1)
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=92)
    return buf.getvalue(), share


async def zoom_number(card_jpeg: bytes) -> str | None:
    """Second look at the collector number: bottom strip of the cropped card, upscaled 3x."""
    card = Image.open(io.BytesIO(card_jpeg)).convert("RGB")
    cw, ch = card.size
    strip = card.crop((0, int(ch * 0.86), cw, ch)).resize((cw * 3, max(1, int(ch * 0.14)) * 3), Image.LANCZOS)
    buf = io.BytesIO()
    strip.save(buf, "JPEG", quality=92)
    msg, _ = await chat([{"role": "user", "content": [
        _image_part(buf.getvalue()),
        {"type": "text", "text": 'Bottom strip of a Pokémon card. Read the collector number exactly as printed, e.g. "025/198", '
                                 '"TG05/TG30", "SWSH050". Answer with only that text, or "none".'}]}], max_tokens=20)
    out = (msg.get("content") or "").strip().strip('"')
    return None if not out or out.lower() == "none" else out
