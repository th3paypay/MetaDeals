"""Claude chat on the glasses (Claude mode): a continuous conversation with Opus through the Claude CLI on the
wearer's own subscription (no API key), with photos at any point and memory.

Memory, kept on the Spark: every turn is stored (ChatTurn); each new message sends the conversation so far, the most
recent photos (inline, labelled), what Claude said about older photos, and the wearer's saved Scout memories. A
conversation ends on "new chat" or after IDLE_HOURS without a message.
"""

import logging
from datetime import datetime, timedelta, timezone

from ..config import get_settings
from . import claude_cli, glance

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
EFFORT = "medium"
TOOLS = ["WebSearch", "WebFetch"]
IDLE_HOURS = 6
HISTORY_TURNS = 30  # earlier turns go in as text; plenty for a talk, bounded for latency
RECENT_PHOTOS = 3  # the newest photos go in as images; older ones by Claude's own note about them

SYSTEM = """You are Claude, in a continuous voice conversation with Alex through his Meta Ray-Ban Display glasses
(the CardScout app). He speaks; your reply is read aloud in his ear and summarised on a tiny display. He is a thrift
and trading-card reseller, but this mode is for anything: deep questions, planning, advice, explanations, ideas.

Be genuinely smart: think it through, use web search for anything current or factual you're not sure of, be direct,
give a real opinion when asked. Remember the conversation so far and earlier photos.

Reply as JSON:
- headline: the answer in at most 6 words (shown big on the glasses).
- lines: up to 2 short fragments (max 26 characters each) worth seeing at a glance; often empty.
- spoken: what is read aloud: natural, conversational, complete enough to be useful, usually 2-6 sentences
  (longer only if he asked for depth). No markdown, no lists read as lists, no URLs.
- full: the complete answer for his phone, markdown allowed (sources as links when you searched).
- photo_note: if this message has a photo, one sentence on what is in it (kept as memory of the photo), else "".
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "lines": {"type": "array", "items": {"type": "string"}},
        "spoken": {"type": "string"},
        "full": {"type": "string"},
        "photo_note": {"type": "string"},
    },
    "required": ["headline", "lines", "spoken", "full", "photo_note"],
    "additionalProperties": False,
}

NEW_CHAT = ("new chat", "start over", "new conversation", "fresh start", "reset the chat", "forget this conversation")


def wants_new_chat(text: str) -> bool:
    t = (text or "").lower()
    return any(p in t for p in NEW_CHAT)


def stale(last_at: datetime | None, now: datetime | None = None) -> bool:
    if last_at is None:
        return True
    now = now or datetime.now(timezone.utc)
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    return now - last_at > timedelta(hours=IDLE_HOURS)


def build_prompt(history: list[dict], text: str, photos_inline: int, memories: list[str]) -> str:
    """history: earlier turns oldest first, each {"text", "reply", "photo_label", "photo_note"}."""
    lines = []
    if memories:
        lines.append("Things Alex asked Scout to remember (newest first):")
        lines += [f"- {m}" for m in memories[:20]]
        lines.append("")
    if history:
        lines.append("Our conversation so far:")
        for h in history:
            said = h.get("text") or ""
            if h.get("photo_label"):
                note = f" ({h['photo_note']})" if h.get("photo_note") else ""
                said = f"[{h['photo_label']}{note}] {said}".strip()
            lines.append(f"Alex: {said or '(photo only)'}")
            if h.get("reply"):
                lines.append(f"You: {h['reply']}")
        lines.append("")
    if photos_inline:
        lines.append(f"The {photos_inline} image(s) attached are the most recent photos, in order; the last one is "
                     "from this message if it has one.")
    lines.append(f"Alex now says: {text or '(no words: look at the new photo and tell me what matters)'}")
    return "\n".join(lines)


def pages(r: dict) -> list[dict]:
    """The reply on the glasses: one big headline card (spoken in full); the full text stays on the phone."""
    p = glance.page("Claude", r.get("headline") or "Here's my take", icon="brain", accent="teal",
                    lines=[glance._fit(x, glance.LINE) for x in (r.get("lines") or [])[:2] if x and x.strip()])
    return [p]


def thinking_page() -> dict:
    return {**glance.page("Claude", "Thinking", icon="brain", accent="teal", layout="progress"), "headline": "Thinking"}


async def ask(prompt: str, photos: list[bytes]) -> dict:
    r = await claude_cli.run(prompt, images=photos, schema=SCHEMA, model=MODEL, effort=EFFORT, system=SYSTEM, tools=TOOLS,
                             timeout=240)
    out = r["structured"] or {}
    out["model"] = r.get("model")
    out["secs"] = r.get("secs")
    return out
