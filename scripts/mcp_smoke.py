#!/usr/bin/env python3
"""Smoke-test the running MCP server over streamable HTTP. Needs `pip install mcp==2.3.0`.
Usage: python scripts/mcp_smoke.py [http://127.0.0.1:8089/mcp]"""

import asyncio
import json
import sys

from mcp import Client


async def main(url: str) -> int:
    async with Client(url) as c:
        tools = await c.list_tools()
        names = sorted(t.name for t in tools.tools)
        print("tools:", names)
        r = await c.call_tool("search_card_catalog", {"name": "Umbreon VMAX", "number": "215", "set_total": "203"})
        data = json.loads(r.content[0].text)
        top = data["candidates"][0]
        print("search:", top["catalog_id"], top["set_name"], "conf", data["match_confidence"])
        r = await c.call_tool("get_market_prices", {"catalog_id": top["catalog_id"]})
        m = json.loads(r.content[0].text)
        print("prices: ref", m["reference_price_usd"], "|", m["reference_basis"])
        r = await c.call_tool("calculate_offer", {"reference_price_usd": m["reference_price_usd"], "condition": "NM",
                                                  "condition_confidence": 0.8, "asking_price": 900})
        o = json.loads(r.content[0].text)
        print("offer:", o["opening"], o["target"], o["maximum"], o["rule_verdict"])
        r = await c.call_tool("get_scan_history", {"limit": 3})
        print("history items:", len(r.content))
        ok = {"search_card_catalog", "get_market_prices", "get_comparable_sales", "calculate_offer", "scan_card",
              "get_scan_history", "get_scan"} <= set(names)
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8089/mcp")))
