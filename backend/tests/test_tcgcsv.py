"""TCGCSV: index building, card matching, and pricing while TCGdex is down. Data shaped like tcgcsv.com's (fixtures)."""

import httpx
import respx

from app.services import catalog, ebay, pricing, tcgcsv

GROUPS = [{"groupId": 2848, "name": "SWSH07: Evolving Skies"}, {"groupId": 23237, "name": "SV: Scarlet & Violet 151"},
          {"groupId": 604, "name": "Base Set"}, {"groupId": 999, "name": "Celebrations: Classic Collection"}]


def _prod(pid, name, number, rarity="Secret Rare"):
    return {"productId": pid, "name": name, "cleanName": name, "url": f"https://www.tcgplayer.com/product/{pid}",
            "extendedData": [{"name": "Number", "value": number}, {"name": "Rarity", "value": rarity}]}


PRODUCTS = {
    2848: [_prod(1, "Umbreon VMAX (Alternate Art Secret)", "215/203"), _prod(2, "Umbreon VMAX", "095/203"),
           {"productId": 3, "name": "Evolving Skies Booster Box", "extendedData": []}],
    23237: [_prod(10, "Charizard ex", "199/165")],
    604: [_prod(20, "Charizard", "4/102", "Holo Rare")],
    999: [_prod(30, "Charizard", "4/102", "Classic Collection")],
}
PRICES = {
    2848: [{"productId": 1, "subTypeName": "Holofoil", "marketPrice": 2105.5, "lowPrice": 1950.0, "midPrice": 2150.0},
           {"productId": 2, "subTypeName": "Holofoil", "marketPrice": 12.4}, {"productId": 3, "subTypeName": "Normal", "marketPrice": 300}],
    23237: [{"productId": 10, "subTypeName": "Holofoil", "marketPrice": 240.0}],
    604: [{"productId": 20, "subTypeName": "Unlimited Holofoil", "marketPrice": 410.0},
          {"productId": 20, "subTypeName": "1st Edition Holofoil", "marketPrice": 9800.0}],
    999: [{"productId": 30, "subTypeName": "Holofoil", "marketPrice": 95.0}],
}
IDX = tcgcsv.build_index(GROUPS, PRODUCTS, PRICES)


def test_index_skips_sealed_product_and_normalises_numbers():
    assert IDX["cards"] == 5 and "95" in IDX["by_num"] and "215" in IDX["by_num"]
    assert tcgcsv.num_key("TG05/TG30") == ("TG5", "TG30") and tcgcsv.num_key("025") == ("25", None)
    assert tcgcsv.set_code("SWSH07") == tcgcsv.set_code("swsh7") == "swsh7"


def test_match_by_set_code_name_and_total():
    e = tcgcsv.match({"name": "Umbreon VMAX", "number": "215", "set_id": "swsh7"}, IDX)  # offline record: set id only
    assert e["pid"] == 1 and e["prices"][0]["market"] == 2105.5
    assert tcgcsv.match({"name": "Charizard ex", "number": "199", "set_name": "151", "set_total": 165}, IDX)["pid"] == 10
    # same card reprinted: Base Set vs Celebrations are told apart by the set name
    assert tcgcsv.match({"name": "Charizard", "number": "4", "set_name": "Base Set", "set_total": 102}, IDX)["pid"] == 20
    # no set evidence and the number+name exists in two sets: refuse to guess
    assert tcgcsv.match({"name": "Charizard", "number": "4"}, IDX) is None
    assert tcgcsv.match({"name": "Pikachu", "number": "215", "set_id": "swsh7"}, IDX) is None


async def test_pricing_uses_tcgcsv_when_tcgdex_is_down(monkeypatch):
    async def offline_card(cid, fresh=False):
        return {"id": "swsh7-215", "localId": "215", "name": "Umbreon VMAX", "pricing": {},
                "set": {"id": "swsh7", "name": None, "cardCount": {}}, "_offline": {"source": "local index"}}

    async def no_asks(summary):
        return {"available": False, "reason": "test"}
    monkeypatch.setattr(catalog, "get_card", offline_card)
    monkeypatch.setattr(ebay, "market_asks", no_asks)
    monkeypatch.setattr(tcgcsv, "_index", IDX)
    with respx.mock(assert_all_called=False):
        m = await pricing.market_prices("swsh7-215", "holo")
    assert m["reference_price_usd"] == 2105.5 and m["reference_basis"].startswith("TCGplayer market price (holofoil)")
    assert m["offline"] is False and m["catalog_offline"] is True  # a real TCGplayer price: listing is allowed
    assert any(p["source"] == "TCGplayer (via TCGCSV)" and p["price_type"] == "low" for p in m["sources"])


async def test_refresh_downloads_and_saves(monkeypatch):
    with respx.mock() as m:
        m.get(f"{tcgcsv.BASE}/groups").mock(return_value=httpx.Response(200, json={"results": GROUPS[:1]}))
        m.get(f"{tcgcsv.BASE}/2848/products").mock(return_value=httpx.Response(200, json={"results": PRODUCTS[2848]}))
        m.get(f"{tcgcsv.BASE}/2848/prices").mock(return_value=httpx.Response(200, json={"results": PRICES[2848]}))
        idx = await tcgcsv.refresh()
    assert idx["cards"] == 2 and tcgcsv._path().is_file()
    monkeypatch.setattr(tcgcsv, "_index", None)
    assert tcgcsv._load()["cards"] == 2


async def test_benchmarks_can_price_without_ebay(monkeypatch):
    async def offline_card(cid, fresh=False):
        return {"id": "swsh7-215", "localId": "215", "name": "Umbreon VMAX", "pricing": {},
                "set": {"id": "swsh7", "name": None, "cardCount": {}}, "_offline": {"source": "local index"}}

    async def boom(summary):
        raise AssertionError("eBay must not be called")
    monkeypatch.setattr(catalog, "get_card", offline_card)
    monkeypatch.setattr(ebay, "market_asks", boom)
    monkeypatch.setattr(tcgcsv, "_index", IDX)
    m = await pricing.market_prices("swsh7-215", "holo", ebay_asks=False)
    assert m["reference_price_usd"] == 2105.5 and not m["ebay_asks"]["available"]
