"""Scan reports to Telegram: the full analysis of every real card, deal and shelf scan, posted to the wearer's group.

The glasses show a glance; this is the long version to read later or at the table: the photo, market value and where it
comes from, comps, the offer ladder for cards, and similar eBay listings with links. Only scans from the glasses or the
phone are posted (`telegram_sources`), never eval/e2e runs. Sending never blocks or fails a scan: it runs in the
background after the result is saved, and errors are only logged. The bot token lives in .env, never in the repo.
"""

import asyncio
import html
import re
import logging
from urllib.parse import quote_plus

import httpx

from ..config import get_settings
from . import http

log = logging.getLogger(__name__)


class _HideToken(logging.Filter):
    """httpx logs every request URL, and Telegram's URL carries the bot token: mask it in the API logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        token = get_settings().telegram_bot_token
        if token and token in str(record.args):
            record.args = tuple(str(a).replace(token, "***") for a in record.args) if isinstance(record.args, tuple) else record.args
        return True


logging.getLogger("httpx").addFilter(_HideToken())

API = "https://api.telegram.org/bot{token}/{method}"
CAPTION = 1024  # Telegram's photo caption limit; the report itself goes in a message (4096)
_tasks: set[asyncio.Task] = set()


def enabled(source: str | None = None) -> bool:
    s = get_settings()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        return False
    return source is None or source in {x.strip() for x in s.telegram_sources.split(",") if x.strip()}


def report_later(kind: str, result: dict, source: str | None, photo: bytes | None = None) -> None:
    """Post the report in the background ("card", "item" or "aisle"); a no-op when off or for test sources."""
    if not enabled(source):
        return
    t = asyncio.create_task(_report(kind, result, photo))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _report(kind: str, result: dict, photo: bytes | None) -> None:
    try:
        title, body = {"card": card_report, "item": item_report, "aisle": aisle_report}[kind](result)
        if photo:
            await send_photo(photo, title)
        await send_message(body if photo else title + "\n\n" + body)
    except Exception:
        log.exception("telegram report failed")


async def _call(method: str, **kw) -> dict:
    s = get_settings()
    r = await http.client().post(API.format(token=s.telegram_bot_token, method=method), timeout=30, **kw)
    moved = r.json().get("parameters", {}).get("migrate_to_chat_id") if r.status_code == 400 else None
    if moved:
        # the group became a supergroup (new id): follow it for this run and say so; .env needs the new id
        log.warning("telegram group moved to %s: set TELEGRAM_CHAT_ID", moved)
        s.telegram_chat_id = str(moved)
        for part in ("json", "data"):
            if part in kw:
                kw[part] = {**kw[part], "chat_id": str(moved)}
        r = await http.client().post(API.format(token=s.telegram_bot_token, method=method), timeout=30, **kw)
    if r.status_code != 200:
        # the token is in the URL: log Telegram's description, never the request
        raise httpx.HTTPStatusError(f"telegram {method}: {r.status_code} {r.text[:200]}", request=r.request, response=r)
    return r.json()


async def send_message(text: str) -> dict:
    return await _call("sendMessage", json={"chat_id": get_settings().telegram_chat_id, "text": text[:4096],
                                            "parse_mode": "HTML", "disable_web_page_preview": True})


async def send_photo(photo: bytes, caption: str) -> dict:
    return await _call("sendPhoto", data={"chat_id": get_settings().telegram_chat_id, "caption": caption[:CAPTION],
                                          "parse_mode": "HTML"},
                       files={"photo": ("scan.jpg", photo, "image/jpeg")})


# ---------------------------------------------------------------------------------------------------- formatting
# Layout: a photo with a two-line caption (what it is, verdict and price), then one message of short sections, each a
# bold header and price-first lines, separated by blank lines. Long explanations go in a collapsed "Details" quote.

def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _usd(v) -> str:
    """$4.50, $58, $1,240: cents only where they matter."""
    if v is None:
        return "—"
    return f"${v:,.0f}" if abs(v) >= 100 else f"${v:,.2f}".replace(".00", "")


def _short(s: str | None, n: int = 42) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _link(title: str, url: str | None, n: int = 42) -> str:
    t = _e(_short(title or "listing", n))
    return f'<a href="{_e(url)}">{t}</a>' if url else t


def _section(header: str, rows: list[str]) -> str:
    return f"<b>{header}</b>\n" + "\n".join(rows) if rows else ""


def _details(text: str) -> str:
    return f"<blockquote expandable>{_e(text)}</blockquote>" if text else ""


def _listings(items: list[dict], k: int = 4) -> list[str]:
    return [f"{_usd(it.get('price'))} · {_link(it.get('title'), it.get('url'))}" for it in items[:k]]


def _join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def _sold_link(q: str) -> str:
    """eBay's own sold search, opened by the wearer (no API, no quota): the comps resellers trust."""
    return f"https://www.ebay.com/sch/i.html?_nkw={quote_plus(q)}&LH_Sold=1&LH_Complete=1"


VERDICT = {"BUY": "🟢 BUY", "NEGOTIATE": "🟡 OFFER", "MAYBE": "🟡 MAYBE", "PASS": "🔴 PASS", "UNSURE": "⚪ UNSURE",
           "CHECK": "🔵 CHECK"}


def _verdict(v: str | None) -> str:
    return VERDICT.get(v or "", _e(v or ""))


def card_report(r: dict) -> tuple[str, str]:
    card = r.get("card")
    if not card:
        return "🃏 <b>Card not identified</b>", "\n".join(f"• {_e(e)}" for e in r.get("errors") or []) or "No match."
    ident, market = r.get("identification") or {}, r.get("market") or {}
    rec, off, cond = r.get("recommendation") or {}, r.get("offer"), r.get("condition") or {}
    num = f"{card.get('number')}/{card.get('set_total')}" if card.get("set_total") else (card.get("number") or "")
    ref, conf = market.get("reference_price_usd"), float(ident.get("confidence") or 0)
    sub = " · ".join(_e(x) for x in (card.get("set_name"), num, card.get("variant")) if x)
    sold = _link("🔎 Check sold on eBay", _sold_link(f"{card.get('name')} {num}".strip()), 60)
    title = f"🃏 <b>{_e(card.get('name'))}</b>\n{sub}\n\n{_verdict(rec.get('verdict'))}   <b>{_usd(ref)}</b>\n{sold}"

    head = [f"{_verdict(rec.get('verdict'))}   Market <b>{_usd(ref)}</b>"]
    if r.get("asking_price") is not None:
        head.append(f"Asking {_usd(r['asking_price'])}")
    if rec.get("summary"):
        head.append(f"<i>{_e(rec['summary'])}</i>")
    if conf < 0.7:
        alts = ", ".join(f"#{_e(a.get('number'))}" for a in (ident.get("alternatives") or [])[:3] if isinstance(a, dict))
        head.append(f"⚠️ <b>Not sure of the printing</b> ({conf:.0%}) — check the number" + (f". Also: {alts}" if alts else ""))

    offer = []
    if off:
        offer = [f"Open <b>{_usd(off.get('opening'))}</b>   ›   aim {_usd(off.get('target'))}   ›   max {_usd(off.get('maximum'))}"]

    value = []
    for src in market.get("sources") or []:
        if src.get("price_usd") is not None and src.get("price_type") in ("market", "low"):  # the tiers people quote
            label = f"{src.get('source', '').split(' (')[0]} {src['price_type']}"
            value.append(f"{_usd(src['price_usd'])} · {_link(label, src.get('url'))}")
    for c in ((r.get("comps") or {}).get("items") or [])[:2]:
        cur = c.get("currency") or "USD"
        price = _usd(c.get("price")) if cur == "USD" else f"€{c.get('price'):,.0f}" if cur == "EUR" else f"{c.get('price')} {_e(cur)}"
        value.append(f"{price} · {_link(_comp_label(c.get('title')), c.get('url'))}")

    asks = market.get("ebay_asks") or {}
    similar = _listings(asks.get("items") or [])
    if similar and asks.get("suspect"):
        similar.append("<i>Some look like reprints or proxies</i>")

    grade, cen = cond.get("grade_estimate"), cond.get("centering") or {}
    condition = []
    if grade and grade != "unknown":
        condition.append(_e(grade))
    if cen.get("psa_cap"):
        condition.append(f"Centering {_e(cen.get('lr'))} · {_e(cen.get('tb'))}  →  {_e(cen.get('psa_cap'))} max")

    body = _join(
        f"🃏 <b>{_e(card.get('name'))}</b>\n{sub}\n{sold}",
        "\n".join(head),
        _section("💰 OFFER", offer),
        _section("📊 MARKET VALUE", value),
        _section(f"🛒 SIMILAR ON EBAY  ·  {asks.get('n')} active, median {_usd(asks.get('median'))}"
                 if asks.get("n") else "🛒 SIMILAR ON EBAY", similar),
        _section("🔍 CONDITION", condition),
        _details("\n".join(x for x in (market.get("reference_basis"), (off or {}).get("basis"),
                                       f"ID {conf:.0%} via {ident.get('method')}") if x)),
    )
    return title, body


def _comp_label(title: str | None) -> str:
    """"Cardmarket average sale price, 30-day (normal)" -> "Cardmarket 30-day avg"."""
    t = title or ""
    m = re.match(r"(\w+) average sale price, ([\w-]+)", t)
    return f"{m.group(1)} {m.group(2)} avg" if m else t


def _item_name(it: dict) -> str:
    return " ".join(x for x in (it.get("brand"), it.get("model")) if x) or it.get("what") or "Item"


def item_report(r: dict) -> tuple[str, str]:
    it, deal, comps = r.get("item") or {}, r.get("deal") or {}, r.get("comps") or {}
    st = comps.get("stats") or {}
    name = _e(_item_name(it))
    sold = _link("🔎 Check sold on eBay", _sold_link(comps.get("query") or _item_name(it)), 60)
    title = (f"🏷️ <b>{name}</b>\n{_e(it.get('what') or '')}\n\n{_verdict(deal.get('verdict'))}   "
             f"<b>~{_usd(deal.get('est_resale'))}</b>\n{sold}")

    head = [f"{_verdict(deal.get('verdict'))}   Resale <b>~{_usd(deal.get('est_resale'))}</b>"]
    if deal.get("reason"):
        head.append(f"<i>{_e(deal['reason'])}</i>")

    math = []
    if deal.get("buy_price") is not None and deal.get("profit") is not None:
        math.append(f"Tag {_usd(deal['buy_price'])}   ›   profit <b>{_usd(deal['profit'])}</b>")
    if deal.get("max_buy"):
        math.append(f"Pay at most <b>{_usd(deal['max_buy'])}</b>")
    if deal.get("net_after_fees") is not None:
        math.append(f"<i>Nets {_usd(deal['net_after_fees'])} after {_usd(deal.get('fees'))} fees and {_usd(deal.get('shipping_est'))} shipping</i>")

    comp = []
    if st.get("n"):
        comp = [f"{st['n']} active asks (incl. shipping)",
                f"Low {_usd(st.get('floor'))}  ·  Mid {_usd(st.get('p25'))}–{_usd(st.get('p75'))}  ·  Median {_usd(st.get('median'))}"]
    warn = [f"⚠️ {_e(f)}" for f in (it.get("flags") or [])[:3]]
    body = _join(
        f"🏷️ <b>{name}</b>\n{_e(it.get('what') or '')}" + (f" · {_e(it['condition'].replace('_', ' '))}" if it.get("condition") else "")
        + f"\n{sold}",
        "\n".join(head),
        _section("💵 FLIP MATH", math),
        _section("📊 COMPS", comp),
        _section("🛒 SIMILAR LISTINGS", _listings(comps.get("items") or [])),
        "\n".join(warn),
        _details(deal.get("basis") or ""),
    )
    return title, body


def aisle_report(r: dict) -> tuple[str, str]:
    found = r.get("items") or []
    good = sorted([f for f in found if (f.get("deal") or {}).get("est_resale")],
                  key=lambda f: -(f["deal"]["est_resale"] or 0))
    best = good[0] if good else None
    title = f"🛒 <b>Shelf · {len(found)} items</b>" + (
        f"\n\nBest: <b>{_e(_item_name(best['item']))}</b>   ~{_usd(best['deal']['est_resale'])}" if best else "")
    blocks = []
    for i, f in enumerate(good[:6], 1):
        d, st = f["deal"], (f.get("comps") or {}).get("stats") or {}
        q = (f.get("comps") or {}).get("query") or _item_name(f["item"])
        rows = [f"{i}. <b>{_e(_item_name(f['item']))}</b>  ·  {_link('sold', _sold_link(q))}",
                f"{_verdict(d.get('verdict'))}   ~{_usd(d['est_resale'])}" + (f"   ·   {_e(f['where'])}" if f.get("where") else "")]
        if d.get("buy_price") is not None:
            rows.append(f"Tag {_usd(d['buy_price'])}  →  profit <b>{_usd(d.get('profit'))}</b>")
        if st.get("n"):
            rows.append(f"{st['n']} asks · median {_usd(st.get('median'))}")
        rows += _listings(((f.get("comps") or {}).get("items") or []), 2)
        blocks.append("\n".join(rows))
    unpriced = [f for f in found if f not in good]
    rest = ("<i>Not priced: " + ", ".join(_e(_item_name(f.get("item") or {})) for f in unpriced[:8]) + "</i>") if unpriced else ""
    return title, _join(f"🛒 <b>Shelf · {len(found)} items</b>", *blocks, rest)
