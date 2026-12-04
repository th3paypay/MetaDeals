"""Scan orchestration: image -> identity -> prices -> comps -> condition -> offer -> recommendation -> HUD."""

import asyncio
import io
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..models import Scan, ScanSession
from . import agent, catalog, centering, glance, claude, claude_cli, comps, display, ebay, local_llm, matcher, offer, pricing, vision

log = logging.getLogger(__name__)

HINT_RE = re.compile(r"(?P<num>[A-Za-z]{0,5}\d{1,4}[a-z]?)\s*/\s*(?P<total>[A-Za-z]{0,5}\d{1,4})")
HASH_RE = re.compile(r"#\s*(?P<num>[A-Za-z]{0,5}\d{1,4}[a-z]?)")


def parse_hint(hint: str) -> dict:
    """'Charizard 4/102 base set' -> {name: Charizard, number: 4, set_total: 102, set_name: base set}."""
    hint = hint.strip()
    m = HINT_RE.search(hint)
    if m:
        return {"name": hint[: m.start()].strip(" ,-") or None, "number": m.group("num"),
                "set_total": m.group("total"), "set_name": hint[m.end():].strip(" ,-") or None}
    m = HASH_RE.search(hint)
    if m:
        return {"name": hint[: m.start()].strip(" ,-") or None, "number": m.group("num"), "set_total": None,
                "set_name": hint[m.end():].strip(" ,-") or None}
    return {"name": hint or None, "number": None, "set_total": None, "set_name": None}


def claude_ready() -> bool:
    mode = get_settings().claude_mode
    return claude_cli.available() if mode == "cli" else claude.available() if mode == "api" else False


async def claude_read(image: bytes) -> dict:
    if get_settings().claude_mode == "cli":
        return await vision.read_claude_cli(image)
    card_read, usage = await vision.read_card(image)
    read = card_read.model_dump()
    read["usage"], read["provider"] = usage, "claude-api"
    return read


MATCH_SIM_OK = 0.88  # calibrated on the benchmark: right-name matches median 0.93, wrong-name median 0.81 (max 0.87)


async def image_identify(crop: bytes, read: dict, query: dict, photo: bytes | None = None) -> tuple[list[dict], float] | None:
    """Pick the printing by comparing the photo with catalog images (whole-catalog index when built, else same-name
    printings fetched live). The name read cross-checks the image; the number reads break near-ties."""
    if not ((crop or photo) and query.get("name") and await matcher.available()):
        return None
    reads = {catalog._num(x) for x in (read.get("number"), _num_of(read.get("zoom_number"))) if x}
    if read.get("hp"):
        reads.discard(catalog._num(str(read["hp"])))  # the model often copies the HP into "number"
    try:
        if matcher.index_size():
            res = await matcher.search_index(crop or photo, query["name"])
            if res and photo and crop and res["global"][0]["sim"] < 0.5:  # crop probably missed the card
                res2 = await matcher.search_index(photo, query["name"])
                if res2 and res2["global"][0]["sim"] > res["global"][0]["sim"]:
                    res = res2
            if res:
                res, narrowed = await _text_filter(res, read, query)
                ranked, conf = _decide_index(res, reads, query)
                ranked, conf = await _geometric_check(crop or photo, res, ranked, conf, reads, query, narrowed)
                if conf > 0.78 and not await _number_backed(read, ranked):
                    conf = 0.78  # a same-art twin told apart only by a number read once: an answer, not a certainty
                if narrowed == 1:
                    conf = max(conf, 0.9)  # one printing has this HP and these attacks: the text decides
                return ranked, conf
        m = await matcher.match(crop or photo, query["name"])
        if m and photo and crop and m["top_sim"] < 0.5:
            m2 = await matcher.match(photo, query["name"])
            if m2 and m2["top_sim"] > m["top_sim"]:
                m = m2
    except Exception:
        log.exception("image match failed")
        return None
    if not m:
        return None
    return _decide(m["ranked"], m["top_sim"], m["margin"], m["n"], reads, query, "same-name live")


def _norm_words(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _text_fits(read_attacks: list[str], read_hp: str | None, card: dict) -> bool:
    """Do the HP and attack names read off the photo fit this printing's catalog record? Each read attack must be
    close to one of the card's (a letter or two misread is fine); HP must match when both are known."""
    import difflib

    names = [_norm_words(a.get("name")) for a in card.get("attacks") or []] + \
            [_norm_words(a.get("name")) for a in card.get("abilities") or []]
    for a in read_attacks:
        a = _norm_words(a)
        if a and not any(n and (a == n or difflib.SequenceMatcher(None, a, n).ratio() >= 0.8) for n in names):
            return False
    hp = re.sub(r"\D", "", str(read_hp or ""))
    return not (hp and card.get("hp") and str(card["hp"]) != hp)


async def _text_filter(res: dict, read: dict, query: dict) -> tuple[dict, int]:
    """The card's own text tells printings of one Pokémon apart when the art can't: a blurry glasses photo of Base
    Set Pikachu scores 0.755 against its own catalog image and 0.763 against a 2010 promo (glasses, Dec 2), but the
    promo is 70 HP with Recharge/Thunderbolt, Base Set 40 HP with Gnaw/Thunder Jolt. Keep only the same-name
    printings whose HP and attacks fit the read; returns (res, how many fit) or (res, 0) when the text can't help."""
    attacks, hp = list(read.get("attacks") or []), read.get("hp")
    cands = res.get("same_name_all") or []
    if not attacks or not (cands or res.get("family_all")):
        return res, 0

    async def record(cid: str) -> dict | None:
        try:
            return await asyncio.wait_for(catalog.get_card(cid), timeout=4)
        except Exception:
            return None

    recs = await asyncio.gather(*(record(c["catalog_id"]) for c in cands[:30]))
    fit = [c for c, r in zip(cands, recs) if r and _text_fits(attacks, hp, r)]
    query["text_match"] = {"attacks": attacks, "hp": hp, "checked": sum(1 for r in recs if r)}
    if not fit and hp:
        # no printing with the name as read fits: the read may have dropped or garbled the suffix ("Pikachu V" for a
        # VMAX, "Dragapult" for Dragapult ex). The same Pokémon's other cards whose HP and every attack fit decide it
        # (HP required: the name is being overruled).
        seen = {c["catalog_id"] for c in cands}
        fam = [c for c in res.get("family_all") or [] if c["catalog_id"] not in seen]
        frecs = await asyncio.gather(*(record(c["catalog_id"]) for c in fam[:30]))
        ffit = [c for c, r in zip(fam, frecs) if r and _text_fits(attacks, hp, r)]
        if ffit:
            query["text_match"]["family_fit"] = [c["catalog_id"] for c in ffit][:8]
            query["name"] = ffit[0]["name"]
            return {**res, "same_name": ffit[:6], "same_name_all": ffit}, len(ffit)
    if not fit and len(attacks) > 1:
        # one attack misread ("Rotating Flame" for Overrun, glasses Dec 2): the printings that fit the HP and
        # the most attacks, if that's at least one
        hits = [(c, r, sum(_text_fits([a], hp, r) for a in attacks)) for c, r in zip(cands, recs) if r]
        best = max((n for _, _, n in hits), default=0)
        if best:
            fit = [c for c, _, n in hits if n == best]
            query["text_match"]["partial"] = True
    # a printing whose number is the number read goes first (7 printings fit "Pikachu ex, 200 HP, Topaz Bolt" and
    # the right one, #179, came 7th: outside the 6 the matcher looks at). A "number" equal to the HP is the HP.
    nums = {catalog._num(x) for x in (read.get("number"), _num_of(read.get("zoom_number"))) if x}
    nums.discard(catalog._num(str(hp))) if hp else None
    # and the set size after the slash: Venusaur is #15 in Base Set (15/102) and Base Set 2 (15/130)
    total = catalog._num(read.get("set_total") or _total_of(read.get("zoom_number")) or "")
    by_id = {c["catalog_id"]: r for c, r in zip(cands, recs) if r}

    def set_size(c):
        return catalog._num(str((((by_id.get(c["catalog_id"]) or {}).get("set") or {}).get("cardCount") or {}).get("official") or ""))
    fit.sort(key=lambda c: (catalog._num(c.get("number")) not in nums, not (total and set_size(c) == total)))
    query["text_match"]["fit"] = [c["catalog_id"] for c in fit][:8]
    if not fit or len(fit) == query["text_match"]["checked"]:
        return res, 0  # nothing fits (a misread) or everything does: the text doesn't narrow it
    return {**res, "same_name": fit[:6], "same_name_all": fit}, len(fit)


def _text_confirms(query: dict, ranked: list[dict]) -> bool:
    """HP and all attacks read off the card fit the picked printing, which is one of at most three that fit, and the
    picture agrees (glasses-like eval, Dec 3: 9 of 9 such picks right, while their confidence sat at 0.36-0.46)."""
    tm, im = query.get("text_match") or {}, query.get("image_match") or {}
    fit = tm.get("fit") or []
    return bool(ranked and tm.get("hp") and len(tm.get("attacks") or []) >= 1 and not tm.get("partial")
                and ranked[0]["catalog_id"] in fit and len(fit) <= 3 and float(im.get("top_sim") or 0) >= 0.75)


def _independent(q1: dict, q2: dict, top: dict) -> bool:
    """Do two reads that land on the same printing really agree? Only if something besides the shared image match
    picked it: a number read, or an image match strong enough to stand alone. Two name-only reads ("Pikachu") both
    fall back on the same weak image match (glasses, Dec 2: a dim Base Set Pikachu went to a 2010 promo at 0.74,
    margin 0.002, and the "agreement" called it 85% sure). A number read counts only if it is the agreed printing's."""
    if catalog._num(top.get("number")) in {catalog._num(q.get("number")) for q in (q1 or {}, q2 or {}) if q.get("number")}:
        return True
    m = (q1 or {}).get("image_match") or {}
    return float(m.get("top_sim") or 0) >= MATCH_SIM_OK and float(m.get("margin") or 0) >= 0.02


def _decide(ranked: list[dict], top_sim: float, margin: float, n: int, reads: set, query: dict, how: str,
            cap: float | None = None, bonus: float = 0.0) -> tuple[list[dict], float]:
    top = ranked[0]
    if margin < 0.02:  # near-tie: prefer a printing whose number we actually read
        for alt in ranked[:3]:
            if catalog._num(alt["number"]) in reads:
                top = alt
                break
    conf = (0.9 if margin >= 0.05 else 0.78 if margin >= 0.02 else 0.55) if n > 1 else 0.9
    conf = min(0.95, conf + bonus)
    if top_sim < MATCH_SIM_OK:
        conf = min(conf, 0.6)
    if catalog._num(top["number"]) in reads and top["sim"] >= 0.85:
        conf = max(conf, 0.95)
    if cap is not None:
        conf = min(conf, cap)
    query["image_match"] = {"top": top["catalog_id"], "top_sim": top_sim, "margin": round(margin, 4), "printings": n,
                            "how": how, "ranked": ranked[:5]}
    out = [{"catalog_id": top["catalog_id"], "name": top.get("name") or query["name"], "number": top["number"], "score": top["sim"]}]
    out += [{"catalog_id": r["catalog_id"], "name": r.get("name") or query["name"], "number": r["number"], "score": r["sim"]}
            for r in ranked if r["catalog_id"] != top["catalog_id"]][:4]
    return out, round(conf, 2)


# Calibrated on the 30-card benchmark (eval/): the true card scores 439-928 RANSAC inliers, wrong cards median 51,
# but reprints with identical artwork reach 668-736, so "strong" also needs a 1.5x lead over the runner-up.
RERANK_STRONG = 150
RERANK_WEAK = 60


async def _geometric_check(card: bytes, res: dict, ranked: list[dict], conf: float, reads: set,
                           query: dict, narrowed: int = 0) -> tuple[list[dict], float]:
    """Verify the top candidates with local-feature matching (ORB + RANSAC). A clear geometric winner is strong evidence;
    it can overturn a near-tie in embeddings and raises confidence, so fewer scans need Claude."""
    cand_ids = [r["catalog_id"] for r in ranked[:5]] + [r["catalog_id"] for r in res["global"][:5]] + \
               [r["catalog_id"] for r in res["same_name"][:5]]
    inl = await matcher.rerank(card, cand_ids)
    if not inl:
        return ranked, conf
    order = sorted(inl.items(), key=lambda kv: -kv[1])
    (best, b_in), second = order[0], (order[1][1] if len(order) > 1 else 0)
    query.setdefault("image_match", {})["geometric"] = {"inliers": dict(order[:5])}
    # Same artwork reprinted (Base Set 58 vs Base Set 2 #87 Pikachu: embeddings 0.8346 vs 0.8355) is an embedding
    # coin-flip; there a clear geometric lead decides even below the "strong" count (glasses, Dec 2: 72 vs 28 inliers)
    tie = len(ranked) > 1 and abs(float(ranked[0].get("score") or 0) - float(ranked[1].get("score") or 0)) < 0.02
    if tie and catalog._num(ranked[0].get("number")) in reads:
        return ranked, conf  # the number read off the card already decided between same-art printings
    if narrowed > 1 and tie:
        # the text left a few reprints with the same attacks (Base Set 58 / Rising Rivals 112 Pikachu): among only
        # those, a clear geometric lead picks the artwork even from a blurry photo
        fit = {r["catalog_id"] for r in ranked[:narrowed]}
        in_fit = [(c, n) for c, n in order if c in fit]
        if in_fit and in_fit[0][1] >= 15 and in_fit[0][1] >= 1.25 * max(in_fit[1][1] if len(in_fit) > 1 else 0, 1):
            best = in_fit[0][0]
            if best != ranked[0]["catalog_id"]:
                query["image_match"].setdefault("geometric", {})["tie_break"] = best
                ranked = [r for r in ranked if r["catalog_id"] == best] + [r for r in ranked if r["catalog_id"] != best]
                query["image_match"]["top"] = best
            return ranked, round(max(conf, 0.75), 2)
    if tie and b_in >= RERANK_WEAK and b_in >= 2 * max(second, 1) and best in {r["catalog_id"] for r in ranked[:3]}:
        if best != ranked[0]["catalog_id"]:
            query.setdefault("image_match", {}).setdefault("geometric", {})["tie_break"] = best
            ranked = [r for r in ranked if r["catalog_id"] == best] + [r for r in ranked if r["catalog_id"] != best]
            query["image_match"]["top"] = best
        return ranked, round(min(max(conf, 0.7), 0.85), 2)
    if b_in >= RERANK_STRONG and b_in >= 1.5 * max(second, 1):
        by_id = {r["catalog_id"]: r for r in res["global"] + res["same_name"] + ranked}
        pick = by_id.get(best, {"catalog_id": best, "name": query["name"], "number": None, "sim": 0})
        same_name = matcher._norm(pick.get("name")) == matcher._norm(query["name"])
        if best != ranked[0]["catalog_id"]:
            query["image_match"]["geometric"]["overrode"] = ranked[0]["catalog_id"]
            ranked = [{"catalog_id": best, "name": pick.get("name") or query["name"], "number": pick.get("number"),
                       "score": pick.get("sim", 0)}] + [r for r in ranked if r["catalog_id"] != best][:4]
        query["image_match"]["top"] = best
        # geometric agreement + name agreement is strong; a different name keeps it under the escalation line
        conf = max(conf, 0.92) if same_name else min(max(conf, 0.7), 0.75)
    elif b_in < RERANK_WEAK:
        conf = min(conf, 0.75)  # nothing matched geometrically: don't be confident on embeddings alone
    return ranked, round(conf, 2)


def _decide_index(res: dict, reads: set, query: dict) -> tuple[list[dict], float]:
    glob, same = res["global"], res["same_name"]
    g0 = glob[0]
    if same:
        s0 = same[0]
        margin = s0["sim"] - (same[1]["sim"] if len(same) > 1 else 0.0)
        if g0["catalog_id"] == s0["catalog_id"]:
            # the whole catalog agrees with the name read: strongest case
            return _decide(same, s0["sim"], margin, len(same), reads, query, "catalog index, name agrees", bonus=0.05)
        other_name = " ".join((g0["name"] or "").lower().split()) != " ".join((query["name"] or "").lower().split())
        # (a same-name printing that only looks closer is not a conflict; "Charizard ☆" is a different card)
        if g0["sim"] - s0["sim"] > 0.04 and g0["sim"] >= MATCH_SIM_OK and other_name:
            # the image clearly and strongly prefers a differently named card: name read or image is off -> not
            # confident. A weak image match never overrules the name read (glasses, Dec 2: a blurry Base Set
            # Pikachu, read as "Pikachu", came out as Marill from a 0.54 look-alike)
            query["name_conflict"] = {"read": query["name"], "image_prefers": g0["name"]}
            return _decide(glob, g0["sim"], g0["sim"] - glob[1]["sim"], len(glob), reads, query, "catalog index, name conflict", cap=0.6)
        return _decide(same, s0["sim"], margin, len(same), reads, query, "catalog index, same name")
    # name not in the catalog (misread): trust the image only up to the escalation line
    return _decide(glob, g0["sim"], g0["sim"] - glob[1]["sim"], len(glob), reads, query, "catalog index, no name match", cap=0.7)


PRINTING_SCHEMA = {"type": "object", "properties": {"matches": {"type": "boolean"}}, "required": ["matches"],
                   "additionalProperties": False}


async def pick_printing(photo: bytes | None, options: list[dict]) -> str | None:
    """Look-alike printings of one card (TCGplayer "Pikachu" vs "Pikachu Red Cheeks"): ask the local model one yes/no
    question per extra feature in the name. Returns the matching product name, or None for the plain one."""
    if not photo or len(options) < 2:
        return None
    base = min(options, key=lambda e: len(e["name"]))["name"]
    for e in options:
        extra = e["name"][len(base):].strip(" -()")
        if not extra or e["name"] == base:
            continue
        try:
            out, _ = await local_llm.vision_json(
                photo, f"This is a {base} Pokémon card. Does it have this distinguishing feature: \"{extra}\"? "
                       f"Answer matches=true only if you can clearly see it in the photo.", PRINTING_SCHEMA, max_tokens=20)
        except Exception as ex:
            log.warning("printing check failed: %s", ex)
            return None
        if out.get("matches"):
            return e["name"]
    return None


async def _number_backed(read: dict, ranked: list[dict]) -> bool:
    """When the pick has a same-art twin (same name, near-identical picture match) that only the collector number
    separates, is that number trustworthy? Small blurry cards make the model invent numbers ("124/160" on a Jungle
    Nidoqueen); one that happens to match the twin's made a confident wrong pick (gate, Dec 3). Trusted when both
    reads agree on it, or the set size after the slash is the picked printing's."""
    if not ranked:
        return True
    top = ranked[0]
    twin = any(r["catalog_id"] != top["catalog_id"] and matcher._norm(r.get("name")) == matcher._norm(top.get("name"))
               and abs(float(r.get("score") or 0) - float(top.get("score") or 0)) < 0.03 for r in ranked[1:5])
    if not twin:
        return True
    flat_n, zoom_n = catalog._num(read.get("number") or ""), catalog._num(_num_of(read.get("zoom_number")) or "")
    if flat_n and flat_n == zoom_n == catalog._num(top.get("number")):
        return True
    total = catalog._num(read.get("set_total") or _total_of(read.get("zoom_number")) or "")
    if not total:
        return False
    try:
        rec = await asyncio.wait_for(catalog.get_card(top["catalog_id"]), timeout=4) or {}
    except Exception:
        return False
    return catalog._num(str(((rec.get("set") or {}).get("cardCount") or {}).get("official") or "")) == total


def _total_of(zoom: str | None) -> str | None:
    """"15/102" -> "102"."""
    m = HINT_RE.search(zoom or "")
    return m.group("total") if m else None


def _num_of(zoom: str | None) -> str | None:
    if not zoom:
        return None
    m = HINT_RE.search(zoom)
    return m.group("num") if m else zoom.strip()


async def identify(read: dict | None, hint: str | None, errors: list[str], crop: bytes | None = None,
                   photo: bytes | None = None) -> tuple[list[dict], dict, float]:
    """Catalog candidates for a read (+ optional typed hint). Image matching first when a card crop exists;
    otherwise text matching, where the zoomed second number read acts as a vote."""
    query = {"name": None, "number": None, "set_total": None, "set_name": None}
    read_conf = 0.0
    if read:
        query = {"name": read.get("name"), "number": read.get("number"), "set_total": read.get("set_total"),
                 "set_name": read.get("set_name_guess")}
        read_conf = float(read.get("read_confidence") or 0)
    if hint:
        query.update({k: v for k, v in parse_hint(hint).items() if v})
        read_conf = max(read_conf, 0.95)
    if not query.get("name"):
        if not errors:
            errors.append("No card name could be read.")
        return [], query, 0.0
    if (crop or photo) and read and not hint:
        got = await image_identify(crop, read, query, photo)
        if got:
            ranked, conf = got
            name_conf = min(1.0, read_conf + 0.1) if read_conf else 0.7
            if _text_confirms(query, ranked):
                # the card's HP and every attack match this printing's catalog record, and only a few printings
                # have them: the name is confirmed, whatever the model says about its own read (it rates itself low
                # whenever the collector number is unreadable, i.e. on nearly every glasses photo)
                name_conf = max(name_conf, 0.95)
                fit = query["text_match"]["fit"]
                if len(fit) == 1:
                    conf = max(conf, 0.9)
            return ranked, query, round(conf * name_conf if conf < 0.95 else conf, 2)

    async def search(number, total):
        try:
            return await catalog.search_cards(query["name"], number, total, query.get("set_name"))
        except catalog.CatalogError as e:
            errors.append(f"Catalog lookup failed: {e}")
            return []

    ranked = await search(query.get("number"), query.get("set_total"))
    conf = catalog.match_confidence(ranked, query.get("number"), query.get("set_total"), query.get("set_name")) if ranked else 0.0
    zoom = (read or {}).get("zoom_number") if not hint else None
    if zoom:
        m = HINT_RE.search(zoom)
        z_num, z_total = (m.group("num"), m.group("total")) if m else (zoom.strip(), None)
        if catalog._num(z_num) == catalog._num(query.get("number")):
            conf = min(1.0, conf + 0.1)  # two independent looks agree
        else:
            z_total = z_total or query.get("set_total")
            z_ranked = await search(z_num, z_total)
            z_conf = catalog.match_confidence(z_ranked, z_num, z_total, query.get("set_name")) if z_ranked else 0.0
            if z_ranked and z_conf > conf:
                ranked, conf = z_ranked, z_conf
                query = {**query, "number": z_num, "set_total": z_total}
            conf *= 0.85  # the two looks disagreed
        query["zoom_number"] = zoom
    if not ranked:
        errors.append(f"No catalog match for '{query['name']}'" + (f" #{query['number']}" if query.get("number") else ""))
    return ranked, query, round(conf * (read_conf if read_conf else 0.5), 2)


def prepare_image(raw: bytes, max_side: int = 1568) -> bytes:
    """Fix phone rotation, strip metadata, cap the long edge (1568px: Claude's vision sweet spot)."""
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((max_side, max_side))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def image_dir() -> Path:
    p = Path(get_settings().data_dir) / "images"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _variant_from_read(read: dict | None, hint_variant: str | None = None) -> str | None:
    if hint_variant:
        return hint_variant
    if not read:
        return None
    return {"holo": "holo", "reverse_holo": "reverse_holo", "full_art": "holo", "none": "normal"}.get(read.get("holo_pattern"))


async def run_scan(
    db: AsyncSession,
    *,
    image: bytes | None,
    asking_price: float | None = None,
    hint: str | None = None,
    condition_override: str | None = None,
    variant: str | None = None,
    voice_command: str | None = None,
    session_id: str | None = None,
    token_id: str | None = None,
    source: str = "simulator",
    progressive: bool | None = None,
) -> dict:
    t0 = time.perf_counter()
    if progressive is None:
        progressive = get_settings().progressive_results
    timings: dict[str, int] = {}
    errors: list[str] = []

    def lap(name: str, start: float) -> None:
        timings[name] = int((time.perf_counter() - start) * 1000)

    scan = Scan(session_id=session_id, token_id=token_id, source=source, asking_price=asking_price,
                voice_command=voice_command, hint=hint, status="pending")
    db.add(scan)
    await db.flush()

    hires: bytes | None = None
    if image:
        try:
            if max(Image.open(io.BytesIO(image)).size) > 1568:
                # a full-res glasses still (4032x3024): the card is often a small part of it, so find and straighten it
                # on the full pixels; the 1568 px copy is for the whole-frame reads (glasses, Dec 2: a dim card at arm's
                # length was ~170 px wide after the shrink, and the art match was a coin-flip)
                hires = prepare_image(image, max_side=4032)
            image = prepare_image(image)
            path = image_dir() / f"{scan.id}.jpg"
            path.write_bytes(image)
            if hires:
                (image_dir() / f"{scan.id}_full.jpg").write_bytes(hires)  # to check full-res crops later
            scan.image_path = str(path)
        except Exception as e:
            errors.append(f"Could not read image: {e.__class__.__name__}")
            image = None

    # 1. Read the card: local model on the Spark first (free); Claude only if that read is weak.
    cfg = get_settings()
    read: dict | None = None
    method = "none"
    route: list[str] = []
    cond = {"grade_estimate": "unknown", "confidence": 0.0, "issues": [], "notes": "No condition read."}
    prefetch = asyncio.create_task(prefetch_prices(hires or image)) if image else None
    if image and await local_llm.available():
        s = time.perf_counter()
        try:
            read = await vision.read_local(image, hires=hires, locate_first=source == "glasses")
            method = "local_vision"
            route.append("local")
        except Exception as e:
            log.exception("local vision failed")
            errors.append(f"Local model read failed: {e.__class__.__name__}: {str(e)[:120]}")
        lap("vision_local", s)
    elif image:
        route.append("local unavailable")
    if read:
        cond = read["condition"]
        if not read.get("is_pokemon_card", True):
            errors.append("This does not look like a Pokémon card.")
    if image and read is None and not claude_ready() and not hint:
        errors.append("No vision model available (local model down and Claude not set up). Type the card, e.g. 'Charizard 4/102'.")
    if hint:
        method = "local_vision+hint" if read else "manual_hint"
    if condition_override:
        cond = {"grade_estimate": condition_override, "confidence": 0.9, "issues": [], "notes": "Condition entered by user."}

    result: dict = {
        "id": scan.id, "created_at": datetime.now(timezone.utc).isoformat(), "session_id": session_id, "source": source,
        "status": "pending", "asking_price": asking_price, "card": None,
        "identification": {"confidence": 0.0, "method": method, "read": read, "alternatives": []},
        "market": {"sources": [], "reference_price_usd": None, "reference_basis": None, "unavailable": []},
        "comps": {"available": False, "reason": None, "items": []},
        "condition": cond, "offer": None,
        "recommendation": {"verdict": "UNSURE", "summary": "", "talking_points": [], "generated_by": "rules"},
        "errors": errors, "timings_ms": timings,
        "image_url": f"/api/v1/scans/{scan.id}/image" if scan.image_path else None,
    }

    # 2. Catalog match (the catalog is the referee: a read only counts if a real printing matches it)
    s = time.perf_counter()
    crop = read.pop("_crop", None) if read else None
    if crop and read.get("crop_method") == "opencv" and isinstance(result["condition"], dict):
        # a ruler, not a guess: border widths on the straightened card (None for full-art cards)
        result["condition"]["centering"] = await asyncio.to_thread(centering.measure, crop)
    ranked, query, id_conf = await identify(read, hint, errors, crop, image)
    lap("catalog", s)

    # 2b. Escalate to Claude when the free local read is weak
    if image and not hint and claude_ready() and (not ranked or id_conf < cfg.escalate_below_id_confidence):
        reason = "no catalog match" if not ranked else f"local ID confidence {id_conf:.0%}"
        s = time.perf_counter()
        try:
            c_read = await claude_read(image)
            c_ranked, c_query, c_conf = await identify(c_read, None, [], crop, image)
            route.append(f"claude ({reason})")
            if c_ranked and ranked and c_ranked[0]["catalog_id"] == ranked[0]["catalog_id"] and _independent(query, c_query, c_ranked[0]):
                # Claude's independent read lands on the same printing as the local one: that agreement is strong evidence.
                c_conf = max(c_conf, id_conf, 0.85)
            if c_ranked and c_conf >= id_conf:
                read, ranked, query, id_conf, method = c_read, c_ranked, c_query, c_conf, "claude_vision"
                if not condition_override:
                    cond = {**c_read["condition"], "centering": (result["condition"] or {}).get("centering")}
                    result["condition"] = cond
                errors[:] = [e for e in errors if not e.startswith("No catalog match")]
        except Exception as e:
            log.exception("claude escalation failed")
            errors.append(f"Claude check failed ({reason}): {e.__class__.__name__}: {str(e)[:120]}")
        lap("vision_claude", s)
    result["identification"].update({"method": method, "read": read, "route": route})

    # A "1st Edition" claim changes price and listing titles a lot, so only the user can assert it (hint "1st edition").
    first_edition = bool(hint and re.search(r"\b(1st|first)\s*ed", hint, re.I))
    model_saw_stamp = bool(read and read.get("first_edition_stamp"))
    user_variant = variant
    model_variant = _variant_from_read(read, None)

    async def price_and_offer(catalog_id: str, id_conf: float) -> None:
        nonlocal variant
        try:
            card = await catalog.get_card(catalog_id)
        except catalog.CatalogError as e:
            errors.append(f"Catalog unavailable: {e}")
            return
        if not card:
            errors.append(f"Catalog id {catalog_id} not found")
            return
        summary = catalog.card_summary(card)
        # Finish: the user's word, else the catalog when the printing exists in only one finish, else the model's read.
        vmap = card.get("variants") or {}
        finishes = [f for f, k in (("normal", "normal"), ("holo", "holo"), ("reverse_holo", "reverse")) if vmap.get(k)]
        if user_variant:
            variant, how = user_variant, ""
        elif len(finishes) == 1:
            variant, how = finishes[0], ""
        else:
            variant, how = model_variant, " (model read; check)"
        if model_saw_stamp and not first_edition and vmap.get("firstEdition"):
            errors.append("Possible 1st Edition stamp seen: check left of the artwork, then say or type '1st edition' to price it as one.")
        summary["variant"] = ("1st edition " if first_edition else "") + (variant or "variant unconfirmed") + how
        summary.pop("variants_available", None)
        result["card"] = summary
        s = time.perf_counter()
        try:
            said = " ".join(str((read or {}).get(k) or "") for k in ("set_name_guess", "notes")) + " " + (hint or "")
            shadowless = bool(re.search(r"shadow\s*less", said, re.I))
            printing = None
            if shadowless:
                card_rec = await catalog.get_card(catalog_id)
                printing = await pick_printing(crop or image, pricing.shadowless_printings(card_rec) if card_rec else [])
                summary["variant"] = "shadowless " + (f"{printing} " if printing else "") + summary["variant"]
            result["market"] = await pricing.market_prices(catalog_id, variant, first_edition, shadowless=shadowless,
                                                           printing=printing)
        except catalog.CatalogError as e:
            errors.append(f"Prices unavailable: {e}")
        lap("pricing", s)
        s = time.perf_counter()
        result["comps"] = await comps.comparable_sales(summary, result["market"]["sources"], result["market"].get("ebay_asks"))
        lap("comps", s)
        ref = result["market"]["reference_price_usd"]
        result["offer"] = offer.calculate_offer(ref, cond["grade_estimate"], cond["confidence"], id_conf, asking_price) if ref else None

    if prefetch is not None:  # normally long done (it runs during the ~3 s read); never let it block for long
        try:
            result["identification"]["prefetched"] = await asyncio.wait_for(prefetch, timeout=3)
        except Exception:
            prefetch.cancel()
    if ranked:
        result["identification"].update({"confidence": id_conf, "alternatives": ranked[1:5], "query": query})
        await price_and_offer(ranked[0]["catalog_id"], id_conf)
        if result["card"] is not None and result["market"].get("offline"):
            errors.append("Card catalog offline: prices are from a saved copy or eBay asks only (asks can include reprints); "
                          "verify before a big buy.")
        if result["card"] is None:
            # identified, but the catalog (TCGdex) couldn't be reached: no record, no prices -> never report confidence
            seen = ranked[0]
            result["identification"]["confidence"] = id_conf = 0.0
            result["identification"]["unconfirmed_pick"] = {k: seen.get(k) for k in ("catalog_id", "name", "number")}
            errors.append(f"Card catalog unreachable right now: looks like {seen.get('name')} #{seen.get('number')} "
                          f"({seen.get('catalog_id')}), but no prices; try again in a moment.")

    # 2c. Valuable card that Claude hasn't seen yet: one Claude second look at identity + condition.
    ref = result["market"]["reference_price_usd"]
    review_due = bool(image and result["card"] and ref and ref >= cfg.claude_review_min_usd and claude_ready()
                      and method != "claude_vision")
    pending: list[str] = []
    result["identification"]["route"] = route
    if review_due and progressive:
        pending.append("claude_review")
    elif review_due:
        s = time.perf_counter()
        await _claude_review(result, image, crop, condition_override)
        lap("claude_review", s)

    _rule_recommendation(result)

    # 3. Words for the HUD: the local model writes the summary; numbers and verdict stay deterministic.
    if result["card"] and cfg.claude_mode != "api" and await local_llm.available():
        if progressive:
            pending.append("summary")
        else:
            s = time.perf_counter()
            await _local_summary(result)
            lap("summary_local", s)
    elif result["card"] and cfg.claude_mode == "api" and claude.available():
        s = time.perf_counter()
        verdict, why = result["recommendation"]["verdict"], result["recommendation"]["summary"]
        id_conf = result["identification"]["confidence"]
        try:
            dossier = {k: result[k] for k in ("asking_price", "card", "identification", "market", "comps", "condition", "offer")}
            dossier["rule_verdict"] = {"verdict": verdict, "reason": why}
            rec, trace = await agent.recommend(dossier)
            corrected = rec.get("corrected_catalog_id")
            if corrected and corrected != result["card"]["catalog_id"] and await catalog.get_card(corrected):
                result["identification"]["agent_correction"] = {"from": result["card"]["catalog_id"], "to": corrected}
                await price_and_offer(corrected, id_conf)
                verdict, why = offer.rule_verdict(result["offer"], asking_price, id_conf)
            result["recommendation"] = {
                "verdict": rec["verdict"], "summary": rec["summary"], "talking_points": rec.get("talking_points", [])[:3],
                "concerns": rec.get("concerns", []), "generated_by": f"claude ({trace.get('model', '')})",
                "rule_verdict": verdict, "agent_trace": trace,
            }
        except claude.ClaudeUnavailable:
            pass
        except Exception as e:
            log.exception("agent failed")
            errors.append(f"Claude agent failed, using rule-based verdict: {e.__class__.__name__}: {str(e)[:160]}")
        lap("agent", s)

    result["pending"] = pending
    _finalize(result)
    id_conf = result["identification"]["confidence"]
    timings["total"] = int((time.perf_counter() - t0) * 1000)
    result["timings_ms"] = timings

    scan.status = result["status"]
    scan.card_name = (result["card"] or {}).get("name")
    scan.catalog_id = (result["card"] or {}).get("catalog_id")
    scan.verdict = result["recommendation"]["verdict"]
    scan.reference_price_usd = result["market"]["reference_price_usd"]
    scan.duration_ms = timings["total"]
    scan.result = result
    if session_id:
        sess = await db.get(ScanSession, session_id)
        if sess:
            sess.last_scan_id = scan.id
    await db.commit()
    if pending:
        task = asyncio.create_task(_refine(scan.id, image, crop, condition_override))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    return result


_bg_tasks: set = set()


def _rule_recommendation(result: dict) -> None:
    verdict, why = offer.rule_verdict(result["offer"], result.get("asking_price"), result["identification"]["confidence"])
    result["recommendation"] = {"verdict": verdict, "summary": why, "talking_points": [], "generated_by": "rules"}


def _finalize(result: dict) -> None:
    id_conf = result["identification"]["confidence"]
    if result["card"] is None:
        result["status"] = "failed"
    elif id_conf < 0.5 or result["market"]["reference_price_usd"] is None:
        result["status"] = "needs_review"
    else:
        result["status"] = "complete"
    pages = display.build_pages(result)
    if "claude_review" in (result.get("pending") or []):
        pages[0]["footer"] = (pages[0].get("footer") or "") + " · Claude checking…"
    result["display"] = pages[0]
    result["display_pages"] = pages
    result["glance_pages"], result["spoken"] = glance.card_scan(result), glance.card_spoken(result)


PREFETCH_MIN_SIM = 0.92
PREFETCH_MIN_MARGIN = 0.015  # the two image misses in the eval were same-name reprints within 0.01 of each other


async def prefetch_prices(image: bytes) -> str | None:
    """While the model reads the card (~3 s), guess it from the image alone (OpenCV + DINOv3 index, ~60 ms) and warm the
    catalog-record and eBay-asks caches for that guess, so pricing is instant when the read agrees. Only a confident,
    clear winner is prefetched (eval: 22/28 cards, 0 wrong guesses), so a wrong guess rarely costs an eBay call.
    Never affects the result itself."""
    try:
        crop = await matcher.detect(image)
        res = await matcher.search_index(crop, None) if crop else None
        g = (res or {}).get("global") or []
        if not g or g[0]["sim"] < PREFETCH_MIN_SIM or (len(g) > 1 and g[0]["sim"] - g[1]["sim"] < PREFETCH_MIN_MARGIN):
            return None
        card = await catalog.get_card(g[0]["catalog_id"], fresh=True)
        if card:
            await ebay.market_asks(catalog.card_summary(card))
        return g[0]["catalog_id"]
    except Exception as e:  # a speed-up only
        log.debug("prefetch skipped: %s", e)
        return None


async def _claude_review(result: dict, image: bytes, crop: bytes | None, condition_override: str | None) -> None:
    ref = result["market"]["reference_price_usd"]
    errors, route = result["errors"], result["identification"].setdefault("route", [])
    id_conf = result["identification"]["confidence"]
    try:
        c_read = await claude_read(image)
        c_ranked, _, c_conf = await identify(c_read, None, [], crop, image)
        route.append(f"claude review (${ref:,.0f} card)")
        pick = c_ranked[0]["catalog_id"] if c_ranked else None
        same = pick == result["card"]["catalog_id"]
        result["identification"]["claude_review"] = {"agrees": same, "claude_pick": pick, "condition": c_read["condition"]}
        if same:
            id_conf = max(id_conf, round(min(0.98, (id_conf + c_conf) / 2 + 0.1), 2))
        else:
            id_conf = min(id_conf, 0.45)
            errors.append(f"Local model and Claude disagree on the printing ({result['card']['catalog_id']} vs {pick}); "
                          "check set and number.")
        cond = result["condition"]
        if not condition_override:
            cond = {**c_read["condition"], "centering": (result["condition"] or {}).get("centering")}  # keep the ruler
            result["condition"] = cond
        result["identification"]["confidence"] = id_conf
        result["offer"] = offer.calculate_offer(ref, cond["grade_estimate"], cond["confidence"], id_conf, result.get("asking_price"))
    except Exception as e:
        log.exception("claude review failed")
        errors.append(f"Claude review skipped: {e.__class__.__name__}: {str(e)[:120]}")


async def _local_summary(result: dict) -> None:
    rec0 = result["recommendation"]
    try:
        rec = await agent.recommend_local(result, rec0["verdict"], rec0["summary"])
        result["recommendation"] = {"verdict": rec0["verdict"], "summary": rec["summary"], "talking_points": rec["talking_points"][:3],
                                    "generated_by": f"local ({get_settings().local_vlm_model}) + rules", "rule_verdict": rec0["verdict"]}
    except Exception as e:
        log.exception("local summary failed")
        result["errors"].append(f"Local summary failed: {e.__class__.__name__}")


async def _refine(scan_id: str, image: bytes | None, crop: bytes | None, condition_override: str | None) -> None:
    """Background second stage: Claude high-value review and the local summary. The client re-fetches the scan."""
    from ..db import sessionmaker

    try:
        async with sessionmaker()() as db:
            scan = await db.get(Scan, scan_id)
            if not scan:
                return
            result = dict(scan.result)
            t0 = time.perf_counter()
            if "claude_review" in result.get("pending", []) and image:
                await _claude_review(result, image, crop, condition_override)
                _rule_recommendation(result)
            if "summary" in result.get("pending", []) and await local_llm.available():
                await _local_summary(result)
            result["pending"] = []
            _finalize(result)
            result.setdefault("timings_ms", {})["refine"] = int((time.perf_counter() - t0) * 1000)
            scan.result = result
            scan.verdict = result["recommendation"]["verdict"]
            scan.status = result["status"]
            await db.commit()
    except Exception:
        log.exception("refine failed for scan %s", scan_id)


async def reprice(db: AsyncSession, scan: Scan, asking_price: float) -> dict:
    """Voice 'asking price is N': recompute offer/verdict for an existing scan without re-reading the image."""
    result = dict(scan.result)
    result["asking_price"] = asking_price
    id_conf = (result.get("identification") or {}).get("confidence", 0)
    ref = (result.get("market") or {}).get("reference_price_usd")
    cond = result.get("condition") or {}
    if ref:
        result["offer"] = offer.calculate_offer(ref, cond.get("grade_estimate", "unknown"), cond.get("confidence", 0.5), id_conf, asking_price)
    verdict, why = offer.rule_verdict(result.get("offer"), asking_price, id_conf)
    prev = result.get("recommendation") or {}
    result["recommendation"] = {**prev, "verdict": verdict, "summary": why, "generated_by": "rules (re-priced)", "talking_points": prev.get("talking_points", [])}
    pages = display.build_pages(result)
    result["display"], result["display_pages"] = pages[0], pages
    result["glance_pages"], result["spoken"] = glance.card_scan(result), glance.card_spoken(result)
    scan.asking_price = asking_price
    scan.verdict = verdict
    scan.result = result
    await db.commit()
    return result
