"""Everyday mode ("Scout"): ask anything about what you're looking at, or about nothing at all.

The local model on the Spark answers first (free, private, ~1-3 s). Claude, through the subscription CLI, is used
only when it helps: the question needs fresh facts from the web, the local answer is unsure, or Alex says "think hard".
Every answer is a glance card: the answer itself as the headline, detail one swipe away.

Hard rules: people are never identified from their face; arithmetic (tips, splits) is done in Python, never by a
model; nothing is invented to fill a card ("not sure" is a valid answer).
"""

import logging
import re
import textwrap
import time
from datetime import datetime, timedelta, timezone

from . import claude_cli, local_llm

log = logging.getLogger(__name__)

# skill -> how it looks on the HUD
SKILLS: dict[str, dict] = {
    "look": {"label": "Look", "icon": "eye", "accent": "violet"},
    "read": {"label": "Read", "icon": "text", "accent": "violet"},
    "translate": {"label": "Translate", "icon": "globe", "accent": "violet"},
    "ask": {"label": "Ask", "icon": "spark", "accent": "violet"},
    "steps": {"label": "Steps", "icon": "list", "accent": "violet"},
    "split": {"label": "Split", "icon": "calc", "accent": "green"},
    "food": {"label": "Food", "icon": "leaf", "accent": "green"},
    "remember": {"label": "Remember", "icon": "bookmark", "accent": "teal"},
    "recall": {"label": "Recall", "icon": "bookmark", "accent": "teal"},
    "people": {"label": "Privacy", "icon": "shield", "accent": "amber"},
}
SOURCE_LABEL = {"spark": "SPARK", "claude": "CLAUDE", "claude+web": "CLAUDE · WEB", "math": "SPARK", "memory": "SPARK"}

_RULES: list[tuple[str, re.Pattern]] = [(k, re.compile(p)) for k, p in [
    ("people", r"\bwho(?:'s| is| are) (?:this|that|he|she|they|these|those|the (?:guy|man|woman|person|girl|boy|lady|kid))\b"
               r"|\b(?:recogni[sz]e|identify|name) (?:this |that |the )?(?:person|face|guy|woman|man|people)\b"),
    ("remember", r"^(?:hey scout,?\s*)?(?:remember|make a note|note that|note:|save (?:this|that)|don'?t let me forget)\b"),
    ("recall", r"\b(?:where did i|where'?d i|what did i (?:say|save|note|park)|when did i|did i (?:say|note|save)|do you remember"
               r"|what was (?:the|my)|remind me (?:what|where)|what do you remember)\b"),
    ("split", r"\b(?:split|tip|per person|each owe|divide (?:the|this|it))\b"),
    ("translate", r"\btranslat|\bin english\b|\bwhat (?:does|is) (?:this|that|it) (?:say )?in \w+"),
    ("food", r"\b(?:calories|protein|carbs|macros|nutrition|how healthy|is (?:this|it) healthy)\b"),
    ("steps", r"\b(?:how do (?:i|you)|how to|how can i|walk me through|step by step|steps to|teach me)\b"),
    ("read", r"\b(?:read (?:this|that|it|me)|what does (?:this|that|it) say|summari[sz]e|tl;?dr"
             r"|explain (?:this|the) (?:letter|document|bill|label|sign|menu|form|contract))\b"),
    ("look", r"\b(?:what(?:'s| is| are) (?:this|that|these|those)|what am i looking at|identify|tell me about (?:this|that)"
             r"|what kind of|what breed|what plant|what species|what model|how old is (?:this|that))\b"),
]]
DEEP_RE = re.compile(r"\b(?:think hard|think harder|ask claude|deep dive|in depth|go deeper|really think)\b")
# Clear signs a question needs live facts. Casual time words ("how are you today?") are not enough on their own; the
# local model still escalates by itself (needs_web) when it lacks current information.
FRESH_RE = re.compile(r"\b(?:latest|news|scores?|weather|forecast|open (?:now|today|late|tomorrow)|stock price|"
                      r"who won|what time does|happening (?:today|tonight|this)|schedule|hours)\b")
REFER_RE = re.compile(r"\b(?:this|that|these|those|it|its|they|them|here)\b")
PRICE_IT_RE = re.compile(r"\b(?:price (?:it|this|that)|what'?s (?:it|this|that) worth|how much is (?:it|this|that) worth"
                         r"|is (?:this|that|it) a good deal|resale|flip (?:it|this)|could i sell (?:it|this))\b")
NEEDS_IMAGE = {"look", "read", "food"}
# Card budget. Meta Ray-Ban Display: right lens only, ~14 x 14 deg at 42 px/deg, a glance below-right of centre; black
# is transparent. Text should be >= 0.6 deg (Google Glimmer), i.e. ~30 px body on the 600x600 display, which fits about
# 34 characters per line. So a card is a headline plus at most 2 bullets of <= 2 lines each (one idea per card,
# essential info first). Detail goes on the next card (swipe), never into smaller text.
WIDTH = 34  # characters per line for pre-wrapped text (deals cards)
ITEM = 40  # one bullet: fits one or two lines of big glance type
FACT = 100
PER_CARD = 2  # bullets per card


def route(text: str, has_image: bool) -> dict:
    t = (text or "").lower().strip()
    skill = next((k for k, pat in _RULES if pat.search(t)), None)
    if skill is None:
        # One pinch sends a photo with every question, so a question that isn't about it ("capital of Peru?") is an ask
        skill = "look" if has_image and (not t or REFER_RE.search(t)) else "ask"
    return {"skill": skill, "deep": bool(DEEP_RE.search(t)), "fresh": bool(FRESH_RE.search(t))}


def wants_photo(text: str, skill: str) -> bool:
    """Should a follow-up without a new photo reuse the last one? ("how old is it?" right after "what's this?")"""
    return skill in NEEDS_IMAGE or skill in ("translate", "split", "steps") or bool(REFER_RE.search((text or "").lower()))


# ---------------------------------------------------------------------------------------------------------------
# Prompts and schemas

SYSTEM = (
    "You are Scout, a sharp, warm, slightly playful assistant living in Alex's smart glasses. Answers appear in big "
    "type on a tiny heads-up display, read in a glance, and are also read aloud, so lead with the answer and keep "
    "every word on screen earning its place.\n"
    "- headline: THE ANSWER itself in 1-4 words, under 24 characters (never restate the question). Name the thing "
    "plainly: \"Monstera plant\", \"About $40\", \"Yes, until 9 pm\".\n"
    "- detail: up to 4 bullets of 2-5 words each (max 24 characters), as glanceable fragments with no final period, "
    "that ADD to the headline, never repeat it: the most useful specifics first (numbers, what to do, what to know). "
    "Good: \"Water every 1-2 weeks\", \"Toxic to cats and dogs\". Bad: \"This plant should be watered weekly.\"\n"
    "- spoken: what the glasses read aloud while the card shows only the headline: 2-4 short, natural sentences "
    "(under 50 words) that give the answer and then the most useful details (the same facts as detail, said "
    "conversationally), like a knowledgeable friend in your ear. Don't read the bullets as a list.\n"
    "- Steps: at most 8, each one short sentence under 100 characters.\n"
    "- fact: one surprising fun fact about the subject in under 80 characters (one short sentence): a well-documented fact you would find "
    "in an encyclopedia, stated plainly. If you are not certain it is true and makes sense, use an empty string.\n"
    "- Never invent facts, prices, dates, hours or scores. If the answer depends on current or local information you "
    "do not have, say what you know and set needs_web true.\n"
    "- Never identify a real person from their face or body. You may read visible text such as a name tag.\n"
    "- resale: true only if the main subject is a collectible or product someone might resell on eBay.\n"
    "- subject: trading_card if the photo is mainly ONE trading card (Pokémon, sports, Magic...), many_cards for a "
    "binder page or a table of several cards, else other.\n"
    "- confidence: 0-1, how likely your headline is correct.")

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "detail": {"type": "array", "items": {"type": "string"}},
        "spoken": {"type": "string"},
        "fact": {"type": "string"},
        "confidence": {"type": "number"},
        "needs_web": {"type": "boolean"},
        "resale": {"type": "boolean"},
        "subject": {"type": "string", "enum": ["trading_card", "many_cards", "other"]},
    },
    "required": ["headline", "detail", "spoken", "fact", "confidence", "needs_web", "resale", "subject"],
    "additionalProperties": False,
}
STEPS_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "string"}},
        "spoken": {"type": "string"},
        "confidence": {"type": "number"},
        "needs_web": {"type": "boolean"},
    },
    "required": ["title", "steps", "spoken", "confidence", "needs_web"],
    "additionalProperties": False,
}
RECEIPT_SCHEMA = {
    "type": "object",
    "properties": {"subtotal": {"type": ["number", "null"]}, "tax": {"type": ["number", "null"]},
                   "total": {"type": ["number", "null"]}, "tip_included": {"type": "boolean"}, "currency": {"type": "string"}},
    "required": ["subtotal", "tax", "total", "tip_included", "currency"],
    "additionalProperties": False,
}
CAPTION_SCHEMA = {
    "type": "object",
    "properties": {"caption": {"type": "string"}},
    "required": ["caption"],
    "additionalProperties": False,
}
RECALL_SCHEMA = {
    "type": "object",
    "properties": {"found": {"type": "boolean"}, "headline": {"type": "string"}, "detail": {"type": "array", "items": {"type": "string"}},
                   "spoken": {"type": "string"}, "memory_ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["found", "headline", "detail", "spoken", "memory_ids"],
    "additionalProperties": False,
}

TASK = {
    "look": "Identify the main subject of the photo and answer the question about it. Be specific (species, breed, make "
            "and model, style, era, landmark name) when you can tell; say how sure you are.",
    "read": "Read the text in the photo and answer. If it is long, summarize what matters: what it is, what it asks of "
            "Alex, deadlines and amounts. Quote numbers exactly.",
    "translate": "Translate the text (in the photo, or in the request) into English, unless another language is asked "
                 "for. headline: the translation (shortened if long); detail: the rest of the translation, then the "
                 "source language.",
    "food": "Estimate nutrition for the food shown or named. Give ranges, e.g. '450-600 kcal', protein/carbs/fat in "
            "grams, and say it is an estimate. Be practical, not preachy.",
    "ask": "Answer the question.",
}


def _context(history: list[dict]) -> str:
    if not history:
        return ""
    lines = [f"- Q: {h['query'][:160]} | A: {h['answer'][:200]}" for h in history[-3:]]
    return "Recent conversation (for follow-ups like 'it' or 'how old'):\n" + "\n".join(lines) + "\n\n"


def _prompt(skill: str, text: str, history: list[dict], has_image: bool, facts: str = "") -> str:
    q = text.strip() or ("What is this?" if has_image else "")
    now = datetime.now().strftime("%A %B %-d %Y, %-I:%M %p")
    return (f"{_context(history)}Task: {TASK.get(skill, TASK['ask'])}\nLocal time: {now}. Alex is in Springfield, IL.\n{facts}"
            f"{'A photo from the glasses camera is attached. ' if has_image else ''}Alex asks: \"{q}\"")


# ---------------------------------------------------------------------------------------------------------------
# Models

async def _local(prompt: str, image: bytes | None, schema: dict, max_tokens: int = 600) -> dict:
    content: list[dict] = [{"type": "text", "text": prompt}]
    if image:
        content.insert(0, local_llm._image_part(image))
    msg, _ = await local_llm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}],
                                  schema=schema, max_tokens=max_tokens, timeout=60)
    return local_llm.parse_json(msg.get("content") or "")


async def _claude(prompt: str, image: bytes | None, schema: dict, *, model: str, web: bool) -> dict:
    extra = ("\nUse web search for anything current, local or that you are not sure of; cite nothing, just answer."
             if web else "")
    out = await claude_cli.run(prompt + extra, image=image, schema=schema, model=model, system=SYSTEM,
                               tools=["WebSearch", "WebFetch"] if web else None, timeout=120)
    return out["structured"]


def plan(skill: str, deep: bool, fresh: bool) -> dict:
    """Who answers first. Local unless the question obviously needs the web or Alex asked for the big brain."""
    if deep:
        return {"first": "claude", "model": "sonnet", "web": True}
    if fresh and skill in ("ask", "look", "steps"):
        return {"first": "claude", "model": "haiku", "web": True}
    return {"first": "local"}


def should_escalate(ans: dict, skill: str) -> dict | None:
    """After a local answer: escalate when it is unsure or needs the web. Returns the Claude plan, or None."""
    if ans.get("needs_web"):
        return {"model": "haiku", "web": True}
    if float(ans.get("confidence") or 0) < 0.55 and skill in ("look", "read", "translate", "ask", "steps", "food"):
        return {"model": "sonnet", "web": False}
    return None


# ---------------------------------------------------------------------------------------------------------------
# Bill splitting: the model only reads the receipt; Python does the math.

WORD_NUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def parse_split(text: str) -> dict:
    t = (text or "").lower()
    people = None
    m = re.search(r"\b(\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)\s*(?:ways|people|of us|persons|friends)\b", t)
    if m:
        people = int(m.group(1)) if m.group(1).isdigit() else WORD_NUM[m.group(1)]
    elif re.search(r"\b(?:between us|the two of us|halves|in half)\b", t):
        people = 2
    tip = None
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*(?:%|percent)", t)
    if m:
        tip = float(m.group(1))
    elif re.search(r"\bno tip\b", t):
        tip = 0.0
    total = None
    m = re.search(r"\$\s*(\d{1,5}(?:\.\d{1,2})?)|\b(\d{1,5}\.\d{2})\b", t)
    if m:
        total = float(m.group(1) or m.group(2))
    return {"people": people, "tip_pct": tip, "amount": total}


def split_bill(subtotal: float | None, total: float, people: int | None, tip_pct: float | None, tip_included: bool = False) -> dict:
    """Tip on the pre-tax subtotal when the receipt shows one (the usual US etiquette), else on the total."""
    base = subtotal if subtotal and subtotal <= total else total
    pct = 0.0 if tip_included else (20.0 if tip_pct is None else tip_pct)
    tip = round(base * pct / 100, 2)
    grand = round(total + tip, 2)
    n = max(1, people or 1)
    each = round(grand / n + 0.004, 2)  # round up to the cent so the group never comes up short
    return {"base": round(base, 2), "tip_pct": pct, "tip": tip, "total": round(total, 2), "grand": grand, "people": n, "each": each}


# ---------------------------------------------------------------------------------------------------------------
# HUD

def wrap(text: str, max_lines: int = 5, width: int = WIDTH) -> list[str]:
    lines = textwrap.wrap(" ".join((text or "").split()), width=width) or [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: width - 1].rstrip() + "…"
    return lines


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def card(skill: str, headline: str, lines: list[str], source: str | None, *, subhead: str | None = None,
         footer: str | None = None, accent: str | None = None, layout: str = "message", width: int = ITEM) -> dict:
    """Life cards hold whole bullets (one idea each, up to ~2 display lines), not pre-wrapped 34-char lines."""
    meta = SKILLS.get(skill, SKILLS["ask"])
    kicker = meta["label"].upper() + (f" · {SOURCE_LABEL.get(source, source.upper())}" if source else "")
    return {"layout": layout, "headline": _clip(headline, 32), "subhead": _clip(subhead, 44) if subhead else None,
            "lines": [_clip(l, width) for l in lines if l and l.strip()][:3], "verdict": None, "accent": accent or meta["accent"],
            "footer": footer, "kicker": kicker, "icon": meta["icon"]}


def thinking_card(skill: str, web: bool) -> dict:
    # loading is a short static line (glasses guidance: no spinner-style motion)
    return card(skill, "Thinking…", ["Checking the web, 10-20 s" if web else "Asking Claude, 5-15 s"], "claude+web" if web else "claude")


def answer_pages(skill: str, ans: dict, source: str) -> list[dict]:
    head = ans.get("headline") or "Not sure"
    detail = [d for d in (ans.get("detail") or []) if d and d.strip() and d.strip().lower() != head.lower()]
    pages = [card(skill, head, detail[:PER_CARD] or [ans.get("spoken") or ""], source)]
    rest = detail[PER_CARD:PER_CARD * 2]
    fact = (ans.get("fact") or "").strip()
    if rest:
        pages.append(card(skill, head, rest, source, subhead="More"))
    if fact:
        pages.append(card(skill, "Fun fact", [fact], source, subhead=_clip(head, 44), width=FACT))
    if float(ans.get("confidence") or 1) < 0.55:
        pages[0]["subhead"] = "Not sure: say “think hard”"
    if ans.get("resale"):
        pages[0]["footer"] = "say “price it” for eBay value"
    return _number(pages)


def steps_pages(ans: dict, source: str) -> list[dict]:
    steps = [s for s in (ans.get("steps") or []) if s.strip()][:12]
    title = ans.get("title") or "Steps"
    if not steps:
        return _number([card("steps", "Not sure", [ans.get("spoken") or "Try asking another way"], source)])
    pages = [card("steps", title, [steps[0]], source, subhead=f"Step 1 of {len(steps)} · swipe for next", layout="step", width=120)]
    for i, s in enumerate(steps[1:], start=2):
        pages.append(card("steps", f"Step {i}", [s], source, subhead=_clip(title, 44), layout="step", width=120))
    pages[-1]["footer"] = "done · double pinch to close"
    return _number(pages)


def split_pages(m: dict, currency: str = "USD") -> list[dict]:
    sym = "$" if currency in ("USD", "", None) else currency + " "
    money = lambda v: f"{sym}{v:,.2f}"
    head = f"{money(m['each'])} each" if m["people"] > 1 else f"Tip {money(m['tip'])}"
    lines = [f"Total {money(m['grand'])} with {m['tip_pct']:g}% tip", f"Tip {money(m['tip'])} on {money(m['base'])}"]
    pages = [card("split", head, lines, "math", subhead=f"{m['people']} ways" if m["people"] > 1 else None)]
    alt = [f"{p}% → {money(round(m['base'] * p / 100, 2))} tip" for p in (18, 22) if p != m["tip_pct"]]
    if alt:
        pages.append(card("split", "Other tips", alt, "math"))
    return _number(pages)


def _number(pages: list[dict]) -> list[dict]:
    n = len(pages)
    if n > 1:
        for i, p in enumerate(pages):
            tag = f"{i + 1}/{n}"
            p["footer"] = f"{tag} · {p['footer']}" if p.get("footer") else tag
    return pages


def people_pages() -> list[dict]:
    return _number([card("people", "I don't ID faces", ["I never identify people from their face.",
                                                        "I can read a name tag, or describe the scene."], None)])


def no_photo_pages(skill: str) -> list[dict]:
    return _number([card(skill, "Show me first", ["Pinch to snap a photo, then ask again."], None, accent="amber")])


def failed_pages(skill: str, why: str) -> list[dict]:
    return _number([card(skill, "Couldn't answer", [why], None, accent="amber", layout="error", width=FACT)])


# ---------------------------------------------------------------------------------------------------------------
# Answering

def barcode_facts(bc: dict | None) -> str:
    """Prompt line for a barcode found in the photo: an exact identity the model should trust over its own read."""
    p = (bc or {}).get("product")
    if not p:
        return ""
    who = f" by {p['brand']}" if p.get("brand") else ""
    return (f"A barcode in the photo ({bc['code']}) identifies it exactly, per {p['source']}: \"{p.get('title')}\"{who}"
            f"{', ' + str(p['year']) if p.get('year') else ''}. Trust this over your own reading.\n")


async def answer(skill: str, text: str, image: bytes | None, history: list[dict], *, deep: bool = False,
                 fresh: bool = False, allow_claude: bool = True, facts: str = "") -> dict:
    """One answer: {"pages", "spoken", "source", "raw", "escalate"}. `escalate` (a Claude plan) is set when the
    local answer should be improved in the background; the caller decides whether to wait for it."""
    t0 = time.time()
    if skill == "people":
        return {"pages": people_pages(), "spoken": "I don't identify people from their face, but I can read a name tag.",
                "source": None, "raw": None, "escalate": None, "secs": 0.0}
    if skill in NEEDS_IMAGE and not image:
        return {"pages": no_photo_pages(skill), "spoken": "Snap a photo first, then ask me again.", "source": None,
                "raw": None, "escalate": None, "secs": 0.0}
    if skill == "split":
        return await _split(text, image, t0)

    schema = STEPS_SCHEMA if skill == "steps" else ANSWER_SCHEMA
    prompt = _prompt(skill, text, history, bool(image), facts)
    p = plan(skill, deep, fresh)
    claude_ok = allow_claude and claude_cli.available()
    local_ok = await local_llm.available()
    raw, source, escalate = None, None, None
    if p["first"] == "claude" and claude_ok:
        raw = await _claude(prompt, image, schema, model=p["model"], web=p["web"])
        source = "claude+web" if p["web"] else "claude"
    elif local_ok:
        raw = await _local(prompt, image, schema)
        source = "spark"
        esc = should_escalate(raw, skill)
        if esc and claude_ok:
            escalate = esc
    elif claude_ok:
        raw = await _claude(prompt, image, schema, model="haiku", web=False)
        source = "claude"
    else:
        return {"pages": failed_pages(skill, "No model is running on the Spark"), "spoken": "My brain is offline right now.",
                "source": None, "raw": None, "escalate": None, "secs": 0.0}
    pages = steps_pages(raw, source) if skill == "steps" else answer_pages(skill, raw, source)
    return {"pages": pages, "spoken": (raw.get("spoken") or "").strip(), "source": source, "raw": raw,
            "escalate": escalate, "secs": round(time.time() - t0, 2)}


async def improve(skill: str, text: str, image: bytes | None, history: list[dict], esc: dict) -> dict:
    """The Claude second opinion for an unsure or out-of-date local answer."""
    t0 = time.time()
    schema = STEPS_SCHEMA if skill == "steps" else ANSWER_SCHEMA
    raw = await _claude(_prompt(skill, text, history, bool(image)), image, schema, model=esc["model"], web=esc["web"])
    source = "claude+web" if esc["web"] else "claude"
    pages = steps_pages(raw, source) if skill == "steps" else answer_pages(skill, raw, source)
    return {"pages": pages, "spoken": (raw.get("spoken") or "").strip(), "source": source, "raw": raw, "escalate": None,
            "secs": round(time.time() - t0, 2)}


async def _split(text: str, image: bytes | None, t0: float) -> dict:
    ask = parse_split(text)
    subtotal, total, currency, tip_included = None, ask["amount"], "USD", False
    if total is None and image and await local_llm.available():
        r = await _local("Read this receipt. Give subtotal (before tax and tip), tax, and the total due, exactly as "
                         "printed; null if not shown. tip_included: true if a tip or service charge is already added.",
                         image, RECEIPT_SCHEMA, max_tokens=200)
        subtotal, total, currency = r.get("subtotal"), r.get("total") or r.get("subtotal"), r.get("currency") or "USD"
        tip_included = bool(r.get("tip_included"))
    if not total:
        pages = _number([card("split", "Need the total", ["Show me the receipt, or say", "“split $84.50 four ways”"], None,
                              accent="amber")])
        return {"pages": pages, "spoken": "Show me the receipt or tell me the total.", "source": None, "raw": None,
                "escalate": None, "secs": round(time.time() - t0, 2)}
    m = split_bill(subtotal, float(total), ask["people"], ask["tip_pct"], tip_included)
    cur = currency if currency and len(currency) == 3 else "USD"
    spoken = (f"{m['people']} ways is ${m['each']:.2f} each, with a {m['tip_pct']:g} percent tip." if m["people"] > 1
              else f"A {m['tip_pct']:g} percent tip is ${m['tip']:.2f}, so ${m['grand']:.2f} total.")
    if tip_included:
        spoken = "Looks like a tip is already included. " + spoken
    return {"pages": split_pages(m, cur), "spoken": spoken, "source": "math", "raw": {"split": m, "currency": cur},
            "escalate": None, "secs": round(time.time() - t0, 2)}


# ---------------------------------------------------------------------------------------------------------------
# Memory

REMEMBER_PREFIX = re.compile(r"^(?:hey scout,?\s*)?(?:remember(?: that)?|make a note(?: that)?|note(?: that)?:?|save (?:this|that)"
                             r"|don'?t let me forget(?: that)?)\s*[:,-]?\s*", re.I)


def memory_text(utterance: str) -> str:
    return REMEMBER_PREFIX.sub("", (utterance or "").strip()).strip() or "this"


async def caption(image: bytes) -> str | None:
    if not await local_llm.available():
        return None
    try:
        r = await _local("Describe this photo in one factual sentence for a personal memory log: what it shows and any "
                         "readable signs, numbers, labels or landmarks (e.g. parking level, aisle, street).",
                         image, CAPTION_SCHEMA, max_tokens=120)
        return (r.get("caption") or "").strip() or None
    except Exception as e:  # a memory without a caption is still a memory
        log.warning("caption failed: %s", e)
        return None


def remembered_pages(text: str, cap: str | None) -> list[dict]:
    lines = [text] + (["📷 " + cap] if cap else [])
    return _number([card("remember", "Got it", lines, "memory", subhead="saved to your memory", width=FACT)])


def _when(dt: datetime) -> str:
    now = datetime.now(timezone.utc)
    d = now - dt
    if d < timedelta(minutes=1):
        return "just now"
    if d < timedelta(hours=1):
        return f"{int(d.total_seconds() // 60)} min ago"
    if d < timedelta(days=1):
        return f"{int(d.total_seconds() // 3600)} h ago"
    return dt.astimezone().strftime("%b %-d")


async def recall(question: str, memories: list[dict]) -> dict:
    """Answer from Alex's own notes only. memories: [{"id","text","caption","created_at"(datetime)}], newest first."""
    t0 = time.time()
    if not memories:
        return {"pages": _number([card("recall", "Nothing saved yet", ["Say “remember …”", "to save something"], "memory")]),
                "spoken": "You haven't asked me to remember anything yet.", "source": "memory", "raw": None, "memory_ids": [],
                "secs": 0.0}
    notes = "\n".join(f"[{m['id']}] ({m['created_at'].astimezone().strftime('%a %b %-d %-I:%M %p')}, {_when(m['created_at'])}) "
                      f"{m['text']}" + (f" | photo: {m['caption']}" if m.get("caption") else "") for m in memories[:200])
    prompt = (f"Alex's saved notes, newest first:\n{notes}\n\nAnswer Alex's question using ONLY these notes. Prefer the "
              f"newest matching note. If none matches, found=false. memory_ids: the ids you used.\nQuestion: \"{question}\"")
    if await local_llm.available():
        r = await _local(prompt, None, RECALL_SCHEMA, max_tokens=300)
        source = "memory"
    elif claude_cli.available():
        r = (await claude_cli.run(prompt, schema=RECALL_SCHEMA, model="haiku", system=SYSTEM, timeout=60))["structured"]
        source = "claude"
    else:
        return {"pages": failed_pages("recall", "No model is running on the Spark"), "spoken": "", "source": None,
                "raw": None, "memory_ids": [], "secs": 0.0}
    ids = [i for i in (r.get("memory_ids") or []) if any(m["id"] == i for m in memories)]
    if not r.get("found") or not ids:
        pages = _number([card("recall", "Not in my notes", ["I don't have a note", "about that yet."], source)])
        return {"pages": pages, "spoken": "I don't have a note about that.", "source": source, "raw": r, "memory_ids": [],
                "secs": round(time.time() - t0, 2)}
    used = next(m for m in memories if m["id"] == ids[0])
    lines = [d for d in (r.get("detail") or []) if d and d.strip()]
    pages = _number([card("recall", r.get("headline") or "Found it", lines[:3] or [used["text"]], source,
                          subhead=f"noted {_when(used['created_at'])}", width=FACT)])
    return {"pages": pages, "spoken": r.get("spoken") or "", "source": source, "raw": r, "memory_ids": ids,
            "secs": round(time.time() - t0, 2)}


MODES = {
    "life": {"kicker": "EVERYDAY", "icon": "spark", "accent": "violet", "headline": "Everyday",
             "subhead": "Pinch to look, or just ask", "lines": ["“What's this?” · “Read this”", "“Remember …” · “How do I …”"]},
    "deals": {"kicker": "DEALS", "icon": "tag", "accent": "blue", "headline": "Deals",
              "subhead": "Pinch to scan a card or item", "lines": ["“Scan the binder” · “Scan the aisle”", "“List it” · “Any offers”"]},
}


def mode_card(mode: str) -> dict:
    """Home card for a mode. Modes sit side by side like Meta's own home tabs: swipe on home to switch."""
    m = MODES["deals" if mode == "deals" else "life"]
    return {"layout": "message", "headline": m["headline"], "subhead": m["subhead"], "lines": m["lines"], "verdict": None,
            "accent": m["accent"], "kicker": m["kicker"], "icon": m["icon"],
            "footer": ("1/2" if mode != "deals" else "2/2") + " · swipe to switch"}


HELP_LINES = ["“Deals mode” · swipe home to switch", "“What's this?” · “Read this”", "“Translate” · “How do I …”", "“Split it 4 ways, 20%”",
              "“Remember …” · “Where did I …”", "“Think hard” → Claude", "“Price it” → eBay value"]

