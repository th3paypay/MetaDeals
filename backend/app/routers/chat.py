"""Claude chat on the glasses: POST a message (words and/or a photo), poll for the reply."""

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db, sessionmaker
from ..models import ChatTurn, Memory, _uuid
from ..security import Principal, require_device
from ..services import chat, claude_cli
from ..services.pipeline import image_dir, prepare_image

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["chat"])
_bg: set = set()


def _out(t: ChatTurn) -> dict:
    r = t.result or {}
    done = t.status != "pending"
    pages = chat.pages(r) if t.status == "done" else [chat.thinking_page()] if not done else \
        [{**chat.pages({"headline": "Claude didn't answer", "lines": ["Try again"]})[0], "accent": "amber"}]
    return {"id": t.id, "conversation_id": t.conversation_id, "kind": "chat", "pending": not done, "status": t.status,
            "spoken": r.get("spoken") or ("" if done else None), "full": r.get("full"), "display": pages[0],
            "display_pages": pages, "glance_pages": pages, "secs": t.secs}


@router.post("/chat")
async def send(text: str = Form(""), image: UploadFile | None = File(None), new: bool = Form(False),
               who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    if not claude_cli.available():
        raise HTTPException(503, "Claude CLI not set up on the Spark")
    raw = await image.read() if image is not None else b""
    if not text.strip() and not raw:
        raise HTTPException(422, "Say something or send a photo")
    last = (await db.execute(select(ChatTurn).where(ChatTurn.token_id == who.token_id)
                             .order_by(ChatTurn.created_at.desc()).limit(1))).scalar_one_or_none()
    fresh = new or chat.wants_new_chat(text) or not last or chat.stale(last.created_at)
    tid = _uuid()
    # a new conversation is named by its first turn
    turn = ChatTurn(id=tid, token_id=who.token_id, text=text.strip()[:4000], status="pending",
                    conversation_id=tid if fresh else last.conversation_id)
    db.add(turn)
    await db.flush()
    if fresh and not raw and chat.wants_new_chat(text) and len(text.split()) <= 4:
        # just "new chat": acknowledge without a Claude call
        turn.status, turn.secs = "done", 0.0
        turn.result = {"headline": "New chat", "lines": ["Go ahead"], "spoken": "Fresh start. What's on your mind?",
                       "full": "Started a new conversation.", "photo_note": ""}
        await db.commit()
        return _out(turn)
    if raw:
        path = image_dir() / f"chat_{turn.id}.jpg"
        path.write_bytes(prepare_image(raw))
        turn.image_path = str(path)
    await db.commit()
    task = asyncio.create_task(_answer(turn.id))
    _bg.add(task)
    task.add_done_callback(_bg.discard)
    return _out(turn)


async def _answer(turn_id: str) -> None:
    async with sessionmaker()() as db:
        turn = await db.get(ChatTurn, turn_id)
        if not turn:
            return
        rows = list((await db.execute(select(ChatTurn).where(ChatTurn.conversation_id == turn.conversation_id,
                                                             ChatTurn.created_at < turn.created_at)
                                      .order_by(ChatTurn.created_at.desc()).limit(chat.HISTORY_TURNS))).scalars())[::-1]
        with_photo = [t for t in rows if t.image_path] + ([turn] if turn.image_path else [])
        inline = with_photo[-chat.RECENT_PHOTOS:]
        photos = []
        for t in inline:
            try:
                photos.append(Path(t.image_path).read_bytes())
            except OSError:
                pass
        labels = {t.id: f"photo {i + 1}" for i, t in enumerate(with_photo)}
        history = [{"text": t.text, "reply": (t.result or {}).get("spoken"), "photo_label": labels.get(t.id),
                    "photo_note": (t.result or {}).get("photo_note")} for t in rows if t.status == "done"]
        mems = [m.text for m in (await db.execute(select(Memory).order_by(Memory.created_at.desc()).limit(20))).scalars()]
        prompt = chat.build_prompt(history, turn.text, len(photos), mems)
        try:
            turn.result = await chat.ask(prompt, photos)
            turn.status = "done"
            turn.secs = turn.result.get("secs")
        except Exception as e:
            log.warning("claude chat failed: %s", e)
            turn.status = "failed"
            turn.result = {"error": str(e)[:300]}
        await db.commit()


@router.get("/chat/{turn_id}")
async def get_turn(turn_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    t = await db.get(ChatTurn, turn_id)
    if not t:
        raise HTTPException(404, "Unknown chat turn")
    return _out(t)


@router.get("/chat")
async def conversation(who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    """The current conversation, oldest first (for the phone)."""
    last = (await db.execute(select(ChatTurn).where(ChatTurn.token_id == who.token_id)
                             .order_by(ChatTurn.created_at.desc()).limit(1))).scalar_one_or_none()
    if not last:
        return {"conversation_id": None, "turns": []}
    rows = (await db.execute(select(ChatTurn).where(ChatTurn.conversation_id == last.conversation_id)
                             .order_by(ChatTurn.created_at))).scalars()
    return {"conversation_id": last.conversation_id,
            "turns": [{"id": t.id, "text": t.text, "photo": bool(t.image_path), "status": t.status,
                       "reply": (t.result or {}).get("full") or (t.result or {}).get("spoken"),
                       "at": t.created_at.isoformat() if t.created_at else None} for t in rows]}
