"""Glance cards for the glasses: one label, at most one hero, a short title and line; details spoken."""

from app.services import glance


def _card(verdict="BUY", ref=58.0, offer=None, ask=None, conf=0.95, cond=None):
    return {"card": {"name": "Charizard ex", "number": "199", "set_total": "165", "set_name": "151"},
            "recommendation": {"verdict": verdict}, "market": {"reference_price_usd": ref}, "offer": offer,
            "asking_price": ask, "identification": {"confidence": conf}, "condition": cond or {}}


def test_card_scan_leads_with_the_price():
    p = glance.card_scan(_card(ask=42.0))
    assert p[0]["kicker"] == "BUY" and p[0]["hero"] == "$58" and p[0]["headline"] == "Charizard ex"
    assert p[0]["lines"] == ["Asking $42"] and p[0]["accent"] == "green"
    assert "about $58" in glance.card_spoken(_card()) and "Good buy" in glance.card_spoken(_card())


def test_card_offer_and_condition_pages():
    r = _card("NEGOTIATE", offer={"opening": 40.0, "target": 45.0, "maximum": 50.0},
              cond={"grade_estimate": "NM", "centering": {"lr": "55/45", "psa_cap": "PSA 9"}})
    p = glance.card_scan(r)
    assert [x["kicker"] for x in p] == ["OFFER", "OFFER", "CONDITION"] and p[1]["hero"] == "$40"
    assert p[2]["lines"] == ["55/45 · PSA 9 max"] and p[0]["footer"] == "1/3"
    assert "Open at $40" in glance.card_spoken(r) and p[2]["headline"] == "Near Mint"
    assert len(glance.card_scan({**r, "asking_price": 30.0})) == 2  # asking under target: no offer card


def test_no_card_and_no_price():
    assert glance.card_scan({"card": None})[0]["layout"] == "error"
    p = glance.card_scan(_card("UNSURE", ref=None))
    assert p[0]["kicker"] == "CARD" and p[0]["hero"] is None


def test_item_scan_hero_is_resale():
    r = {"item": {"brand": "Pyrex", "model": "Butterprint bowl", "flags": ["Chip on rim"]},
         "deal": {"verdict": "BUY", "est_resale": 38.0, "buy_price": 8.0, "profit": 21.5},
         "comps": {"stats": {"n": 12, "p25": 30.0, "p75": 45.0}}}
    p = glance.item_scan(r)
    assert p[0]["hero"] == "~$38" and p[0]["headline"] == "Pyrex Butterprint bowl" and p[0]["lines"] == ["Tag $8 · +$22"]
    assert p[1]["lines"] == ["Most $30–$45"] and p[2]["kicker"] == "HEADS UP" and p[2]["headline"] == "Chip on rim"
    assert "profit" in glance.item_spoken(r)


def test_lines_stay_short_and_whole_words():
    p = glance.page("Look", "A very long name that goes on and on forever", line="this line is much too long for a glance")
    assert len(p["headline"]) <= glance.TITLE and len(p["lines"][0]) <= glance.LINE and p["lines"][0].endswith("…")
    assert not p["lines"][0][:-1].endswith(" ")


def test_life_keeps_two_fragments_and_offers_price_it():
    pages = [{"headline": "Pyrex bowl", "kicker": "LOOK · SPARK", "lines": ["a", "b", "c"], "footer": "1/2 · say “price it” for eBay value"}]
    g = glance.life(pages)[0]
    assert g["kicker"] == "LOOK" and g["lines"] == ["a", "b"] and g["footer"] == "1/2" and g["action"] == "price"


def test_listing_gate():
    g = glance.listing({"title": "Charizard ex 199/165 Pokemon 151", "price": 64.99})
    assert g["layout"] == "confirm" and g["hero"] == "$65" and g["kicker"] == "LIST ON EBAY?"


def test_shelf_leads_with_the_most_valuable_find():
    def f(brand, resale, verdict="BUY", where=None, profit=None):
        return {"item": {"brand": brand}, "where": where, "deal": {"verdict": verdict, "est_resale": resale, "profit": profit}}
    found = [f("LEGO", 126.0), f("Le Creuset", 183.0, where="top left", profit=135.0), f("Nintendo", 114.0, "MAYBE"),
             f("Mug", 6.0, "PASS")]
    p = glance.aisle(found)
    assert p[0]["kicker"] == "BEST OF 4" and p[0]["hero"] == "~$183" and p[0]["headline"] == "Le Creuset"
    assert p[0]["lines"] == ["Top left · +$135"] and p[1]["layout"] == "list" and p[1]["lines"][0].startswith("Le Creuset\t")
    s = glance.aisle_spoken(found)
    assert s.startswith("Best on this shelf is the Le Creuset, top left, about $183") and "2 more worth a look" in s
    assert glance.aisle([f("Mug", 6.0, "PASS")])[0]["headline"] == "Nothing worth it"


def test_names_skip_null_words():
    assert glance._short_name({"brand": "Lodge", "model": "null", "what": "skillet"}) == "Lodge"
    assert glance._short_name({"brand": "unknown", "model": None, "what": "cast iron skillet"}) == "cast iron skillet"


def test_unsure_card_gives_no_price():
    r = {"card": {"name": "Pikachu", "number": "HGSS03"}, "identification": {"confidence": 0.55},
         "market": {"reference_price_usd": 60.15}, "recommendation": {"verdict": "NEGOTIATE"},
         "offer": {"opening": 20, "maximum": 30, "target": 25}}
    pages = glance.card_scan(r)
    assert len(pages) == 1 and pages[0]["kicker"] == "NOT SURE" and pages[0]["hero"] is None
    assert "which printing" in glance.card_spoken(r)
