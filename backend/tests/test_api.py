import io
import json

import anthropic
import httpx2
from PIL import Image


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (630, 880), (200, 60, 40)).save(buf, "JPEG")
    return buf.getvalue()


def _message(content: list, stop_reason: str = "end_turn") -> dict:
    """Mock of the Messages API wire format (TEST FIXTURE, not a real Claude response)."""
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
            "stop_reason": stop_reason, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 50}}


VISION_READ = {
    "is_pokemon_card": True, "name": "Charizard", "number": "4", "set_total": "102", "set_name_guess": "Base Set",
    "set_code": None, "language": "English", "first_edition_stamp": False, "holo_pattern": "holo", "rarity_symbol": "star",
    "copyright_line": "©1995, 96, 98 Nintendo", "image_quality": "good", "read_confidence": 0.95,
    "condition": {"grade_estimate": "LP", "confidence": 0.7, "issues": ["light whitening on back edges"],
                  "notes": "Back not visible."},
    "notes": "",
}
AGENT_FINAL = {"verdict": "NEGOTIATE", "summary": "Real Base Set holo; ask is above target, counter near target.",
               "talking_points": ["Edge whitening visible", "Cardmarket 30d avg is lower"], "identification_ok": True,
               "corrected_catalog_id": None, "concerns": []}


async def test_requires_auth(client):
    assert (await client.get("/api/v1/scans")).status_code == 401
    assert (await client.get("/api/v1/scans", headers={"Authorization": "Bearer nope"})).status_code == 401


async def test_health(client):
    r = await client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["database"] == "ok"


async def test_scan_requires_input(client, auth):
    r = await client.post("/api/v1/scans", headers=auth, data={"source": "test"})
    assert r.status_code == 422


async def test_hint_scan_without_claude_uses_real_pipeline(client, auth, tcgdex_mock):
    s = (await client.post("/api/v1/sessions", headers=auth, json={"label": "pytest show"})).json()
    r = await client.post("/api/v1/scans", headers=auth,
                          data={"hint": "Charizard 4/102", "asking_price": "500", "session_id": s["id"], "variant": "holo"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["card"]["catalog_id"] == "base1-4"
    assert body["identification"]["method"] == "manual_hint"
    assert body["market"]["reference_price_usd"] > 0
    assert "TCGplayer" in body["market"]["reference_basis"]
    assert all(not p["is_fixture"] for p in body["market"]["sources"])  # mocked HTTP, real code path
    assert body["offer"]["opening"] <= body["offer"]["target"] <= body["offer"]["maximum"]
    assert body["recommendation"]["generated_by"] == "rules"
    assert body["display"]["layout"] == "scan_result"
    assert body["comps"]["items"] and all(i["kind"] == "aggregate_sold_average" for i in body["comps"]["items"])

    # history + retrieval
    lst = (await client.get(f"/api/v1/scans?session_id={s['id']}", headers=auth)).json()
    assert [x["id"] for x in lst] == [body["id"]]
    again = (await client.get(f"/api/v1/scans/{body['id']}", headers=auth)).json()
    assert again["offer"] == body["offer"]

    # voice re-price
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "asking 1", "scan_id": body["id"]})).json()
    assert v["intent"] == "set_asking_price" and v["scan"]["recommendation"]["verdict"] == "BUY"
    h = (await client.post("/api/v1/voice", headers=auth, json={"text": "history", "session_id": s["id"]})).json()
    assert h["intent"] == "history" and len(h["history"]) == 1


async def test_photo_scan_without_claude_explains_missing_key(client, auth, tcgdex_mock):
    r = await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})
    body = r.json()
    assert body["status"] == "failed"
    assert any("No vision model available" in e for e in body["errors"])
    assert body["display"]["layout"] == "error"
    img = await client.get(f"/api/v1/scans/{body['id']}/image", headers=auth)
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"


async def test_photo_scan_with_claude_vision_and_agent(client, auth, tcgdex_mock, claude_key):
    calls = []

    def anthropic_handler(request: httpx2.Request):
        payload = json.loads(request.content)
        calls.append(payload)
        if any(isinstance(b, dict) and b.get("type") == "image" for m in payload["messages"] for b in (m["content"] if isinstance(m["content"], list) else [])):
            return httpx2.Response(200, json=_message([{"type": "text", "text": json.dumps(VISION_READ)}]))
        if len(payload["messages"]) == 1:  # agent turn 1: call a tool
            return httpx2.Response(200, json=_message([{"type": "tool_use", "id": "toolu_1", "name": "calculate_offer",
                                                       "input": {"reference_price_usd": 100, "condition": "LP"}}], "tool_use"))
        assert payload["messages"][-1]["content"][0]["type"] == "tool_result"
        return httpx2.Response(200, json=_message([{"type": "text", "text": json.dumps(AGENT_FINAL)}]))

    # The Anthropic SDK uses httpx2, so it gets its own mock transport (respx only patches httpx).
    from app.services import claude
    claude._client = anthropic.AsyncAnthropic(
        api_key="sk-ant-test-mock", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(anthropic_handler)))
    r = await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")},
                          data={"asking_price": "700"})
    body = r.json()
    assert r.status_code == 200, body
    assert body["identification"]["method"] == "claude_vision"
    assert body["card"]["catalog_id"] == "base1-4"
    assert body["condition"]["grade_estimate"] == "LP"
    assert body["recommendation"]["verdict"] == "NEGOTIATE"
    assert body["recommendation"]["generated_by"].startswith("claude")
    assert body["recommendation"]["agent_trace"]["tool_calls"][0]["name"] == "calculate_offer"
    # request shape: model, effort, structured output, refusal fallbacks
    vision_req = calls[0]
    assert vision_req["model"] == "claude-opus-5-5"
    assert vision_req["output_config"]["effort"] == "medium"
    assert vision_req["output_config"]["format"]["type"] == "json_schema"
    assert vision_req.get("fallbacks") == "default"
    assert "thinking" not in vision_req
    agent_req = calls[1]
    assert {t["name"] for t in agent_req["tools"]} >= {"search_card_catalog", "get_market_prices", "calculate_offer"}


async def test_admin_login_and_tokens(client):
    assert (await client.get("/admin/api/me")).status_code == 401
    bad = await client.post("/admin/api/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401
    ok = await client.post("/admin/api/login", json={"username": "admin", "password": "test-admin-password"})
    assert ok.status_code == 200
    t = (await client.post("/admin/api/tokens", json={"label": "phone"})).json()
    assert t["token"].startswith("cs_") and "#token=" in t["pair_url"] and t["qr_svg"].lstrip().startswith("<")
    hdr = {"Authorization": f"Bearer {t['token']}"}
    assert (await client.get("/api/v1/scans", headers=hdr)).status_code == 200
    await client.post(f"/admin/api/tokens/{t['id']}/revoke")
    assert (await client.get("/api/v1/scans", headers=hdr)).status_code == 401
    stats = (await client.get("/admin/api/stats")).json()
    assert stats["scans"] >= 1
    integ = (await client.get("/admin/api/integrations")).json()
    assert any(i["name"].startswith("Claude") and not i["ok"] for i in integ)


async def test_mcp_tools_registered():
    from app.mcp_server import mcp

    names = {t.name for t in await mcp.list_tools()}
    assert {"search_card_catalog", "get_market_prices", "get_comparable_sales", "calculate_offer", "scan_card",
            "get_scan_history", "get_scan", "ebay_store_summary", "ebay_best_offers", "ebay_live_asks",
            "ebay_create_listing_draft"} <= names
    assert not any(n.startswith(("ebay_publish", "ebay_add", "ebay_revise", "ebay_end")) for n in names)


async def test_mcp_calculate_offer_call():
    from app.mcp_server import mcp

    out = await mcp.call_tool("calculate_offer", {"reference_price_usd": 100, "condition": "NM", "asking_price": 10})
    text = json.dumps(out, default=str)
    assert "BUY" in text
