"""Glance cards: what the glasses show, written for a glance rather than a read.

The phone and simulator get the full `display_pages`; the glasses get `glance_pages`, drawn big by the app
(GlanceCard): a small LABEL with a symbol, at most one HERO (a price, a count), a TITLE, and at most one short LINE.
Everything else is said out loud (`spoken`) or left for the phone. Rules, set by testing on the Ray-Ban Display:

- one idea per card; a second card only when it's worth a swipe (an offer, a warning)
- the hero is the number that decides the moment: market value of a card, resale value of a find
- title 1-4 words, line a fragment of at most ~22 characters (it is drawn at 50 px, one line)
- verdict words stay plain: BUY, OFFER, PASS, MAYBE, CHECK, NO MATCH
"""

from .display import _money

LINE = 24
TITLE = 34

VERDICT_WORD = {"BUY": "BUY", "NEGOTIATE": "OFFER", "PASS": "PASS", "UNSURE": "UNSURE", "MAYBE": "MAYBE", "CHECK": "CHECK"}
ACCENT = {"BUY": "green", "NEGOTIATE": "amber", "MAYBE": "amber", "PASS": "red", "UNSURE": "blue", "CHECK": "blue"}


def _fit(s: str | None, n: int) -> str:
    s = " ".join((s or "").split())
    if len(s) <= n:
        return s
    cut = s[: n - 1].rsplit(" ", 1)[0] if " " in s[: n - 1] else s[: n - 1]
    return cut.rstrip(" ,·-") + "…"


def _money0(v: float | None) -> str:
    """Prices on a glance card: whole dollars from $10 up ($58, $1,240), cents below ($4.50)."""
    if v is None:
        return "—"
    return f"${v:,.0f}" if v >= 10 or float(v).is_integer() else f"${v:,.2f}"


def _whole(v: float) -> str:
    """Profit and loss at a glance: whole dollars, signed ("+$18", "−$3")."""
    return f"{'+' if v >= 0 else '−'}${abs(v):,.0f}"


CONDITION = {"NM": "Near Mint", "LP": "Lightly played", "MP": "Moderately played", "HP": "Heavily played", "DMG": "Damaged"}


def page(label: str, title: str, *, hero: str | None = None, line: str | None = None, icon: str = "spark",
         accent: str = "blue", layout: str = "message", lines: list[str] | None = None) -> dict:
    return {"layout": layout, "kicker": label.upper(), "icon": icon, "accent": accent, "hero": hero,
            "headline": _fit(title, TITLE), "subhead": None, "verdict": None, "footer": None,
            "lines": lines if lines is not None else ([_fit(line, LINE)] if line else [])}


def _number(pages: list[dict]) -> list[dict]:
    if len(pages) > 1:
        for i, p in enumerate(pages):
            p["footer"] = f"{i + 1}/{len(pages)}"
    return pages


# ---------------------------------------------------------------------------------------------------- cards

def card_scan(r: dict) -> list[dict]:
    card = r.get("card")
    if not card:
        return [page("No match", "Card not found", line="Fill the frame, no glare", icon="card", accent="amber", layout="error")]
    rec = r.get("recommendation") or {}
    verdict = rec.get("verdict", "UNSURE")
    accent = ACCENT.get(verdict, "blue")
    ref = (r.get("market") or {}).get("reference_price_usd")
    num = f"{card['number']}/{card['set_total']}" if card.get("number") and card.get("set_total") else card.get("number")
    ask = r.get("asking_price")
    conf = (r.get("identification") or {}).get("confidence", 0)
    if conf < 0.7:  # a guess at the printing: never a confident price and offer (Pikachu has 100+ printings)
        return [page("Not sure", card.get("name") or "?", line="Hold it closer", icon="card", accent="blue")]
    line = f"Asking {_money0(ask)}" if ask is not None else (f"#{num}" if num else None)
    pages = [page(VERDICT_WORD.get(verdict, verdict) if ref else "Card", card.get("name") or "?",
                  hero=_money0(ref) if ref else None, line=line, icon="card", accent=accent)]
    pages[0]["action"] = "list"  # the glasses offer "List it" next to Done
    off = r.get("offer")
    if off and verdict in ("BUY", "NEGOTIATE") and not (ask is not None and ask <= off["target"]):  # no haggling a steal
        pages.append(page("Offer", f"Up to {_money0(off['maximum'])}", hero=_money0(off["opening"]),
                          line=f"Aim for {_money0(off['target'])}", icon="tag", accent="amber"))
    cond = r.get("condition") or {}
    cen = cond.get("centering") or {}
    grade = cond.get("grade_estimate")
    if cen.get("psa_cap") or (grade and grade != "unknown"):
        title = CONDITION.get(grade, grade) if grade and grade != "unknown" else "Centering"
        line = f"{cen['lr']} · {cen['psa_cap']} max" if cen.get("psa_cap") else None
        pages.append(page("Condition", title, line=line, icon="check", accent="blue"))
    return _number(pages)


def card_spoken(r: dict) -> str:
    card = r.get("card")
    if not card:
        return "I couldn't find that card. Fill the frame and avoid glare."
    rec = r.get("recommendation") or {}
    ref = (r.get("market") or {}).get("reference_price_usd")
    name = card.get("name") or "That card"
    if (r.get("identification") or {}).get("confidence", 0) < 0.7:
        return f"Looks like {name}, but I can't tell which printing. Hold it closer, with the number in view."
    if not ref:
        return f"{name}. I couldn't find a price for it."
    words = {"BUY": "Good buy.", "NEGOTIATE": "Worth an offer.", "PASS": "I'd pass.", "UNSURE": ""}
    off = r.get("offer")
    tail = f" Open at {_money0(off['opening'])}, go up to {_money0(off['maximum'])}." if off and rec.get("verdict") == "NEGOTIATE" else ""
    return f"{name}, about {_money0(ref)}. {words.get(rec.get('verdict', ''), '')}{tail}".strip()


def multi(cards: list[dict], priced: list[dict], total: float) -> list[dict]:
    if not cards:
        return [page("No match", "No cards found", line="Fit the page in view", icon="card", accent="amber", layout="error")]
    rows = [f"{_fit(c['card']['name'], 16)}\t{_money0(c['reference_price_usd'])}" for c in priced[:3]]
    return [page(f"{len(cards)} cards", "Most valuable", hero=_money0(total) if total else None, icon="card", accent="blue",
                 layout="list", lines=rows)]


# ---------------------------------------------------------------------------------------------------- thrift finds

def item_scan(r: dict) -> list[dict]:
    it, deal, comp = r["item"], r["deal"], r.get("comps") or {}
    name = " ".join(x for x in (it.get("brand"), it.get("model")) if x) or it.get("what", "Item")
    v = deal.get("verdict", "UNSURE")
    accent = ACCENT.get(v, "blue")
    resale = deal.get("est_resale")
    if not resale:
        return [page("Unsure", name, line="Too few comps to price", icon="tag", accent="blue")]
    if deal.get("buy_price") is not None and deal.get("profit") is not None:
        line = f"Tag {_money0(deal['buy_price'])} · {_whole(deal['profit'])}"
    elif deal.get("max_buy"):
        line = f"Pay under {_money0(deal['max_buy'])}"
    else:
        line = None
    pages = [page(VERDICT_WORD.get(v, v), name, hero=f"~{_money0(resale)}", line=line, icon="tag", accent=accent)]
    pages[0]["action"] = "list"
    st = comp.get("stats") or {}
    if st.get("n", 0) >= 3 and st.get("p25") and st.get("p75"):  # the middle half of listings: what it really sells near
        pages.append(page("On eBay", f"{st['n']} listed", line=f"Most {_money0(st['p25'])}–{_money0(st['p75'])}", icon="tag",
                          accent="blue"))
    flags = it.get("flags") or []
    if flags:
        f = flags[0].strip()
        pages.append(page("Heads up", f[:1].upper() + f[1:], icon="warning", accent="amber"))
    return _number(pages)


def item_spoken(r: dict) -> str:
    it, deal = r["item"], r["deal"]
    name = " ".join(x for x in (it.get("brand"), it.get("model")) if x) or it.get("what", "This")
    if not deal.get("est_resale"):
        return f"Looks like {name}, but there aren't enough sales to price it."
    s = f"{name}. Resells for about {_money0(deal['est_resale'])}."
    if deal.get("profit") is not None:
        s += f" About {_money0(round(abs(deal['profit'])))} {'profit' if deal['profit'] >= 0 else 'loss'} after fees."
    elif deal.get("max_buy"):
        s += f" Worth it under {_money0(deal['max_buy'])}."
    return s


def _worth(found: list[dict]) -> list[dict]:
    """Items worth a look, most valuable first (resale value: what the wearer asked for on a shelf)."""
    good = [f for f in found if f["deal"]["verdict"] in ("BUY", "MAYBE", "CHECK") and f["deal"].get("est_resale")]
    return sorted(good, key=lambda f: -f["deal"]["est_resale"])


def _real(v) -> str | None:
    """The model sometimes returns the word "null" / "unknown" for a field it couldn't read."""
    return v if isinstance(v, str) and v.strip() and v.strip().lower() not in ("null", "none", "unknown", "n/a") else None


def _short_name(it: dict) -> str:
    return " ".join(x for x in (_real(it.get("brand")), _real(it.get("model"))) if x) or _real(it.get("what")) or "Item"


def aisle_spoken(found: list[dict]) -> str:
    good = _worth(found)
    if not found:
        return "I couldn't make out any items. Step back so the shelf fits."
    if not good:
        return f"{len(found)} items, nothing worth flipping here."
    best = good[0]
    where = f", {best['where']}" if best.get("where") else ""
    d = best["deal"]
    tail = f" About {_money0(round(abs(d['profit'])))} {'profit' if d['profit'] >= 0 else 'loss'} at the tag price." \
        if d.get("profit") is not None else (f" Worth it under {_money0(d['max_buy'])}." if d.get("max_buy") else "")
    others = f" {len(good) - 1} more worth a look." if len(good) > 1 else ""
    return f"Best on this shelf is the {_short_name(best['item'])}{where}, about {_money0(d['est_resale'])}.{tail}{others}"


def aisle(found: list[dict]) -> list[dict]:
    if not found:
        return [page("No match", "No items found", line="Step back, fit the shelf", icon="tag", accent="amber", layout="error")]
    good = _worth(found)
    if not good:
        return [page(f"{len(found)} items", "Nothing worth it", line="All under fees", icon="tag", accent="blue")]
    # the shelf's most valuable item first, as a deal card: where it is and what it's worth; then the runners-up
    best = good[0]
    d = best["deal"]
    line = (best.get("where") or "").capitalize() or None
    if d.get("profit") is not None:
        line = " · ".join(x for x in (line, f"{'+' if d['profit'] >= 0 else '−'}{_money0(abs(d['profit']))}") if x)
    pages = [page(f"Best of {len(found)}", _short_name(best["item"]), hero=f"~{_money0(d['est_resale'])}", line=line,
                  icon="tag", accent="green")]  # no "List it": a listing needs the item's own close-up scan
    rows = [f"{_fit(_short_name(f['item']), 15)}\t~{_money0(f['deal']['est_resale'])}" for f in good[:3]]
    if len(rows) > 1:
        pages.append(page(f"{len(good)} worth a look", "Top finds", icon="tag", accent="green", layout="list", lines=rows))
    return _number(pages)


# ---------------------------------------------------------------------------------------------------- listing

def listing(preview: dict) -> dict:
    """The APPROVE gate on the glasses: price as the hero, the title, and how to confirm."""
    title = preview.get("title") or "Listing"
    return page("List on eBay?", title, hero=_money0(preview.get("price")), line="Approve to post", icon="tag",
                accent="amber", layout="confirm")


# ---------------------------------------------------------------------------------------------------- everyday

def life(pages: list[dict]) -> list[dict]:
    """Scout's answers are already written short (life.SYSTEM); keep one label word and at most two fragments."""
    out = []
    for p in pages:
        g = {**p, "kicker": (p.get("kicker") or "").split("·")[0].strip() or None, "lines": [l for l in p.get("lines") or []][:2],
             "subhead": None if p.get("subhead") == "More" else p.get("subhead")}  # "More" is what the dots already say
        if (p.get("footer") or "").count("price it"):
            g["footer"] = (p["footer"].split("·")[0].strip() or None)
            g["action"] = "price"
        out.append(g)
    return out
