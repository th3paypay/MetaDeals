"""Voice command intents. Speech-to-text happens on the device; this parses the transcript."""

import re

PRICE_RE = re.compile(r"\$?\s*(\d{1,6}(?:[.,]\d{1,2})?)\s*(?:dollars|bucks|usd)?")

INTENTS: list[tuple[str, re.Pattern]] = [
    # live captions / conversation translation (the phone streams the mic while they run)
    ("captions_stop", re.compile(r"\b(?:stop|end|turn off|close|hide) (?:the )?(?:captions?|subtitles|translat\w*|listening)\b|\bcaptions? off\b")),
    ("captions_start", re.compile(r"\b(?:live )?captions?(?: on)?\b|\bsubtitles?\b|\btranslate (?:this |the )?(?:conversation|what (?:they|she|he)(?:'re| are|'s| is)? say\w*|for me)\b"
                                  r"|\bwhat (?:are|is) (?:they|she|he) saying\b|\btranslate to \w+\b|\blive translat")),
    # mode switch, checked first so "scan mode" is not read as "scan"
    ("set_mode", re.compile(r"\b(?:deals?|deal hunting|cards?|card scan(?:ning)?|scan(?:ning)?|ebay|selling|flip(?:ping)?|everyday|life|normal|scout|assistant)\s+mode\b"
                            r"|\bswitch (?:to )?(?:deals?|cards?|ebay|selling|everyday|life|normal|scout)\b|\bswitch modes?\b|\bchange modes?\b|^\s*switch\s*$")),
    # eBay listing flow (checked first so "list it for 40" is not read as an asking price)
    ("approve_listing", re.compile(r"^\s*approve[.!]?\s*$")),
    ("cancel_listing", re.compile(r"\b(cancel|never ?mind|don'?t list|scrap (?:it|that))\b")),
    ("list_item", re.compile(r"\b(list (?:it|this|that|on ebay)|sell (?:it|this) on ebay|post (?:it|this) on ebay)\b")),
    ("set_list_price", re.compile(r"\b(set price|list price|price to|^price)\b")),
    ("set_floor", re.compile(r"\b(floor|lowest|minimum offer|auto ?decline)\b")),
    ("set_condition", re.compile(r"\bcondition\s+(nm|lp|mp|near mint|lightly played|moderately played)\b")),
    ("set_weight", re.compile(r"\bweight\s+(\d+(?:\.\d+)?)\s*(?:pounds?|lbs?)?\b")),
    ("scan_item", re.compile(r"\b(scan|check|price) (?:this |the |that )?(item|thing|product|one)\b")),
    ("scan_aisle", re.compile(r"\b(scan|check|price) (?:the |this |that )?(aisle|shelf|shelves|rack|bin|whole (?:aisle|shelf))\b")),
    ("set_shipping", re.compile(r"\b(free shipping|calculated shipping|buyer pays shipping)\b")),
    ("ebay_offers", re.compile(r"\b(any offers|best offers|offers on ebay|pending offers|my offers)\b")),
    ("ebay_listings", re.compile(r"\b(my listings|active listings|how many listings|ebay listings)\b")),
    ("ebay_sales", re.compile(r"\b(sales|what sold|sold this|orders)\b")),
    ("scan_multi", re.compile(r"\b(scan|check|price) (?:the |this |my )?(binder|page|table|spread|whole table|all (?:the |these )?cards)\b")),
    ("set_asking_price", re.compile(r"\b(asking|ask|wants?|price is|selling (?:it )?for|they want|offer(?:ed)? at|listed at)\b")),
    ("scan", re.compile(r"\b(scan|what'?s this|check (?:this|the) card|price check|identify|look at this|capture)\b")),
    ("history", re.compile(r"\b(history|last (?:\d+ )?scans?|previous|recent)\b")),
    ("repeat", re.compile(r"\b(repeat|again|say that|show (?:it|that) again)\b")),
    ("next_page", re.compile(r"\b(next|more|details|swipe)\b")),
    ("help", re.compile(r"\b(help|commands|what can i say)\b")),
]


def parse(text: str) -> dict:
    t = text.lower().strip()
    for intent, pat in INTENTS:
        if pat.search(t):
            price = None
            extra = None
            if intent in ("list_item", "set_list_price", "set_floor"):
                m = PRICE_RE.search(t[pat.search(t).end():])
                price = float(m.group(1).replace(",", ".")) if m else None
                if intent != "list_item" and price is None:
                    continue
            elif intent == "set_condition":
                word = pat.search(t).group(1)
                extra = {"near mint": "NM", "lightly played": "LP", "moderately played": "MP"}.get(word, word.upper())
            elif intent == "set_weight":
                extra = float(pat.search(t).group(1))
            elif intent == "captions_start":
                m = re.search(r"\b(?:to|into) (english|spanish|french|german|italian|portuguese|japanese|korean|chinese|vietnamese)\b", t)
                extra = {"english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
                         "japanese": "ja", "korean": "ko", "chinese": "zh", "vietnamese": "vi"}[m.group(1)] if m else "en"
            elif intent == "set_mode":
                extra = ("life" if re.search(r"everyday|life|normal|scout|assistant", t) else
                         "deals" if re.search(r"deal|card|scan|ebay|sell|flip", t) else "toggle")
            elif intent == "set_shipping":
                extra = "free" if "free" in t else "calculated"
            if intent == "set_asking_price":
                m = PRICE_RE.search(t[pat.search(t).end():]) or PRICE_RE.search(t)
                if m:
                    price = float(m.group(1).replace(",", "."))
                else:
                    continue
            return {"intent": intent, "asking_price": price, "value": extra}
    # A bare number ("forty five" won't parse; "45" will) is treated as an asking price.
    m = re.fullmatch(r"\$?\s*(\d{1,6}(?:\.\d{1,2})?)\s*(?:dollars|bucks)?", t)
    if m:
        return {"intent": "set_asking_price", "asking_price": float(m.group(1)), "value": None}
    return {"intent": "unknown", "asking_price": None, "value": None}


HELP_LINES = ["\"Everyday mode\" · swipe home to switch", "\"Scan\" · \"Scan item\" · \"Scan the aisle\"", "\"Scan the binder\" · \"Next\"", "\"List it\" — eBay preview", "\"Approve\" / \"Cancel\"",
              "\"Price 50\" · \"Floor 40\"", "\"My listings\" · \"Any offers\"", "\"History\" · \"Repeat\""]
