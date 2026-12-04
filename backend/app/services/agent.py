"""Claude agent: reviews the gathered evidence, may call tools to resolve doubts, returns a recommendation.

Prices and offers always come from tools/the calculator; the agent only judges and explains.
"""

import json
import logging

from ..config import get_settings
from . import claude, tools

log = logging.getLogger(__name__)
MAX_TURNS = 5

SYSTEM = """You are the buying assistant behind a pair of smart glasses used at Pokemon card shows.
You get a scan dossier: what was read off the card, catalog candidates, live market prices, comparable sales, a condition read and
a deterministic offer calculation. Your job:
1. Sanity-check the identification. If the chosen printing looks wrong (e.g. number/set total disagree, a reprint fits better),
   call search_card_catalog / get_market_prices / calculate_offer to check, and report the catalog_id you believe is right.
2. Give a verdict: BUY, NEGOTIATE, PASS or UNSURE, consistent with the calculator's numbers and the asking price.
3. Write a one-sentence summary that fits on a tiny glasses display (max ~110 characters) and up to 3 short talking points
   the buyer can use when negotiating (each max ~70 characters).
Rules: use only numbers present in the dossier or tool results; never invent prices or sales. Aggregate averages and active
listings are not individual sales; say so if you reference them. If identity or price is uncertain, say UNSURE and what to check."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["BUY", "NEGOTIATE", "PASS", "UNSURE"]},
        "summary": {"type": "string"},
        "talking_points": {"type": "array", "items": {"type": "string"}},
        "identification_ok": {"type": "boolean"},
        "corrected_catalog_id": {"type": ["string", "null"]},
        "concerns": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "summary", "talking_points", "identification_ok", "corrected_catalog_id", "concerns"],
    "additionalProperties": False,
}


def _compact_dossier(d: dict) -> dict:
    """Trim the dossier so the prompt stays small (glasses UX needs low latency)."""
    out = dict(d)
    market = dict(out.get("market") or {})
    market["sources"] = [
        {k: p.get(k) for k in ("source", "price_type", "variant", "currency", "price", "price_usd", "updated_at")}
        for p in market.get("sources", [])[:24]
    ]
    out["market"] = market
    c = dict(out.get("comps") or {})
    c["items"] = [{k: i.get(k) for k in ("title", "price", "currency", "sold_at", "kind", "source")} for i in c.get("items", [])[:12]]
    out["comps"] = c
    return out


async def recommend(dossier: dict) -> tuple[dict, dict]:
    """Returns (recommendation_json, trace). Raises claude.ClaudeUnavailable without a key."""
    s = get_settings()
    c = claude.client()
    messages: list[dict] = [{
        "role": "user",
        "content": "Scan dossier (JSON):\n" + json.dumps(_compact_dossier(dossier), default=str),
    }]
    trace = {"tool_calls": [], "input_tokens": 0, "output_tokens": 0, "turns": 0}
    for _ in range(MAX_TURNS):
        trace["turns"] += 1
        response = await claude.call_with_fallback(
            c.messages.create,
            model=s.claude_model,
            max_tokens=16000,
            system=SYSTEM,
            tools=[t.anthropic_spec() for t in tools.CATALOG_TOOLS],
            output_config={"effort": s.claude_agent_effort, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
            messages=messages,
        )
        trace["input_tokens"] += response.usage.input_tokens
        trace["output_tokens"] += response.usage.output_tokens
        refusal = claude.check_refusal(response)
        if refusal:
            raise RuntimeError(refusal)
        if response.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                text, is_error = await tools.run_tool(block.name, dict(block.input))
                trace["tool_calls"].append({"name": block.name, "input": block.input, "is_error": is_error})
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error})
            messages.append({"role": "user", "content": results})
            continue
        if response.stop_reason == "max_tokens":
            raise RuntimeError("agent hit max_tokens before answering")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if not text:
            raise RuntimeError(f"agent returned no text (stop_reason={response.stop_reason})")
        trace["model"] = response.model
        return json.loads(text), trace
    raise RuntimeError(f"agent did not finish within {MAX_TURNS} turns")


LOCAL_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "talking_points": {"type": "array", "items": {"type": "string"}}},
    "required": ["summary", "talking_points"],
    "additionalProperties": False,
}


async def recommend_local(result: dict, verdict: str, why: str) -> dict:
    """One short local-model call: HUD summary + negotiation talking points. The verdict and numbers are given, not chosen."""
    from . import local_llm

    card = result.get("card") or {}
    offer_ = result.get("offer") or {}
    market = result.get("market") or {}
    asks = market.get("ebay_asks") or {}
    facts = {
        "card": f"{card.get('name')} {card.get('set_name')} #{card.get('number')}/{card.get('set_total')}",
        "verdict": verdict, "reason": why, "asking_price": result.get("asking_price"),
        "reference_price_usd": market.get("reference_price_usd"), "reference_basis": market.get("reference_basis"),
        "offers": {k: offer_.get(k) for k in ("opening", "target", "maximum")},
        "ebay_live_asks": ({k: asks.get(k) for k in ("n", "floor", "median")}
                           if asks.get("available") and not asks.get("suspect") else None),
        "condition": {k: (result.get("condition") or {}).get(k) for k in ("grade_estimate", "confidence", "issues")},
        "identification_confidence": (result.get("identification") or {}).get("confidence"),
    }
    prompt = ("You coach a Pokemon card buyer through smart glasses. Using ONLY these facts (do not invent numbers), write "
              "summary: one sentence, max 110 characters, consistent with the verdict; talking_points: up to 3 short "
              "negotiation points, max 60 characters each, grounded in condition, eBay asks or the reference price.\n"
              + json.dumps(facts, default=str))
    msg, _ = await local_llm.chat([{"role": "user", "content": prompt}], schema=LOCAL_SUMMARY_SCHEMA, max_tokens=300)
    return local_llm.parse_json(msg.get("content") or "")
