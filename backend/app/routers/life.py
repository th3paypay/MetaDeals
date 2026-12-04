"""Everyday mode: ask Scout anything, with or without a photo; personal memory."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import base64
import binascii

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import get_db, sessionmaker
from ..models import LifeTurn, Memory
from ..security import Principal, require_device
from ..services import barcode, captions, claude_cli, ebay, glance, life, local_llm, pipeline
from ..services.pipeline import image_dir, prepare_image
from . import items as items_router

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["life"])
MAX_IMAGE_BYTES = 15 * 1024 * 1024
REUSE_PHOTO_FOR = timedelta(minutes=3)
CONTEXT_FOR = timedelta(minutes=15)
_bg: set = set()


@router.post("/life")
async def ask(text: str = Form(""), image: UploadFile | None = File(None), session_id: str | None = Form(None),
              source: str = Form("simulator"), claude: bool = Form(True), who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    """Ask anything. With a photo: about what you're looking at. Without: a plain question, or a follow-up about the
    last photo ("how old is it?"). Local model first; Claude only when it helps."""
    photo = None
    if image is not None:
        raw = await image.read()
        if raw:
            if len(raw) > MAX_IMAGE_BYTES:
                raise HTTPException(422, "Send one image up to 15 MB")
            photo = prepare_image(raw)
    if not text.strip() and photo is None:
        raise HTTPException(422, "Say something or send a photo")
    return await handle(db, who, text[:1000], photo, session_id, source, allow_claude=claude)


async def handle(db: AsyncSession, who: Principal, text: str, photo: bytes | None, session_id: str | None,
                 source: str = "glasses", *, allow_claude: bool = True) -> dict:
    r = life.route(text, photo is not None)
    skill = r["skill"]
    turns = await _recent(db, who, session_id)
    image, image_from = photo, None
    if image is None and turns and life.wants_photo(text, skill):
        last = next((t for t in turns if t.image_path), None)
        if last and datetime.now(timezone.utc) - last.created_at < REUSE_PHOTO_FOR and Path(last.image_path).is_file():
            image, image_from = Path(last.image_path).read_bytes(), last.id
    if skill == "look" and image is None and not life.REFER_RE.search(text.lower()):
        skill = "ask"  # "what's the capital of Peru" needs no photo

    if life.PRICE_IT_RE.search(text.lower()):
        looked = next((t for t in turns if t.id == image_from), None)
        subject = ((looked.result or {}).get("subject") if looked else None) or "other"
        return await _price_it(db, who, image, session_id, source, subject)

    turn = LifeTurn(session_id=session_id, token_id=who.token_id, skill=skill, query=text, status="done")
    db.add(turn)
    await db.flush()
    if photo is not None:
        path = image_dir() / f"life_{turn.id}.jpg"
        path.write_bytes(photo)
        turn.image_path = str(path)
    elif image_from:
        turn.image_path = next(t.image_path for t in turns if t.id == image_from)
    history = [{"query": t.query, "answer": " — ".join(x for x in (((t.result or {}).get("display") or {}).get("headline"),
                                                                    (t.result or {}).get("spoken")) if x)}
               for t in reversed(turns)]
    out: dict = {}
    memory = None
    try:
        if skill == "remember":
            note = life.memory_text(text)
            cap = await life.caption(image) if image else None
            memory = Memory(text=note, caption=cap, image_path=turn.image_path, token_id=who.token_id)
            db.add(memory)
            await db.flush()
            out = {"pages": life.remembered_pages(note, cap), "spoken": "Got it, I'll remember that.", "source": "memory",
                   "raw": None, "escalate": None, "secs": 0.0}
        elif skill == "recall":
            rows = (await db.execute(select(Memory).order_by(Memory.created_at.desc()).limit(200))).scalars()
            mems = [{"id": m.id, "text": m.text, "caption": m.caption, "created_at": m.created_at, "image": bool(m.image_path)}
                    for m in rows]
            out = await life.recall(text, mems)
        else:
            facts = life.barcode_facts(await barcode.identify(image)) if image is not None and skill in ("look", "read", "food", "ask") else ""
            p = life.plan(skill, r["deep"], r["fresh"])
            if p["first"] == "claude" and allow_claude and claude_cli.available() and get_settings().progressive_results:
                # Claude (often with web search) takes 10-20 s: show a thinking card now, answer when it lands
                out = {"pages": [life.thinking_card(skill, p["web"])], "spoken": "", "source": None, "raw": None,
                       "escalate": {"model": p["model"], "web": p["web"], "fallback_local": True}, "secs": 0.0}
            else:
                try:
                    out = await life.answer(skill, text, image, history, deep=r["deep"], fresh=r["fresh"],
                                            allow_claude=allow_claude, facts=facts)
                except Exception as e:  # Claude-first answers fall back to the Spark
                    log.warning("life answer failed (%s); retrying local only", e)
                    out = await life.answer(skill, text, image, history, allow_claude=False)
    except Exception as e:
        log.exception("life failed")
        out = {"pages": life.failed_pages(skill, str(e)[:90]), "spoken": "Sorry, that didn't work.", "source": None,
               "raw": None, "escalate": None, "secs": 0.0}
        turn.status = "failed"

    pending = bool(out.get("escalate"))
    if pending and not get_settings().progressive_results:
        try:
            out = await life.improve(skill, text, image, history, out["escalate"])
        except Exception as e:
            log.warning("Claude second opinion failed: %s", e)
        pending = False
    pages = out["pages"]
    if pending:
        if not out["escalate"].get("fallback_local"):  # a Spark answer is showing; Claude may improve it
            pages[0]["footer"] = (pages[0].get("footer") + " · " if pages[0].get("footer") else "") + "checking with Claude…"
        turn.status = "pending"
    result = _payload(turn, skill, out, pages, pending)
    if memory is not None:
        result["memory"] = {"id": memory.id, "text": memory.text, "caption": memory.caption}
    if out.get("memory_ids"):
        result["memory_ids"] = out["memory_ids"]
        first = await db.get(Memory, out["memory_ids"][0])
        if first and first.image_path:
            result["image_url"] = f"/api/v1/memories/{first.id}/image"
    turn.source = out.get("source")
    turn.secs = out.get("secs")
    turn.result = result
    await db.commit()
    if pending:
        task = asyncio.create_task(_improve_later(turn.id, skill, text, image, history, out["escalate"]))
        _bg.add(task)
        task.add_done_callback(_bg.discard)
    return result


def _payload(turn: LifeTurn, skill: str, out: dict, pages: list[dict], pending: bool) -> dict:
    return {"id": turn.id, "kind": "life", "skill": skill, "status": turn.status, "pending": pending,
            "source": out.get("source"), "spoken": out.get("spoken") or "", "display": pages[0], "display_pages": pages,
            "glance_pages": glance.life(pages),
            "image_url": f"/api/v1/life/{turn.id}/image" if turn.image_path else None, "secs": out.get("secs"),
            "subject": (out.get("raw") or {}).get("subject"),
            "created_at": (turn.created_at or datetime.now(timezone.utc)).isoformat()}


async def _improve_later(turn_id: str, skill: str, text: str, image: bytes | None, history: list[dict], esc: dict) -> None:
    async with sessionmaker()() as db:
        turn = await db.get(LifeTurn, turn_id)
        if not turn:
            return
        try:
            out = await life.improve(skill, text, image, history, esc)
            result = {**_payload(turn, skill, out, out["pages"], False), "replaced_local": not esc.get("fallback_local")}
            turn.source, turn.secs = out["source"], out["secs"]
        except Exception as e:
            log.warning("Claude answer failed: %s", e)
            result = dict(turn.result or {})
            if esc.get("fallback_local"):  # nothing useful is showing yet: answer on the Spark instead
                try:
                    out = await life.answer(skill, text, image, history, allow_claude=False)
                    result = _payload(turn, skill, out, out["pages"], False)
                    turn.source, turn.secs = out["source"], out["secs"]
                except Exception as e2:
                    log.warning("Spark fallback failed: %s", e2)
                    pages = life.failed_pages(skill, "Claude and the Spark both failed")
                    result = {**result, "display": pages[0], "display_pages": pages, "glance_pages": glance.life(pages)}
            pages = result.get("display_pages") or []
            if pages:
                pages[0]["footer"] = (pages[0].get("footer") or "").replace("checking with Claude…", "Spark answer").strip(" ·")
                result["display"] = pages[0]
                result["glance_pages"] = glance.life(pages)
            result["pending"] = False
        turn.status = "done"
        result["status"] = "done"
        turn.result = result
        await db.commit()


async def _price_it(db: AsyncSession, who: Principal, image: bytes | None, session_id: str | None, source: str,
                    subject: str = "other") -> dict:
    """Bridge to the deal scanner: the value of whatever was just looked at. A trading card goes through the card
    pipeline (catalog + TCGplayer prices), a binder page or table through the multi-card scan, anything else through
    the item scanner (eBay comps), so Alex never has to switch modes just to price something."""
    if image is None:
        pages = life.no_photo_pages("look")
        return {"kind": "life", "skill": "look", "status": "done", "pending": False, "display": pages[0], "display_pages": pages,
                "glance_pages": glance.life(pages), "spoken": "Snap a photo first, then say price it."}
    if not await local_llm.available() or not ebay.configured():
        pages = life.failed_pages("look", "Price check needs the Spark model and eBay keys")
        return {"kind": "life", "skill": "look", "status": "failed", "pending": False, "display": pages[0], "display_pages": pages,
                "glance_pages": glance.life(pages), "spoken": "I can't price things right now."}
    if subject == "trading_card":
        return {**await pipeline.run_scan(db, image=image, session_id=session_id, token_id=who.token_id, source=source[:20]),
                "kind": "single"}
    if subject == "many_cards":
        from ..services import multi
        return await multi.run_multi(db, image=image, token_id=who.token_id, session_id=session_id, source=source[:20])
    return await items_router.run_item_scan(db, image, session_id=session_id, token_id=who.token_id, source=source)


async def _recent(db: AsyncSession, who: Principal, session_id: str | None) -> list[LifeTurn]:
    since = datetime.now(timezone.utc) - CONTEXT_FOR
    q = select(LifeTurn).where(LifeTurn.created_at >= since).order_by(LifeTurn.created_at.desc()).limit(4)
    q = q.where(LifeTurn.session_id == session_id) if session_id else q.where(LifeTurn.token_id == who.token_id)
    return list((await db.execute(q)).scalars())


@router.get("/life/{turn_id}")
async def get_turn(turn_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    t = await db.get(LifeTurn, turn_id)
    if not t or not t.result:
        raise HTTPException(404, "No such answer")
    return t.result


@router.get("/life")
async def list_turns(limit: int = 20, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(LifeTurn).order_by(LifeTurn.created_at.desc()).limit(min(limit, 100)))).scalars()
    return [{"id": t.id, "skill": t.skill, "query": t.query, "headline": ((t.result or {}).get("display") or {}).get("headline"),
             "source": t.source, "created_at": t.created_at.isoformat()} for t in rows]


@router.get("/life/{turn_id}/image")
async def turn_image(turn_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    t = await db.get(LifeTurn, turn_id)
    if not t or not t.image_path or not Path(t.image_path).is_file():
        raise HTTPException(404, "No photo")
    return FileResponse(t.image_path, media_type="image/jpeg")


@router.get("/memories")
async def list_memories(who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Memory).order_by(Memory.created_at.desc()).limit(500))).scalars()
    return [{"id": m.id, "text": m.text, "caption": m.caption, "created_at": m.created_at.isoformat(),
             "image_url": f"/api/v1/memories/{m.id}/image" if m.image_path else None} for m in rows]


@router.delete("/memories/{memory_id}")
async def forget(memory_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    m = await db.get(Memory, memory_id)
    if not m:
        raise HTTPException(404, "No such memory")
    await db.delete(m)
    await db.commit()
    return {"deleted": memory_id}


@router.get("/memories/{memory_id}/image")
async def memory_image(memory_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    m = await db.get(Memory, memory_id)
    if not m or not m.image_path or not Path(m.image_path).is_file():
        raise HTTPException(404, "No photo")
    return FileResponse(m.image_path, media_type="image/jpeg")


class CaptionChunk(BaseModel):
    stream_id: str | None = None
    pcm16: str = ""  # base64 16-bit little-endian mono PCM, 16 kHz, ~1 s per chunk
    translate_to: str | None = "en"  # translate other languages into this; None = captions only
    final: bool = False  # last chunk: commit whatever is left


@router.post("/captions")
async def caption_chunk(body: CaptionChunk, who: Principal = Depends(require_device)):
    """Live captions: send audio chunks in order with the returned stream_id; show `display` on the glasses."""
    try:
        chunk = base64.b64decode(body.pcm16, validate=True) if body.pcm16 else b""
    except (binascii.Error, ValueError):
        raise HTTPException(422, "pcm16 must be base64")
    if len(chunk) > 16000 * 2 * 10:
        raise HTTPException(422, "Send at most 10 s of audio per chunk")
    s = captions.stream(body.stream_id, (body.translate_to or "").lower()[:2] or None)
    async with s["lock"]:
        out = await captions.feed(s, chunk, final=body.final)
    return {"stream_id": s["id"], "language": s["lang"], "partial": out["partial"], "committed": out["committed"],
            "lines": s["lines"][-6:], "display": captions.card(s), "error": out.get("error")}


@router.post("/captions/{stream_id}/stop")
async def caption_stop(stream_id: str, who: Principal = Depends(require_device)):
    s = captions.stop(stream_id)
    lines = (s or {}).get("lines", [])
    return {"stream_id": stream_id, "lines": lines,
            "display": life.card("ask", "Captions off", [f"{len(lines)} lines captured"] if lines else ["Nothing heard"], None)}
