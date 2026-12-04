"""MCP server exposing Card Scout tools to MCP clients (Claude Desktop, Claude Code, ...).

stdio:  python -m app.mcp_server
HTTP:   python -m app.mcp_server --http --port 8089   (streamable HTTP at /mcp)

The catalog/pricing/offer tools are the same functions the in-app Claude agent calls.
"""

import argparse
import base64
import json

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from .db import init_db, sessionmaker
from .models import Scan
from .services import ebay, listings, pipeline, tools

mcp = MCPServer(
    name="card-scout",
    instructions="Pokemon card deal-hunting tools: catalog search, live market prices, comparable sales, "
    "offer calculator, full image scans and scan history. Prices come from real sources; never invent prices.",
)


@mcp.tool()
async def search_card_catalog(name: str, number: str | None = None, set_total: str | None = None,
                              set_name: str | None = None, limit: int = 8) -> dict:
    """Search the Pokemon TCG catalog for printings matching name, collector number, printed set total and set name."""
    return await tools.search_card_catalog(name, number, set_total, set_name, limit)


@mcp.tool()
async def get_market_prices(catalog_id: str, variant: str | None = None, first_edition: bool = False) -> dict:
    """Live TCGplayer/Cardmarket (and PriceCharting if configured) prices for a catalog_id, plus a USD reference price."""
    return await tools.get_market_prices(catalog_id, variant, first_edition)


@mcp.tool()
async def get_comparable_sales(catalog_id: str) -> dict:
    """Comparable sales for a catalog_id. Each item is labelled sold, aggregate_sold_average or active_listing."""
    return await tools.get_comparable_sales(catalog_id)


@mcp.tool()
async def calculate_offer(reference_price_usd: float, condition: str = "unknown", condition_confidence: float = 0.5,
                          identification_confidence: float = 1.0, asking_price: float | None = None) -> dict:
    """Opening/target/maximum offers after resale fees and margins, with a rule-based verdict for an asking price."""
    return await tools.calculate_offer(reference_price_usd, condition, condition_confidence,
                                       identification_confidence, asking_price)


@mcp.tool()
async def scan_card(image_base64: str | None = None, hint: str | None = None, asking_price: float | None = None) -> dict:
    """Run the full scan pipeline (vision ID, prices, comps, condition, offer, Claude recommendation) and save it.
    Provide a base64 JPEG/PNG and/or a hint like 'Charizard 4/102'."""
    image = base64.b64decode(image_base64) if image_base64 else None
    await init_db()
    async with sessionmaker()() as db:
        result = await pipeline.run_scan(db, image=image, hint=hint, asking_price=asking_price, source="mcp")
    result.pop("display_pages", None)
    return result


@mcp.tool()
async def get_scan_history(limit: int = 10, session_id: str | None = None) -> list[dict]:
    """Most recent saved scans with card, verdict, reference price and offers."""
    async with sessionmaker()() as db:
        q = select(Scan).order_by(Scan.created_at.desc()).limit(min(limit, 100))
        if session_id:
            q = q.where(Scan.session_id == session_id)
        rows = (await db.execute(q)).scalars()
        return [{"id": s.id, "created_at": s.created_at.isoformat(), "card": s.card_name, "catalog_id": s.catalog_id,
                 "verdict": s.verdict, "asking_price": s.asking_price, "reference_price_usd": s.reference_price_usd,
                 "offer": (s.result or {}).get("offer")} for s in rows]


@mcp.tool()
async def get_scan(scan_id: str) -> dict:
    """Full saved result for one scan id."""
    async with sessionmaker()() as db:
        s = await db.get(Scan, scan_id)
        if not s:
            return {"error": "not found"}
        return json.loads(json.dumps(s.result, default=str))


# ---- eBay (your store): read-only tools plus draft creation. Publishing is not exposed over MCP;
# it needs APPROVE on the phone/glasses (POST /api/v1/listings/{id}/approve).

@mcp.tool()
async def ebay_store_summary() -> dict:
    """seller account summary, active listing count and sales in the last 30 days."""
    acct = await ebay.account_summary()
    sel = await ebay.my_selling(active_limit=10, sold_days=30)
    return {"account": acct, "selling": sel}


@mcp.tool()
async def ebay_best_offers() -> list[dict]:
    """Active Best Offers waiting for a response (read only)."""
    return await ebay.best_offers()


@mcp.tool()
async def ebay_live_asks(query: str, limit: int = 10) -> list[dict]:
    """Active eBay listings for a query. These are asking prices, not sold prices."""
    return await ebay.browse_search(query, min(limit, 25))


@mcp.tool()
async def ebay_fee_estimate(price: float, free_shipping: bool = True) -> dict:
    """After-fee net for a sale price using the store's fee formula."""
    return listings.fee_estimate(price, free_shipping)


@mcp.tool()
async def ebay_create_listing_draft(scan_id: str, price: float | None = None, floor: float | None = None,
                                    condition: str | None = None) -> dict:
    """Prepare (not publish) an eBay listing from a saved scan. Alex must APPROVE it on the phone or glasses."""
    async with sessionmaker()() as db:
        scan = await db.get(Scan, scan_id)
        if not scan:
            return {"error": "scan not found"}
        try:
            d = await listings.create_draft(db, scan, price=price, floor=floor, condition=condition)
        except listings.DraftError as e:
            return {"error": str(e)}
        return listings.draft_out(d)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8089)
    args = ap.parse_args()
    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
