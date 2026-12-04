"""Tool registry shared by the Claude agent (Messages API tools) and the MCP server."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from . import catalog, comps, offer, pricing


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[..., Awaitable[dict | list]]

    def anthropic_spec(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


async def search_card_catalog(name: str, number: str | None = None, set_total: str | None = None,
                              set_name: str | None = None, limit: int = 8) -> dict:
    ranked = await catalog.search_cards(name, number, set_total, set_name, limit=limit)
    return {"candidates": ranked, "match_confidence": catalog.match_confidence(ranked, number, set_total, set_name)}


async def get_market_prices(catalog_id: str, variant: str | None = None, first_edition: bool = False) -> dict:
    return await pricing.market_prices(catalog_id, variant, first_edition)


async def get_comparable_sales(catalog_id: str) -> dict:
    card = await catalog.get_card(catalog_id)
    if not card:
        return {"available": False, "reason": f"unknown catalog_id {catalog_id}", "items": []}
    summary = catalog.card_summary(card)
    market = await pricing.market_prices(catalog_id)
    return await comps.comparable_sales(summary, market["sources"], market.get("ebay_asks"))


async def calculate_offer(reference_price_usd: float, condition: str = "unknown", condition_confidence: float = 0.5,
                          identification_confidence: float = 1.0, asking_price: float | None = None) -> dict:
    result = offer.calculate_offer(reference_price_usd, condition, condition_confidence,
                                   identification_confidence, asking_price)
    verdict, why = offer.rule_verdict(result, asking_price, identification_confidence)
    return {**result, "rule_verdict": verdict, "rule_reason": why}


CATALOG_TOOLS: list[Tool] = [
    Tool(
        "search_card_catalog",
        "Search the Pokemon TCG catalog (TCGdex) for printings matching a card name and optional collector number, "
        "printed set total (the number after the slash) and set name. Returns ranked candidates with catalog_id.",
        {"type": "object", "properties": {
            "name": {"type": "string", "description": "Card name as printed, e.g. 'Charizard'"},
            "number": {"type": "string", "description": "Collector number before the slash, e.g. '4' or 'TG05'"},
            "set_total": {"type": "string", "description": "Number after the slash, e.g. '102'"},
            "set_name": {"type": "string", "description": "Expansion name if known"},
            "limit": {"type": "integer", "description": "Max candidates (default 8)"},
        }, "required": ["name"]},
        search_card_catalog,
    ),
    Tool(
        "get_market_prices",
        "Live market prices for one catalog_id from TCGplayer and Cardmarket (via TCGdex), plus PriceCharting when configured. "
        "Returns every price point with source, variant and timestamp, and a USD reference price.",
        {"type": "object", "properties": {
            "catalog_id": {"type": "string"},
            "variant": {"type": "string", "description": "normal | holo | reverse_holo | full_art"},
            "first_edition": {"type": "boolean"},
        }, "required": ["catalog_id"]},
        get_market_prices,
    ),
    Tool(
        "get_comparable_sales",
        "Comparable sales for one catalog_id: individual eBay sold listings when the restricted API is enabled, otherwise "
        "Cardmarket aggregate sale averages and active eBay listings (asks, not sales). Every item states its kind.",
        {"type": "object", "properties": {"catalog_id": {"type": "string"}}, "required": ["catalog_id"]},
        get_comparable_sales,
    ),
    Tool(
        "calculate_offer",
        "Deterministic buying calculator: opening, target and maximum offers from a USD reference price, condition grade "
        "(NM/LP/MP/HP/DMG/unknown), confidences and optional asking price, after resale fees and margins.",
        {"type": "object", "properties": {
            "reference_price_usd": {"type": "number"},
            "condition": {"type": "string", "enum": ["NM", "LP", "MP", "HP", "DMG", "unknown"]},
            "condition_confidence": {"type": "number"},
            "identification_confidence": {"type": "number"},
            "asking_price": {"type": "number"},
        }, "required": ["reference_price_usd"]},
        calculate_offer,
    ),
]

TOOLS_BY_NAME = {t.name: t for t in CATALOG_TOOLS}


async def run_tool(name: str, args: dict) -> tuple[str, bool]:
    """Execute a tool by name; returns (json_text, is_error)."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return json.dumps({"error": f"unknown tool {name}"}), True
    allowed = set(tool.input_schema["properties"])
    missing = [r for r in tool.input_schema.get("required", []) if r not in args]
    if missing:
        return json.dumps({"error": f"missing required arguments: {missing}"}), True
    try:
        result = await tool.fn(**{k: v for k, v in args.items() if k in allowed})
    except Exception as e:  # tool errors go back to the model, not up the stack
        return json.dumps({"error": f"{e.__class__.__name__}: {e}"}), True
    return json.dumps(result, default=str)[:60000], False
