"""Live captions and conversation translation.

The phone streams ~1 s chunks of 16 kHz mono PCM. Each stream keeps the audio of the sentence still being spoken;
every chunk re-transcribes it with Whisper large-v3-turbo on the Spark (so words appear while someone talks) and the
line is committed after a pause or ~8 s. Committed lines in another language are translated by the local model.
Nothing leaves the Spark. Streams are in memory and expire after 5 minutes of silence.
"""

import asyncio
import base64
import logging
import time
import uuid

import httpx
import numpy as np

from ..config import get_settings
from . import http, local_llm

log = logging.getLogger(__name__)
RATE = 16000
MAX_BUFFER_S = 8.0  # commit a running sentence at this length even without a pause
PAUSE_RMS = 0.006  # a chunk tail quieter than this counts as a pause
PAUSE_S = 0.6
KEEP_LINES = 20
STREAM_TTL = 300
LANG_NAMES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
              "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "vi": "Vietnamese", "tl": "Tagalog", "ru": "Russian",
              "ar": "Arabic", "hi": "Hindi", "uk": "Ukrainian", "pl": "Polish", "nl": "Dutch"}
_streams: dict[str, dict] = {}


def lang_code(name: str | None) -> str | None:
    """Whisper reports 'english' or 'en'; normalise to the 2-letter code."""
    if not name:
        return None
    n = name.strip().lower()
    if len(n) == 2:
        return n
    return next((k for k, v in LANG_NAMES.items() if v.lower() == n), n[:2])


def _gc() -> None:
    now = time.time()
    for k in [k for k, s in _streams.items() if now - s["seen"] > STREAM_TTL]:
        _streams.pop(k, None)


def stream(stream_id: str | None, translate_to: str | None) -> dict:
    _gc()
    if stream_id and stream_id in _streams:
        s = _streams[stream_id]
        s["translate_to"] = translate_to
        return s
    sid = stream_id or uuid.uuid4().hex[:16]
    _streams[sid] = {"id": sid, "buf": np.zeros(0, dtype=np.int16), "lines": [], "lang": None, "partial": "",
                     "translate_to": translate_to, "seen": time.time(), "lock": asyncio.Lock()}
    return _streams[sid]


def stop(stream_id: str) -> dict | None:
    return _streams.pop(stream_id, None)


async def transcribe(pcm: np.ndarray, language: str | None = None) -> dict:
    r = await http.client().post(get_settings().embed_url + "/asr",
                                 json={"pcm16": base64.b64encode(pcm.astype("<i2").tobytes()).decode(), "language": language},
                                 timeout=30)
    r.raise_for_status()
    return r.json()


async def translate(text: str, src: str | None, dst: str) -> str | None:
    if not text or not await local_llm.available():
        return None
    msg, _ = await local_llm.chat([{"role": "user", "content":
        f"Translate this spoken {LANG_NAMES.get(src or '', 'foreign-language')} sentence into natural "
        f"{LANG_NAMES.get(dst, dst)}. Reply with only the translation.\n\n{text}"}], max_tokens=200, timeout=20)
    out = (msg.get("content") or "").strip().strip('"')
    return out or None


def _tail_rms(pcm: np.ndarray) -> float:
    tail = pcm[-int(PAUSE_S * RATE):].astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(tail ** 2))) if tail.size else 0.0


async def feed(s: dict, chunk: bytes, *, final: bool = False) -> dict:
    """Add one chunk; returns {"partial", "committed": [new lines]}."""
    s["seen"] = time.time()
    if chunk:
        s["buf"] = np.concatenate([s["buf"], np.frombuffer(chunk, dtype="<i2")])
    committed = []
    if s["buf"].size < RATE * 0.3 and not final:
        return {"partial": s["partial"], "committed": committed}
    # Lock the language once known so short phrases don't flip between languages.
    try:
        r = await transcribe(s["buf"], s["lang"])
    except (httpx.HTTPError, ValueError) as e:
        log.warning("asr failed: %s", e)
        return {"partial": s["partial"], "committed": committed, "error": "speech model unavailable"}
    text = (r.get("text") or "").strip()
    if r.get("language") and not s["lang"] and text:
        s["lang"] = lang_code(r["language"])
    paused = _tail_rms(s["buf"]) < PAUSE_RMS
    if text and (final or paused or s["buf"].size >= MAX_BUFFER_S * RATE):
        line = {"text": text, "lang": s["lang"], "translation": None, "at": time.time()}
        dst = s["translate_to"]
        if dst and s["lang"] and s["lang"] != dst:
            try:
                line["translation"] = await translate(text, s["lang"], dst)
            except Exception as e:  # captions keep flowing even if translation hiccups
                log.warning("translate failed: %s", e)
        s["lines"] = (s["lines"] + [line])[-KEEP_LINES:]
        committed.append(line)
        s["buf"] = np.zeros(0, dtype=np.int16)
        text = ""
    elif not text and s["buf"].size >= MAX_BUFFER_S * RATE:
        s["buf"] = s["buf"][-int(RATE * 1.0):]  # long silence: drop it
    s["partial"] = text
    return {"partial": text, "committed": committed}


def tail(text: str, n: int) -> str:
    """The last ~n characters of text, starting at a word boundary (captions read from the newest words back)."""
    text = " ".join(text.split())
    if len(text) <= n:
        return text
    cut = text[-n:]
    return "…" + cut[cut.find(" ") + 1:] if " " in cut else "…" + cut


def card(s: dict) -> dict:
    """Rolling captions for the HUD, sized for a glance (about 3 display lines at 30 px): the end of the last finished
    line and the words being spoken now. Large, no bullets, no headline."""
    dst = s["translate_to"]
    src = s["lang"]
    shown = []
    if s["lines"]:
        last = s["lines"][-1]
        shown.append(tail(last["translation"] or last["text"], 70 if s["partial"] else 110))
    if s["partial"]:
        shown.append(tail(s["partial"], 60) + " …")
    kicker = "CAPTIONS" + (f" · {src.upper()}→{dst.upper()}" if dst and src and src != dst else f" · {src.upper()}" if src else "")
    return {"layout": "captions", "headline": "", "subhead": None, "lines": shown or ["Listening…"],
            "verdict": None, "accent": "teal", "footer": "double pinch to stop", "kicker": kicker, "icon": "captions"}
