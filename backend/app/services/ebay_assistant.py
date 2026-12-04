"""Claude eBay assistant for your eBay store: answers questions about the store by voice or text.

It only gets READ tools. Listing, revising, ending, offers and messages go through the APPROVE-gated
listing flow (listings.publish), never through this agent.
"""

import json

from ..config import get_settings
from . import claude, claude_cli, ebay, listings, local_llm

SYSTEM = """You are the eBay assistant for Alex's eBay store.
You are driven by voice from Meta Ray-Ban Display glasses: answer in 1-2 short sentences or up to 4 short bullets, no tables.
You can only READ: store summary, active and sold listings, one item, Best Offers, live eBay asks for comps, and fee estimates.
You cannot list, revise, end, respond to offers or message buyers. If Alex asks for that, tell him to scan the card and say
"list it", then "APPROVE" after checking the preview (offers and revisions must be done in eBay for now).
Never invent comps, prices, grades or cert numbers. eBay's public API has no sold comps: say so when asked, and say that live asks
are asking prices, not sales. Never reveal credentials, tokens or Alex's home address.
Fee estimate: 13.25% x (price x 1.08) + $0.40, minus ~$6.50 postage when shipping is free."""

TOOLS = [
    {"name": "store_summary", "description": "Seller account: user id, feedback score, positive %, top-rated flag.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "my_listings", "description": "Active listings (title, price, watchers, offers) and recent sales.",
     "input_schema": {"type": "object", "properties": {"limit": {"type": "integer"}, "sold_days": {"type": "integer"}}}},
    {"name": "get_item", "description": "Full details of one of Alex's listings by item id.",
     "input_schema": {"type": "object", "properties": {"item_id": {"type": "string"}}, "required": ["item_id"]}},
    {"name": "best_offers", "description": "Active Best Offers waiting on Alex (read only).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "live_asks", "description": "Active eBay listings matching a query (asking prices, not sales).",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]}},
    {"name": "fee_estimate", "description": "After-fee net for a sale price.",
     "input_schema": {"type": "object", "properties": {"price": {"type": "number"}, "free_shipping": {"type": "boolean"}}, "required": ["price"]}},
]


async def _run(name: str, args: dict) -> tuple[str, bool]:
    try:
        if name == "store_summary":
            out = await ebay.account_summary()
        elif name == "my_listings":
            out = await ebay.my_selling(min(int(args.get("limit", 10)), 25), min(int(args.get("sold_days", 30)), 60))
        elif name == "get_item":
            out = await ebay.get_item(str(args["item_id"]))
        elif name == "best_offers":
            out = await ebay.best_offers()
        elif name == "live_asks":
            out = await ebay.browse_search(str(args["query"]), min(int(args.get("limit", 10)), 25))
        elif name == "fee_estimate":
            out = listings.fee_estimate(float(args["price"]), bool(args.get("free_shipping", True)))
        else:
            return json.dumps({"error": f"unknown tool {name}"}), True
    except (ebay.EbayError, KeyError, ValueError) as e:
        return json.dumps({"error": str(e)[:300]}), True
    return json.dumps(out, default=str)[:30000], False


async def ask(text: str) -> dict:
    """Local model with the read-only store tools first; Claude (Haiku via the CLI + our MCP tools) as fallback."""
    if await local_llm.available():
        try:
            return await _ask_local(text)
        except Exception as e:  # fall through to Claude
            last = f"local: {e.__class__.__name__}"
    else:
        last = "local model unavailable"
    s = get_settings()
    if s.claude_mode == "cli" and claude_cli.available():
        out = await claude_cli.run(text, model="haiku", system=SYSTEM, mcp_tools=[
            "mcp__cardscout__ebay_store_summary", "mcp__cardscout__ebay_best_offers", "mcp__cardscout__ebay_live_asks",
            "mcp__cardscout__ebay_fee_estimate"], timeout=90)
        return {"reply": (out["text"] or "").strip(), "tool_calls": [], "provider": "claude-cli:haiku"}
    if s.claude_mode == "api" and claude.available():
        return await _ask_api(text)
    return {"reply": f"Assistant unavailable ({last}; Claude not set up).", "tool_calls": [], "provider": "none"}


async def _ask_local(text: str) -> dict:
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
             for t in TOOLS]
    messages: list[dict] = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]
    calls = []
    for _ in range(5):
        msg, _ = await local_llm.chat(messages, tools=tools, max_tokens=600)
        tcs = msg.get("tool_calls") or []
        if not tcs:
            reply = local_llm.re.sub(r"^.*?</think>", "", msg.get("content") or "", flags=local_llm.re.S).strip()
            return {"reply": reply or "No answer.", "tool_calls": calls, "provider": "local"}
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcs})
        for tc in tcs:
            fn = tc["function"]
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            out, err = await _run(fn["name"], args)
            calls.append({"name": fn["name"], "is_error": err})
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": out})
    return {"reply": "That took too many steps; try a narrower question.", "tool_calls": calls, "provider": "local"}


async def _ask_api(text: str) -> dict:
    s = get_settings()
    c = claude.client()
    messages: list[dict] = [{"role": "user", "content": text}]
    calls = []
    for _ in range(5):
        resp = await claude.call_with_fallback(
            c.messages.create, model=s.claude_model, max_tokens=8000, system=SYSTEM, tools=TOOLS,
            output_config={"effort": "low"}, messages=messages)
        refusal = claude.check_refusal(resp)
        if refusal:
            return {"reply": refusal, "tool_calls": calls}
        if resp.stop_reason != "tool_use":
            reply = " ".join(b.text for b in resp.content if b.type == "text").strip()
            return {"reply": reply or "No answer.", "tool_calls": calls}
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                out, err = await _run(b.name, dict(b.input))
                calls.append({"name": b.name, "is_error": err})
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": err})
        messages.append({"role": "user", "content": results})
    return {"reply": "That took too many steps; try a narrower question.", "tool_calls": calls}
