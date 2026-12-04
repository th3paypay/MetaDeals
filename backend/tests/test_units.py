import pytest

from app.services import display, offer, pipeline, voice
from app.services.catalog import _num
from app.services.pricing import choose_reference


def test_offer_math_and_ordering():
    o = offer.calculate_offer(100.0, "NM", condition_confidence=1.0, identification_confidence=1.0,
                              fee_rate=0.13, fixed_cost=1.0, target_margin=0.3, minimum_margin=0.15, opening_discount=0.2)
    net = 100 * 0.87 - 1.0  # 86
    assert o["inputs"]["net_after_fees"] == pytest.approx(net)
    assert o["maximum"] == pytest.approx(73.0)  # floor(86 * 0.85 = 73.1)
    assert o["target"] == pytest.approx(60.0)  # floor(86 * 0.7 = 60.2)
    assert o["opening"] == pytest.approx(48.0)  # floor(60.2 * 0.8 = 48.16)
    assert o["opening"] <= o["target"] <= o["maximum"]


def test_offer_uncertainty_and_condition_reduce_max():
    sure = offer.calculate_offer(200.0, "NM", 1.0, 1.0)
    unsure_id = offer.calculate_offer(200.0, "NM", 1.0, 0.5)
    worse = offer.calculate_offer(200.0, "HP", 1.0, 1.0)
    assert unsure_id["maximum"] < sure["maximum"]
    assert worse["maximum"] < sure["maximum"]


def test_offer_cheap_card_is_bulk():
    o = offer.calculate_offer(0.50, "NM", 1.0, 1.0)
    assert o["maximum"] == 0
    assert offer.rule_verdict(o, 0.25, 1.0)[0] == "PASS"


@pytest.mark.parametrize("asking,expected", [(None, "NEGOTIATE"), (10, "BUY"), (65, "NEGOTIATE"), (500, "PASS")])
def test_rule_verdicts(asking, expected):
    o = offer.calculate_offer(100.0, "NM", 1.0, 1.0)
    assert offer.rule_verdict(o, asking, 0.9)[0] == expected


def test_rule_verdict_unsure_on_low_identity_or_no_price():
    o = offer.calculate_offer(100.0, "NM", 1.0, 1.0)
    assert offer.rule_verdict(o, 10, 0.3)[0] == "UNSURE"
    assert offer.rule_verdict(None, 10, 0.9)[0] == "UNSURE"


@pytest.mark.parametrize("text,intent,price", [
    ("asking 45", "set_asking_price", 45.0),
    ("they want $120 for it", "set_asking_price", 120.0),
    ("he's selling it for 32.50 dollars", "set_asking_price", 32.5),
    ("40", "set_asking_price", 40.0),
    ("scan this", "scan", None),
    ("what's this card", "scan", None),
    ("show history", "history", None),
    ("next", "next_page", None),
    ("repeat that", "repeat", None),
    ("help", "help", None),
    ("banana", "unknown", None),
])
def test_voice_intents(text, intent, price):
    r = voice.parse(text)
    assert r["intent"] == intent
    assert r["asking_price"] == price


@pytest.mark.parametrize("hint,expected", [
    ("Charizard 4/102", {"name": "Charizard", "number": "4", "set_total": "102", "set_name": None}),
    ("Umbreon VMAX 215/203 Evolving Skies", {"name": "Umbreon VMAX", "number": "215", "set_total": "203", "set_name": "Evolving Skies"}),
    ("Pikachu #58", {"name": "Pikachu", "number": "58", "set_total": None, "set_name": None}),
    ("Charizard ex TG05/TG30", {"name": "Charizard ex", "number": "TG05", "set_total": "TG30", "set_name": None}),
    ("Mewtwo", {"name": "Mewtwo", "number": None, "set_total": None, "set_name": None}),
])
def test_parse_hint(hint, expected):
    assert pipeline.parse_hint(hint) == expected


def test_collector_number_normalisation():
    assert _num("004") == "4"
    assert _num("TG05") == "tg5"
    assert _num("SWSH050") == "swsh50"


def test_reference_prefers_matching_variant():
    sources = [
        {"source": "TCGplayer (via TCGdex)", "price_type": "market", "variant": "normal", "price_usd": 5.0, "updated_at": "t"},
        {"source": "TCGplayer (via TCGdex)", "price_type": "market", "variant": "reverse-holofoil", "price_usd": 9.0, "updated_at": "t"},
    ]
    assert choose_reference(sources, "reverse_holo")[0] == 9.0
    assert choose_reference(sources, "normal")[0] == 5.0
    assert choose_reference([], None) == (None, None)


def test_display_pages_fit_hud():
    result = {
        "card": {"name": "Charizard", "set_name": "Base Set", "number": "4", "set_total": 102, "variant": "holo"},
        "recommendation": {"verdict": "BUY", "summary": "Good deal " * 20, "talking_points": ["a", "b", "c", "d"]},
        "offer": {"opening": 300, "target": 400, "maximum": 500},
        "market": {"reference_price_usd": 978.94, "sources": [], "reference_basis": "x"},
        "condition": {"grade_estimate": "LP", "confidence": 0.7, "issues": ["edge wear"] * 6, "notes": "n"},
        "comps": {"items": [], "reason": "none"},
        "identification": {"confidence": 0.9, "method": "claude_vision"},
        "asking_price": 350,
    }
    pages = display.build_pages(result)
    assert pages[0]["verdict"] == "BUY" and pages[0]["accent"] == "green"
    for p in pages:
        assert len(p["lines"]) <= 6
        assert all(len(l) <= 110 for l in p["lines"])
        assert p["footer"].startswith(f"{pages.index(p) + 1}/{len(pages)}")


def _r(cid, name, num, sim):
    return {"catalog_id": cid, "name": name, "number": num, "sim": sim}


def test_index_decision_name_agrees_is_confident():
    from app.services.pipeline import _decide_index
    res = {"global": [_r("base1-4", "Charizard", "4", 0.95), _r("base4-4", "Charizard", "4", 0.86)],
           "same_name": [_r("base1-4", "Charizard", "4", 0.95), _r("base4-4", "Charizard", "4", 0.86)]}
    ranked, conf = _decide_index(res, {"4"}, {"name": "Charizard"})
    assert ranked[0]["catalog_id"] == "base1-4" and conf >= 0.9


def test_index_decision_name_conflict_escalates():
    from app.services.pipeline import _decide_index
    q = {"name": "Charizard"}
    res = {"global": [_r("ex3-100", "Charizard ☆", "100", 0.94), _r("base1-4", "Charizard", "4", 0.85)],
           "same_name": [_r("base1-4", "Charizard", "4", 0.85), _r("base4-4", "Charizard", "4", 0.80)]}
    _, conf = _decide_index(res, set(), q)
    assert conf <= 0.6 and q["name_conflict"]["image_prefers"] == "Charizard ☆"


def test_index_decision_unknown_name_capped_below_escalation():
    from app.services.pipeline import _decide_index
    res = {"global": [_r("xy12-11", "Charizard", "11", 0.97), _r("xy2-12", "Charizard", "12", 0.80)], "same_name": []}
    ranked, conf = _decide_index(res, set(), {"name": "Charizrd"})
    assert ranked[0]["catalog_id"] == "xy12-11" and conf <= 0.7


def test_index_decision_near_tie_uses_number_read():
    from app.services.pipeline import _decide_index
    res = {"global": [_r("sm1-138", "Lurantis GX", "138", 0.91), _r("sm1-15", "Lurantis GX", "15", 0.905)],
           "same_name": [_r("sm1-15", "Lurantis GX", "15", 0.91), _r("sm1-138", "Lurantis GX", "138", 0.905)]}
    ranked, conf = _decide_index(res, {"138"}, {"name": "Lurantis GX"})
    assert ranked[0]["catalog_id"] == "sm1-138" and conf >= 0.95


def test_two_name_only_reads_are_not_independent_agreement():
    # glasses, Dec 2: dim Base Set Pikachu; both reads said only "Pikachu" and landed on a weak image match
    weak = {"name": "Pikachu", "number": None, "image_match": {"top_sim": 0.7379, "margin": 0.0021}}
    promo = {"catalog_id": "hgssp-HGSS03", "number": "HGSS03"}
    assert not pipeline._independent(weak, {"name": "Pikachu", "number": None}, promo)
    assert not pipeline._independent(weak, {"name": "Pikachu", "number": "58"}, promo)  # read a number, not this one
    assert pipeline._independent(weak, {"name": "Pikachu", "number": "58"}, {"catalog_id": "base1-58", "number": "58"})
    strong = {"name": "Pikachu", "number": None, "image_match": {"top_sim": 0.93, "margin": 0.06}}
    assert pipeline._independent(strong, {"name": "Pikachu"}, promo)


def test_text_fits_tells_pikachu_printings_apart():
    base = {"hp": 40, "attacks": [{"name": "Gnaw"}, {"name": "Thunder Jolt"}]}
    promo = {"hp": 70, "attacks": [{"name": "Recharge"}, {"name": "Thunderbolt"}]}
    assert pipeline._text_fits(["Gnaw", "Thunder Jolt"], "40", base)
    assert pipeline._text_fits(["Gnaw", "Thunder Jolf"], None, base)  # a letter misread
    assert not pipeline._text_fits(["Gnaw", "Thunder Jolt"], "40", promo)
    assert not pipeline._text_fits(["Gnaw"], "70", base)


async def test_text_filter_narrows_same_name(monkeypatch):
    recs = {"hgssp-HGSS03": {"hp": 70, "attacks": [{"name": "Recharge"}, {"name": "Thunderbolt"}]},
            "base1-58": {"hp": 40, "attacks": [{"name": "Gnaw"}, {"name": "Thunder Jolt"}]},
            "dpp-DP16": {"hp": 60, "attacks": [{"name": "Thunder Shock"}]}}

    async def get_card(cid, fresh=False):
        return recs[cid]
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    same = [{"catalog_id": c, "name": "Pikachu", "number": "1", "sim": s}
            for c, s in (("hgssp-HGSS03", 0.763), ("dpp-DP16", 0.757), ("base1-58", 0.755))]
    res, n = await pipeline._text_filter({"global": same, "same_name": same, "same_name_all": same},
                                         {"attacks": ["Gnaw", "Thunder Jolt"], "hp": "40"}, {})
    assert n == 1 and res["same_name"][0]["catalog_id"] == "base1-58"


async def test_text_filter_survives_one_misread_attack(monkeypatch):
    recs = {"ecard1-62": {"hp": 70, "attacks": [{"name": "Overrun"}, {"name": "Flame Tail"}]},
            "hgss4-8": {"hp": 80, "attacks": [{"name": "Flare"}, {"name": "Fire Spin"}]}}

    async def get_card(cid, fresh=False):
        return recs[cid]
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    same = [{"catalog_id": c, "name": "Rapidash", "number": "1", "sim": s} for c, s in (("hgss4-8", 0.7), ("ecard1-62", 0.69))]
    res, n = await pipeline._text_filter({"global": same, "same_name": same, "same_name_all": same},
                                         {"attacks": ["Rotating Flame", "Flame Tail"], "hp": "70"}, {})
    assert n == 1 and res["same_name"][0]["catalog_id"] == "ecard1-62"


async def test_locate_card_reads_the_box_not_the_key(monkeypatch):
    import io
    from PIL import Image
    from app.services import local_llm

    async def chat(messages, max_tokens=0):
        return {"content": '```json\n[\n\t{"bbox_2d": [500, 400, 700, 700], "label": "trading card"}\n]\n```'}, {}
    monkeypatch.setattr(local_llm, "chat", chat)
    buf = io.BytesIO()
    Image.new("RGB", (1000, 1000)).save(buf, "JPEG")
    crop = await local_llm.locate_card(buf.getvalue())
    assert Image.open(io.BytesIO(crop)).size == (200, 300)


async def test_text_filter_finds_the_suffix_the_read_dropped(monkeypatch):
    recs = {"swsh4-170": {"hp": 190, "attacks": [{"name": "Thunder Shock"}]},
            "swsh4-44": {"hp": 310, "attacks": [{"name": "G-Max Volt Tackle"}]}}

    async def get_card(cid, fresh=False):
        return recs[cid]
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    same = [{"catalog_id": "swsh4-170", "name": "Pikachu V", "number": "170", "sim": 0.88}]
    fam = same + [{"catalog_id": "swsh4-44", "name": "Pikachu VMAX", "number": "44", "sim": 0.86}]
    q = {"name": "Pikachu V"}
    res, n = await pipeline._text_filter({"global": same, "same_name": same, "same_name_all": same, "family_all": fam},
                                         {"attacks": ["G-Max Volt Tackle"], "hp": "310"}, q)
    assert n == 1 and res["same_name"][0]["catalog_id"] == "swsh4-44" and q["name"] == "Pikachu VMAX"


def test_base_name_strips_card_suffixes():
    from app.services.matcher import base_name
    assert base_name("Pikachu VMAX") == base_name("Pikachu V") == base_name("Pikachu ex") == base_name("Pikachu") == "pikachu"
    assert base_name("Dragapult ex") == "dragapult" and base_name("Charizard GX") == "charizard"


def test_text_confirms_only_full_hp_and_attack_fits_with_agreeing_picture():
    ranked = [{"catalog_id": "xy1-5"}]
    q = {"text_match": {"hp": "120", "attacks": ["Poison Jab", "Flash Needle"], "fit": ["xy1-5"]}, "image_match": {"top_sim": 0.77}}
    assert pipeline._text_confirms(q, ranked)
    assert not pipeline._text_confirms({**q, "image_match": {"top_sim": 0.44}}, ranked)  # the picture disagrees
    assert not pipeline._text_confirms({**q, "text_match": {**q["text_match"], "partial": True}}, ranked)  # one attack misread
    assert not pipeline._text_confirms({**q, "text_match": {**q["text_match"], "fit": ["a", "b", "c", "xy1-5"]}}, ranked)
    assert not pipeline._text_confirms({**q, "text_match": {**q["text_match"], "hp": None}}, ranked)


async def test_text_filter_puts_the_read_number_first(monkeypatch):
    recs = {f"s-{n}": {"hp": 200, "attacks": [{"name": "Topaz Bolt"}]} for n in (247, 219, 57, 238, 277, 179)}

    async def get_card(cid, fresh=False):
        return recs[cid]
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    same = [{"catalog_id": f"s-{n}", "name": "Pikachu ex", "number": str(n), "sim": 0.9 - i * 0.01}
            for i, n in enumerate((247, 219, 57, 238, 277, 179))] + [{"catalog_id": "x-1", "name": "Pikachu ex", "number": "1", "sim": 0.5}]
    recs["x-1"] = {"hp": 60, "attacks": [{"name": "Gnaw"}]}
    res, n = await pipeline._text_filter({"global": same, "same_name": same[:6], "same_name_all": same},
                                         {"attacks": ["Topaz Bolt"], "hp": "200", "number": "179"}, {})
    assert res["same_name"][0]["catalog_id"] == "s-179"
    res, _ = await pipeline._text_filter({"global": same, "same_name": same[:6], "same_name_all": same},
                                         {"attacks": ["Topaz Bolt"], "hp": "200", "number": "200"}, {})  # the HP, not a number
    assert res["same_name"][0]["catalog_id"] == "s-247"


async def test_text_filter_uses_the_set_size_for_same_number_reprints(monkeypatch):
    recs = {"base4-15": {"hp": 100, "attacks": [{"name": "Solarbeam"}], "set": {"cardCount": {"official": 130}}},
            "base1-15": {"hp": 100, "attacks": [{"name": "Solarbeam"}], "set": {"cardCount": {"official": 102}}},
            "ex1-1": {"hp": 150, "attacks": [{"name": "Vine"}], "set": {"cardCount": {"official": 100}}}}

    async def get_card(cid, fresh=False):
        return recs[cid]
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    same = [{"catalog_id": c, "name": "Venusaur", "number": n, "sim": s}
            for c, n, s in (("base4-15", "15", 0.91), ("base1-15", "15", 0.905), ("ex1-1", "1", 0.6))]
    res, n = await pipeline._text_filter({"global": same, "same_name": same, "same_name_all": same},
                                         {"attacks": ["Solarbeam"], "hp": "100", "number": "15", "set_total": "102"}, {})
    assert res["same_name"][0]["catalog_id"] == "base1-15"


async def test_twin_number_needs_backing(monkeypatch):
    async def get_card(cid, fresh=False):
        return {"set": {"cardCount": {"official": {"base4-12": 130, "base2-7": 64}[cid]}}}
    monkeypatch.setattr(pipeline.catalog, "get_card", get_card)
    ranked = [{"catalog_id": "base4-12", "name": "Nidoqueen", "number": "12", "score": 0.946},
              {"catalog_id": "base2-7", "name": "Nidoqueen", "number": "7", "score": 0.947}]
    assert not await pipeline._number_backed({"number": "12", "set_total": "64"}, ranked)  # invented number, wrong set
    assert await pipeline._number_backed({"number": "12", "set_total": "130"}, ranked)
    assert await pipeline._number_backed({"number": "12", "zoom_number": "12/1"}, ranked)  # two reads agree
    assert await pipeline._number_backed({"number": "12"}, ranked[:1])  # no twin: nothing to back
