"""Thrift / any-item logic (pure functions; no network)."""

from app.services import items, listings


def _comp(median, n=20):
    return {"stats": {"n": n, "floor": median * 0.6, "p25": median * 0.8, "median": median, "p75": median * 1.2},
            "items": [], "image_search_agreement": 0.8}


def test_flip_math_buy_needs_3x_and_dollar_floor():
    it = {"confidence": 0.9, "est_weight_lb": 2}
    d = items.flip_math(it, _comp(100), 8)
    assert d["verdict"] == "BUY" and d["est_resale"] == 85.0 and d["profit"] > 15
    thin = items.flip_math(it, _comp(30), 8)
    assert thin["verdict"] in ("MAYBE", "PASS")
    assert items.flip_math(it, _comp(100, n=2), 8)["verdict"] == "UNSURE"  # too few comps


def test_flip_math_without_price_tag_gives_max_buy():
    d = items.flip_math({"confidence": 0.9}, _comp(100), None)
    assert d["verdict"] == "CHECK" and 0 < d["max_buy"] < d["net_after_fees"]


def test_unclear_identity_is_unsure_even_if_profitable():
    assert items.flip_math({"confidence": 0.3}, _comp(200), 5)["verdict"] == "UNSURE"


def test_risk_flags():
    assert items.risk_flags({"what": "bowl", "flags": ["no_missing_parts", "chip on rim", "No damage"]}) == ["chip on rim"]
    assert any("counterfeit" in f for f in items.risk_flags({"brand": "Coach", "what": "handbag"}))
    assert any("powers on" in f for f in items.risk_flags({"brand": "Nintendo", "what": "game console"}))
    assert items.risk_flags({"brand": "Pyrex", "what": "mixing bowl"}) == []


def test_ship_estimate_steps_up_with_weight():
    assert items.ship_estimate(0.5) < items.ship_estimate(4) < items.ship_estimate(15)


def test_item_title_is_factual_and_80_chars():
    it = {"brand": "Pyrex", "model": "402", "what": "mixing bowl", "attributes": ["Pattern: Butterprint", "Color: Turquoise", "Size: 1.5 Qt"]}
    t = listings.item_title(it)
    assert t.startswith("Pyrex 402 mixing bowl") and "Butterprint" in t and len(t) <= 80
    assert listings.item_title({"brand": None, "model": None, "what": "film camera", "attributes": []}) == "film camera"


def test_package_for_weight_classes():
    assert listings.package_for(0.4)["l"] == 10 and listings.package_for(8)["l"] == 16
    assert listings.package_for(2.6)["weight_lb"] == 2.5


def test_item_xml_uses_category_condition_and_package():
    f = {"kind": "item", "title": "Pyrex mixing bowl", "description": "<p>x</p>", "category_id": "13925", "condition_id": "3000",
         "price": 39.99, "floor": 33.0, "shipping": "calculated", "package": listings.package_for(3.2), "specifics": [("Brand", "Pyrex")],
         "sku": "cardscout-test"}
    xml = listings.item_xml(f, ["https://i.ebayimg.com/x.jpg"])
    assert "<CategoryID>13925</CategoryID>" in xml and "<ConditionID>3000</ConditionID>" in xml
    assert "ConditionDescriptors" not in xml and "<WeightMajor unit=\"lbs\">3</WeightMajor>" in xml
    assert "247407044024" not in xml


def test_clean_boxes_removes_loops_parts_stickers_and_boards():
    raw = ([[523, 565, 934, 880], [523, 880, 934, 950]] * 6            # repetition loop
           + [[584, 174, 919, 440], [600, 200, 700, 300]]               # item + a part inside it
           + [[777, 875, 860, 924]]                                     # price sticker (tiny)
           + [[0, 740, 1000, 790]]                                      # shelf board (thin strip)
           + [[68, 648, 380, 888]])
    out = items.clean_boxes(raw)
    assert [523, 565, 934, 880] in out and [584, 174, 919, 440] in out and [68, 648, 380, 888] in out
    assert [600, 200, 700, 300] not in out and [777, 875, 860, 924] not in out and [0, 740, 1000, 790] not in out
    assert len(out) == len({tuple(b) for b in out}) <= 4


def test_parse_boxes_ignores_digits_in_labels():
    from app.services.local_llm import parse_boxes
    txt = '[{"label":"N64 console","bbox":[64, 69, 645, 380]}, {"label":"Polaroid SX-70","bbox":[439,524,657,933]}, [10,20,30,40]]'
    assert parse_boxes(txt) == [[64, 69, 645, 380], [439, 524, 657, 933], [10, 20, 30, 40]]
    assert parse_boxes("<think>[1,2,3,4]</think>[5, 6, 7, 8]") == [[5, 6, 7, 8]]


def test_item_key_groups_same_product():
    a = {"brand": "Nintendo", "model": "N64", "what": "game console"}
    b = {"brand": "nintendo ", "model": "n-64", "what": "console bundle"}
    c = {"brand": "Pyrex", "model": None, "what": "mixing bowl"}
    assert items.item_key(a) == items.item_key(b) != items.item_key(c)
    assert items.item_key({"brand": None, "model": None, "what": "Mixing Bowl"}) == "|mixingbowl"


def test_assign_tags_moves_sticker_price_to_nearest_item():
    bose = ({"box": [45, 652, 399, 778]}, {"what": "clock radio", "brand": "Bose", "price_tag_usd": 25.0})
    corning = ({"box": [687, 561, 1089, 973]}, {"what": "casserole dish", "brand": "CorningWare", "price_tag_usd": 8})
    sticker = ({"box": [133, 790, 415, 856]}, {"what": "price sticker", "brand": None, "price_tag_usd": 9})
    out = items.assign_tags([bose, corning, sticker])
    assert len(out) == 2  # the sticker is not an item
    assert out[0][1]["price_tag_usd"] == 9 and out[0][1]["price_tag_source"] == "sticker"
    assert out[1][1]["price_tag_usd"] == 8  # untouched


def test_assign_tags_ignores_far_away_stickers_and_branded_items():
    item = ({"box": [0, 0, 100, 100]}, {"what": "mug", "brand": "Starbucks", "price_tag_usd": None})
    far = ({"box": [900, 900, 950, 950]}, {"what": "price tag", "brand": None, "price_tag_usd": 3})
    branded = ({"box": [100, 0, 200, 100]}, {"what": "gift tag set", "brand": "Hallmark", "price_tag_usd": 2})
    out = items.assign_tags([item, far, branded])
    assert len(out) == 2 and out[0][1]["price_tag_usd"] is None


async def test_verify_tags_drops_invented_and_keeps_seen(monkeypatch):
    import asyncio

    calls = []

    async def fake_verify(crop):
        calls.append(crop)
        return (False, None) if crop == b"coach" else (True, 9.0)

    monkeypatch.setattr(items, "verify_tag", fake_verify)
    coach = ({"jpeg": b"coach"}, {"what": "bag", "brand": "Coach", "price_tag_usd": 125.0})
    bose = ({"jpeg": b"bose"}, {"what": "radio", "brand": "Bose", "price_tag_usd": 25.0})
    stickered = ({"jpeg": b"x"}, {"what": "mug", "brand": "Fiesta", "price_tag_usd": 4.0, "price_tag_source": "sticker"})
    untagged = ({"jpeg": b"y"}, {"what": "bowl", "brand": "Pyrex", "price_tag_usd": None})
    await items.verify_tags([coach, bose, stickered, untagged], asyncio.Semaphore(4))
    assert coach[1]["price_tag_usd"] is None and bose[1]["price_tag_usd"] == 9.0
    assert stickered[1]["price_tag_usd"] == 4.0 and calls == [b"coach", b"bose"]  # only unverified prices are checked


# ---------------------------------------------------------------- visual consensus (look-alike listings name the item)

PYREX_TITLES = ["Vintage Pyrex Butterprint Amish 402 Mixing Bowl 1.5 Qt Turquoise on White",
                "Butterprint Turquoise by Pyrex 8” Mixing Bowl #403", "Vintage Pyrex Amish Butterprint Bowl #403 USA",
                "Pyrex Amish Butterprint White Turquoise Mixing Bowl #403 2.5Qt Farmer Rooster",
                "Pyrex 2.5 Qt Mixing Bowl #402 Turquoise Blue Amish Butterprint Ovenware Vintage",
                "Vintage Pyrex Turquoise Blue Amish Butterprint 403 Mixing Bowl",
                "Pyrex Butterprint 403 Mixing Bowl 2.5 Qt Turquoise Amish Vintage 2 1/2 Quart",
                "Pyrex 403 White Turquoise Glass Mixing Bowl Amish Butterprint Vintage 1960s"]


def test_visual_consensus_fixes_a_misread_pattern():
    item = {"brand": "Pyrex", "model": "Harvest", "what": "mixing bowl", "search_query": "Pyrex Harvest mixing bowl 2.5 qt",
            "confidence": 0.5}
    cons = items.visual_consensus(item, [{"title": t} for t in PYREX_TITLES])
    assert cons and "Butterprint" in cons["words"] and cons["drop"] == ["harvest"]
    items.apply_consensus(item, cons)
    q = item["search_query"]
    assert q.startswith("Pyrex ") and "Butterprint" in q and "Mixing Bowl" in q and "Harvest" not in q
    assert "qt" not in q.lower().split() and "2.5" not in q
    assert item["confidence"] >= 0.8 and item["consensus"]["support"] == 8


def test_no_consensus_when_lookalikes_are_other_brands():
    item = {"brand": "Pyrex", "search_query": "Pyrex bowl"}
    assert items.visual_consensus(item, [{"title": "Anchor Hocking Fire King bowl jadeite"}] * 10) is None
    assert items.visual_consensus(item, [{"title": t} for t in PYREX_TITLES[:3]]) is None  # too few to trust


def test_consensus_keeps_listing_order_model_numbers_and_one_brand():
    titles = ["LEGO Star Wars Millennium Falcon 75257 Complete", "LEGO Star Wars 75257 Millennium Falcon with figures",
              "Lego Star Wars Millennium Falcon set 75257", "LEGO Star Wars: Millennium Falcon (75257) retired",
              "LEGO Star Wars Millennium Falcon Building Kit", "Star Wars LEGO Millennium Falcon 75257 used",
              "LEGO Star Wars Millennium Falcon 75257 no box"]
    item = {"brand": "LEGO", "search_query": "LEGO 75257 Millennium Falcon LEGO"}
    cons = items.visual_consensus(item, [{"title": t} for t in titles])
    items.apply_consensus(item, cons)
    assert item["search_query"] == "LEGO Star Wars Millennium Falcon 75257"


def test_null_words_are_not_brands():
    out = {"brand": "null", "model": "Unknown", "what": "pitcher"}
    items._clean_nulls(out)
    assert out["brand"] is None and out["model"] is None


def test_brand_from_lookalikes():
    titles = [{"title": t} for t in ["Nintendo 64 Controller Grey OEM", "Nintendo 64 N64 controller tested",
                                     "Nintendo N64 Controller Black", "Official Nintendo 64 Controller NUS-005",
                                     "Nintendo 64 Controller Atomic Purple", "Nintendo 64 controller gray works",
                                     "Nintendo 64 Controller N64 OEM"]]
    assert items.brand_from_lookalikes({"what": "controller"}, titles) == "Nintendo"
    mixed = [{"title": t} for t in ["Fiesta pitcher", "Homer Laughlin pitcher", "Vintage pitcher pink", "Pitcher ceramic",
                                    "Fiestaware disc pitcher", "Pink pitcher 2qt"]]
    assert items.brand_from_lookalikes({"what": "pitcher"}, mixed) is None  # no agreement on a brand


def test_lookalikes_overrule_a_contradicted_brand_and_merge_brand_spellings():
    lc = [{"title": t} for t in ["Le Creuset Signature Dutch Oven 5.5 qt Marseille", "Le Creuset Round Dutch Oven Blue 26",
                                 "Le Creuset Enameled Cast Iron Dutch Oven", "Le Creuset 4.5qt Round French Oven Blue",
                                 "Le Creuset Dutch Oven Caribbean Blue", "Le Creuset Signature Round Dutch Oven",
                                 "Le Creuset Cast Iron Dutch Oven #24"]]
    it = {"brand": "Lodge", "what": "Dutch oven"}
    items.check_brand(it, lc)
    assert it["brand"] == "Le Creuset" and it["brand_read"] == "Lodge"
    fiesta = [{"title": t} for t in ["Fiesta Disc Pitcher Rose", "Fiestaware Disc Pitcher Pink", "Fiesta pitcher retired color",
                                     "Fiestaware Rose Disc Water Pitcher", "Fiesta Disc pitcher 67 oz", "Fiesta Rose pitcher HLC"]]
    it = {"brand": None, "what": "pitcher"}
    items.check_brand(it, fiesta)
    assert it["brand"] == "Fiesta"


def test_lookalikes_overrule_an_unsupported_brand():
    from app.services import items
    looks = [{"title": t} for t in ["Mary Kay Let's Shop Pedestal Mug", "Girl Talk Pedestal Mug by Mary Kay", "Mary Kay Girlfriends Mug",
                                    "Kent Pottery Shopaholic Mug", "Mary Kay Seminar 2002 Mug", "Mary Kay Let's Primp Mug",
                                    "Hallmark Shopping Mug", "Mary Kay Pedestal Coffee Mug", "Lolita Wine Caddy"]]
    assert items.brand_overruled({"brand": "Michael Kors", "what": "mug"}, looks) == "Mary"
    assert items.brand_overruled({"brand": "Mary Kay", "what": "mug"}, looks) is None  # the read brand is supported


def test_shelf_boxes_parse_the_detect_format_even_cut_off():
    from app.services import items
    text = ('```json\n[{"bbox_2d": [100, 200, 300, 500], "label": "Netgear router box"}, {"bbox_2d": ["400,200,600,520"], '
            '"label": "calculator"}, {"bbox_2d": [700, 100, 9')
    boxes = [[int(float(v)) for v in m.groups()] for m in items.BBOX_RE.finditer(text)]
    assert boxes == [[100, 200, 300, 500], [400, 200, 600, 520]]


async def test_not_an_item_gets_no_price(monkeypatch):
    from app.services import items, local_llm, barcode

    async def ident(photo, quick=False):
        return {"is_item": False, "what": "phone screen", "brand": None, "search_query": "phone screen", "confidence": 0.9}
    async def focus(photo, source=None):
        return None
    async def nobc(photo):
        return None
    async def never(*a, **k):
        raise AssertionError("no comps search for a non-item")
    async def image(photo):  # the image search starts alongside the read (speed) and is cancelled
        return []
    monkeypatch.setattr(items, "identify_local", ident)
    monkeypatch.setattr(local_llm, "focus_item", focus)
    monkeypatch.setattr(barcode, "identify", nobc)
    monkeypatch.setattr(items, "_browse_image", image)
    monkeypatch.setattr(items, "_browse", never)
    r = await items.scan_item(b"x", use_claude=False)
    assert r["deal"]["est_resale"] is None and r["comps"]["stats"]["n"] == 0


def test_bot_token_is_masked_in_http_logs(monkeypatch):
    import logging
    from app.services import telegram
    s = telegram.get_settings()
    monkeypatch.setattr(s, "telegram_bot_token", "123:SECRET")
    rec = logging.LogRecord("httpx", logging.INFO, "", 0, 'HTTP Request: %s %s', ("POST", "https://api.telegram.org/bot123:SECRET/sendMessage"), None)
    telegram._HideToken().filter(rec)
    assert "SECRET" not in rec.getMessage()


def test_overrule_never_picks_a_generic_word():
    from app.services import items
    looks = [{"title": t} for t in ["Display Glass Watch Face Crystal", "display glass replacement", "Display Glass for Fitbit",
                                    "Display Glass Screen", "display glass lens", "Display Glass 38mm", "Glass display case"] * 2]
    assert items.brand_overruled({"brand": "DODGE", "what": "watch"}, looks) is None


def test_screens_are_not_items():
    from app.services import items
    assert items.NOT_ITEM.search("phone screen showing Card Scout app (not a thrift item)")
    assert items.NOT_ITEM.search("smartphone screen showing Card Scout app (not a resale item)")
    assert not items.NOT_ITEM.search("Bose SoundDock portable speaker")
    assert not items.NOT_ITEM.search("TV stand")


def test_shelf_labels_go_to_the_item_in_their_column():
    # a 2000x1500 retail shelf; item boxes in pixels, labels in 0-1000
    deck = ({"box": [700, 300, 900, 800]}, {"what": "commander deck", "brand": "Magic: The Gathering", "model": "Fallout",
                                             "price_tag_usd": 29.0})  # the crop read a neighbour's label
    pack = ({"box": [1200, 100, 1400, 400]}, {"what": "booster pack", "brand": "Kayou", "model": "Naruto"})
    wheel = ({"box": [0, 900, 300, 1400]}, {"what": "racing wheel", "brand": "Logitech", "price_tag_usd": 29.0})
    labels = [{"box": [370, 545, 440, 575], "price": 59.99, "text": "Magic Fallout Commander"},  # shelf edge under the deck
              {"box": [380, 170, 430, 195], "price": 34.99, "text": ""},  # the rail above the deck: the shelf above's
              {"box": [620, 30, 680, 60], "price": 3.97, "text": ""},  # hook label above the pack
              {"box": [380, 545, 430, 570], "price": 44.99, "text": "Wizards Marvel Wakanda"}]  # wrong words: skipped
    n = items.assign_shelf_labels([deck, pack, wheel], labels, 2000, 1500)
    assert n == 2
    assert deck[1]["price_tag_usd"] == 59.99 and deck[1]["price_tag_source"] == "shelf label"
    assert pack[1]["price_tag_usd"] == 3.97
    assert wheel[1]["price_tag_usd"] is None  # no label in its column: the crop's $29 was a neighbour's


def test_label_reply_is_parsed():
    text = ('```json\n[{"bbox_2d": [100, 520, 160, 560], "price": 19.99, "text": "Kayou Winx Collector"},\n'
            '{"bbox_2d": [300, 520, 360, 560], "price": "$4.97"}]\n```')
    got = [(m.group(2), m.group(3)) for m in items.LABEL_RE.finditer(text)]
    assert got == [("19.99", "Kayou Winx Collector"), ("4.97", None)]


def test_retail_guard_turns_too_good_new_stock_into_a_check():
    d = items.flip_math({"confidence": 0.9, "est_weight_lb": 1}, _comp(200), 30)
    assert d["verdict"] == "BUY" and items.retail_guard(d)["verdict"] == "CHECK"
    fair = items.flip_math({"confidence": 0.9, "est_weight_lb": 1}, _comp(100), 50)
    assert items.retail_guard(fair) == fair  # under 2x: left alone


def test_own_name_words_do_not_exclude_comps():
    assert items._excluded("MTG Star Trek Bundle Sealed", "magic star trek bundle") is False
    assert items._excluded("Lot of 3 MTG Star Trek Bundles", "magic star trek bundle") is True
    assert items._excluded("Bose Wave bundle w/ CDs", "bose wave music system") is True


def test_a_maker_name_alone_does_not_match_a_label():
    prism = {"brand": None, "model": "PRISM Nintendo Switch 2", "what": "screen protector"}
    assert items._label_contradicts("Nintendo Joy-Con (L/R)", prism)
    assert not items._label_contradicts("Nintendo Switch", prism)  # nothing specific to go on
    assert not items._label_contradicts("Nintendo Switch Travel Case", {"model": "Switch 2 Travel Kit", "what": "travel kit"})


def test_stickers_on_items_do_not_make_a_retail_shelf():
    boxes = [[0, 0, 400, 500], [500, 0, 900, 500]]
    stickers = [{"box": [300, 400, 350, 440], "price": 4}, {"box": [800, 400, 850, 440], "price": 7},
                {"box": [310, 300, 360, 340], "price": 2}]
    rails = [{"box": [100, 520, 160, 550], "price": 19.99}, {"box": [600, 520, 660, 550], "price": 9.99},
             {"box": [700, 520, 760, 550], "price": 4.99}]
    assert not items.is_retail_shelf(stickers, boxes)
    assert items.is_retail_shelf(rails, boxes)
    assert not items.is_retail_shelf(rails[:2], boxes)  # too few to tell


def test_funko_named_from_its_box_text():
    zero = {"brand": "Funko", "model": "Pop", "what": "Funko Pop vinyl figure (boxed)", "key_text": ["ZERO", "71", "GLITTER", "Disney"],
            "search_query": "Funko Pop vinyl figure"}
    items.name_funko(zero)
    assert zero["model"] == "Zero Glitter Disney #71" and zero["search_query"] == "Funko Pop Zero Glitter Disney 71"
    sweet = {"brand": "Funko", "model": "Pop", "what": "Funko Pop vinyl figure", "key_text": ["SWEET", "1774", "$9.99", "POP!"]}
    items.name_funko(sweet)
    assert sweet["model"] == "Sweet #1774"
    named = {"brand": "Funko", "model": "Pocahontas #1017", "what": "Funko Pop figure", "key_text": ["POCAHONTAS", "1017"]}
    items.name_funko(named)
    assert named["model"] == "Pocahontas #1017"  # already named: untouched
    mug = {"brand": "Pyrex", "model": None, "what": "mixing bowl", "key_text": ["443", "2.5 QT"]}
    items.name_funko(mug)
    assert mug["model"] is None  # not a Funko
    art = {"brand": None, "model": None, "what": "Pop Art print", "key_text": ["WARHOL", "1962"]}
    items.name_funko(art)
    assert art["model"] is None


def test_small_boxed_figures_survive_box_cleaning():
    funko = [[688, 170, 762, 331], [758, 165, 818, 321]]  # two ~1% boxes side by side on a dense wall
    assert all(b in items.clean_boxes(funko) for b in funko)


def test_tile_boxes_map_back_to_the_whole_photo():
    assert items._untile((0.0, 0.45, 1.0, 1.0), [100, 0, 200, 1000]) == [100, 450, 200, 1000]
    assert items._untile((0.45, 0.0, 1.0, 0.55), [0, 0, 1000, 1000]) == [450, 0, 1000, 550]


async def test_dense_shelves_get_a_second_look_in_quarters(monkeypatch):
    calls = []

    async def fake_detect(photo, regions=None):
        calls.append(regions)
        n = 14 if regions is None else 2
        return [[i * 60, 0 if regions is None else 600, i * 60 + 50, 300 if regions is None else 900] for i in range(n)]

    monkeypatch.setattr(items, "_detect", fake_detect)
    boxes = await items._item_boxes(b"")
    assert calls == [None, items.QUARTERS] and len(boxes) == 16
    calls.clear()

    async def sparse(photo, regions=None):
        calls.append(regions)
        return [[0, 0, 400, 400], [500, 0, 900, 400]]

    monkeypatch.setattr(items, "_detect", sparse)
    assert len(await items._item_boxes(b"")) == 2 and calls == [None]  # big items are never cut into quarters
