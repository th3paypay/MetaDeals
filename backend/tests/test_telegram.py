from app.services import telegram

CARD = {
    "id": "s1", "asking_price": 40.0,
    "card": {"name": "Pikachu", "set_name": "Base Set", "number": "58", "set_total": 102, "variant": "normal"},
    "identification": {"confidence": 0.92, "method": "local_vision", "alternatives": []},
    "market": {"reference_price_usd": 112.65, "reference_basis": "TCGplayer market (shadowless red cheeks)",
               "sources": [{"source": "TCGplayer", "price_type": "market", "price_usd": 112.65, "url": "https://t.example/1"}],
               "ebay_asks": {"n": 12, "floor": 60.0, "median": 120.0,
                             "items": [{"title": "Pikachu 58/102 <Shadowless>", "price": 99.0, "url": "https://e.example/1"}]}},
    "comps": {"items": [{"title": "Cardmarket avg", "price": 80.0, "currency": "EUR", "url": "https://c.example/1"}]},
    "offer": {"opening": 55.0, "target": 70.0, "maximum": 85.0, "basis": "after fees"},
    "recommendation": {"verdict": "NEGOTIATE", "summary": "Worth an offer.", "talking_points": ["Edge wear"]},
    "condition": {"grade_estimate": "LP", "centering": {"lr": "55/45", "tb": "60/40", "psa_cap": "PSA 9"}},
}


def test_card_report_has_value_offer_and_listings():
    title, body = telegram.card_report(CARD)
    assert "Pikachu" in title and "$113" in title and "OFFER" in title
    assert "Open <b>$55</b>" in body and "max $85" in body
    assert "SIMILAR ON EBAY" in body and "&lt;Shadowless&gt;" in body  # titles are HTML-escaped
    assert "LH_Sold=1" in body  # the wearer's own sold check
    assert "Not sure" not in body


def test_unsure_card_says_so():
    _, body = telegram.card_report({**CARD, "identification": {"confidence": 0.4, "method": "local_vision",
                                                              "alternatives": [{"name": "Pikachu", "number": "87"}]}})
    assert "Not sure of the printing" in body and "#87" in body and "40%" in body


def test_item_and_shelf_reports():
    item = {"item": {"brand": "Bose", "model": "Wave Music", "what": "clock radio", "flags": ["test it powers on"]},
            "deal": {"verdict": "BUY", "est_resale": 241.82, "buy_price": 9, "profit": 188.82, "max_buy": 98.91,
                     "fees": 35.0, "shipping_est": 9.0, "net_after_fees": 197.82, "basis": "median ask"},
            "comps": {"query": "Bose Wave", "stats": {"n": 88, "floor": 90.0, "p25": 208.0, "median": 284.5, "p75": 350.0},
                      "items": [{"title": "Bose Wave Music System", "price": 199.0, "url": "https://e.example/2"}]}}
    title, body = telegram.item_report(item)
    assert "Bose Wave Music" in title and "$242" in title and "$189" in body and "88 active asks" in body
    t2, b2 = telegram.aisle_report({"items": [{**item, "where": "bottom left"},
                                             {"item": {"what": "mug"}, "deal": {"verdict": "UNSURE"}}]})
    assert "2 items" in t2 and "Best: <b>Bose Wave Music</b>" in t2 and "Not priced: mug" in b2
    assert "\n\n" in b2  # sections are spaced apart


def test_only_real_sources_are_posted(monkeypatch):
    s = telegram.get_settings()
    monkeypatch.setattr(s, "telegram_bot_token", "x")
    monkeypatch.setattr(s, "telegram_chat_id", "1")
    assert telegram.enabled("glasses") and telegram.enabled("phone")
    assert not telegram.enabled("eval") and not telegram.enabled("e2e") and not telegram.enabled("simulator")
    monkeypatch.setattr(s, "telegram_bot_token", "")
    assert not telegram.enabled("glasses")


def test_sold_link_is_in_every_caption():
    t, _ = telegram.card_report(CARD)
    assert "LH_Sold=1" in t and "Check sold on eBay" in t
    item = {"item": {"brand": "Bose", "model": "Wave Music", "what": "clock radio"},
            "deal": {"verdict": "BUY", "est_resale": 241.82}, "comps": {"query": "Bose Wave Music", "stats": {}}}
    t2, b2 = telegram.item_report(item)
    assert "LH_Sold=1" in t2 and "_nkw=Bose+Wave+Music" in t2 and "LH_Sold=1" in b2.split("\n\n")[0]
    _, b3 = telegram.aisle_report({"items": [{**item, "where": "top shelf"}]})
    assert "LH_Sold=1" in b3
