"""Builds the HUD pages for the 600x600 monocular display. Short lines, max six per page."""

ACCENT = {"BUY": "green", "NEGOTIATE": "amber", "PASS": "red", "UNSURE": "blue"}
MAX_LINE = 34
SHORT_SRC = {"TCGplayer": "TCGp", "Cardmarket": "CM", "PriceCharting": "PC", "eBay": "eBay"}
SHORT_TYPE = {"market": "mkt", "trend": "trend", "average_sale_30d": "30d avg", "ungraded": "raw",
              "ask_floor": "ask low", "ask_median": "ask med"}
SHORT_VARIANT = {"holofoil": "holo", "reverse-holofoil": "rev", "foil/reverse": "foil", "1st-edition-holofoil": "1st holo",
                 "1st-edition": "1st", "normal": ""}


def _clip(s: str, n: int = MAX_LINE) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _money(v: float | None) -> str:
    if v is None:
        return "—"
    return f"${v:,.0f}" if v >= 100 else f"${v:,.2f}"


def message(headline: str, lines: list[str] | None = None, accent: str = "blue", footer: str | None = None) -> dict:
    return {"layout": "message", "headline": _clip(headline, 28), "subhead": None,
            "lines": [_clip(l) for l in (lines or [])][:6], "verdict": None, "accent": accent, "footer": footer}


def error(headline: str, lines: list[str] | None = None) -> dict:
    return {**message(headline, lines, "red"), "layout": "error"}


def build_pages(r: dict) -> list[dict]:
    card = r.get("card")
    rec = r.get("recommendation") or {}
    verdict = rec.get("verdict", "UNSURE")
    accent = ACCENT.get(verdict, "blue")
    offer = r.get("offer")
    market = r.get("market") or {}
    cond = r.get("condition") or {}
    comps = r.get("comps") or {}
    fixture = any(p.get("is_fixture") for p in market.get("sources", [])) or r.get("identification", {}).get("method", "").startswith("fixture")
    pages: list[dict] = []

    if not card:
        pages.append(error("Card not identified", [_clip(e) for e in (r.get("errors") or ["Try again: fill the frame, avoid glare"])[:3]]))
        return pages

    sub = " · ".join(x for x in [card.get("set_name"), f"#{card['number']}" + (f"/{card['set_total']}" if card.get("set_total") else "") if card.get("number") else None, card.get("variant")] if x)
    main = [f"Market {_money(market.get('reference_price_usd'))}"]
    if offer:
        main.append(f"Open {_money(offer['opening'])}  Target {_money(offer['target'])}")
        main.append(f"Max {_money(offer['maximum'])}")
    if r.get("asking_price") is not None:
        main.append(f"Asking {_money(r['asking_price'])}")
    if cond.get("grade_estimate") and cond["grade_estimate"] != "unknown":
        main.append(f"Cond ~{cond['grade_estimate']} ({cond.get('confidence', 0):.0%})")
    conf = (r.get("identification") or {}).get("confidence", 0)
    if conf < 0.7:
        main.append(f"ID confidence {conf:.0%} — verify")
    pages.append({"layout": "scan_result", "headline": _clip(card.get("name") or "?", 28), "subhead": _clip(sub, 40),
                  "lines": [_clip(l) for l in main][:6], "verdict": verdict, "accent": accent,
                  "footer": "TEST FIXTURE DATA" if fixture else None})

    if rec.get("summary"):
        pages.append({"layout": "message", "headline": verdict, "subhead": rec.get("generated_by"),
                      "lines": [_clip(rec["summary"], 110)] + [_clip("• " + t) for t in rec.get("talking_points", [])[:3]],
                      "verdict": verdict, "accent": accent, "footer": None})

    price_lines = []
    for p in market.get("sources", []):
        if p["price_type"] in SHORT_TYPE:
            src = SHORT_SRC.get(p["source"].split(" ")[0], p["source"][:6])
            var = "" if p["source"].startswith("eBay") else SHORT_VARIANT.get(p.get("variant") or "", "")
            if p.get("currency") == "USD":
                val = _money(p["price"])
            else:
                sym = "€" if p.get("currency") == "EUR" else p.get("currency", "") + " "
                val = f"{sym}{p['price']:,.0f}" if p["price"] >= 100 else f"{sym}{p['price']:,.2f}"
                if p.get("price_usd"):
                    val += f" ({_money(p['price_usd'])})"
            price_lines.append(" ".join(x for x in (src, SHORT_TYPE[p["price_type"]], var) if x) + ": " + val)
    pages.append(message("Prices", price_lines[:6] or ["No market price available"], "blue",
                         footer=_clip(market.get("reference_basis") or "", 60) or None))

    cl = [f"Estimate {cond.get('grade_estimate', 'unknown')} ({cond.get('confidence', 0):.0%})"]
    ctr = cond.get("centering")
    if ctr:
        cl.append(f"Centering {ctr['lr']} L/R {ctr['tb']} T/B")
        cl.append(f"Centering allows up to {ctr['psa_cap']}")
    cl += [f"• {i}" for i in (cond.get("issues") or [])[:4]]
    if cond.get("notes"):
        cl.append(cond["notes"])
    pages.append(message("Condition", cl, "blue"))

    items = comps.get("items") or []
    def comp_line(i: dict) -> str:
        val = _money(i["price"]) if i["currency"] == "USD" else ("€" if i["currency"] == "EUR" else i["currency"] + " ") + f"{i['price']:,.0f}"
        if i["kind"] == "sold":
            return f"Sold {val} {(i.get('sold_at') or '')[:10]}"
        if i["kind"] == "aggregate_sold_average":
            period = next((p for p in ("7-day", "30-day", "all-time") if p in i["title"]), "")
            foil = " foil" if "foil" in i["title"] else ""
            return f"CM {period} avg sale{foil}: {val}"
        return f"Listed {val}"

    comp_lines = [comp_line(i) for i in items[:5]]
    pages.append(message("Comps", comp_lines or ["No comparable sales"], "blue",
                         footer=_clip(comps.get("reason") or "", 60) or None))
    n = len(pages)
    for i, p in enumerate(pages):
        tag = f"{i + 1}/{n}"
        p["footer"] = f"{tag} · {p['footer']}" if p.get("footer") else tag
    return pages
