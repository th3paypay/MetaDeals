"""Local-first model routing with a mocked local vLLM and a mocked Claude CLI (TEST FIXTURES)."""

import json
import os

import httpx
import pytest

from tests.test_api import _jpeg

LOCAL = "http://localvlm.test/v1"


def _local_read(name="Charizard", number="4", total="102", conf=0.92):
    return {"is_pokemon_card": True, "name": name, "number": number, "set_total": total, "set_name_guess": "Base Set",
            "language": "English", "first_edition_stamp": False, "holo_pattern": "holo", "read_confidence": conf,
            "condition_grade": "LP", "condition_confidence": 0.7, "condition_issues": ["edge whitening"],
            "condition_notes": "back not visible"}


@pytest.fixture
def local_model(tcgdex_mock):
    from app.config import get_settings
    from app.services import local_llm

    state = {"read": _local_read(), "zoom": "4/102", "calls": []}

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        text = json.dumps(body["messages"][-1]["content"])
        state["calls"].append(text[:80])
        if "bbox_2d" in text:
            content = '{"bbox_2d":[100,200,900,950]}'
        elif "Bottom strip" in text:
            content = state["zoom"]
        elif "coach a Pokemon card buyer" in text:
            content = json.dumps({"summary": "Real Base Set holo; counter near target.", "talking_points": ["Edge whitening"]})
        else:
            content = json.dumps(state["read"])
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}], "usage": {}})

    tcgdex_mock.get(f"{LOCAL}/models").mock(return_value=httpx.Response(200, json={"data": [{"id": "card-vlm"}]}))
    tcgdex_mock.post(f"{LOCAL}/chat/completions").mock(side_effect=handler)
    os.environ["LOCAL_VLM_URL"] = LOCAL
    os.environ["CLAUDE_REVIEW_MIN_USD"] = "100000"
    get_settings.cache_clear()
    local_llm._health = (False, 0.0)
    yield state
    os.environ["LOCAL_VLM_URL"] = ""
    os.environ.pop("CLAUDE_REVIEW_MIN_USD")
    get_settings.cache_clear()
    local_llm._health = (False, 0.0)


@pytest.fixture
def claude_cli_mock(monkeypatch):
    from app.services import claude_cli, vision

    calls = []

    async def fake_read(image, context=""):
        calls.append(len(image))
        r = vision._to_read(_local_read(conf=0.97) | {"condition_grade": "NM", "condition_confidence": 0.8}, "claude-cli:sonnet")
        r["usage"] = {"secs": 3.0}
        return r

    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(vision, "read_claude_cli", fake_read)
    return calls


async def test_local_read_identifies_without_claude(client, auth, local_model):
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["identification"]["method"] == "local_vision"
    assert r["card"]["catalog_id"] == "base1-4"
    assert r["identification"]["route"] == ["local"]
    assert r["identification"]["confidence"] >= 0.75  # two looks agree -> no escalation
    assert r["condition"]["grade_estimate"] == "LP"
    assert r["recommendation"]["generated_by"].startswith("local")
    assert r["recommendation"]["summary"].startswith("Real Base Set")


async def test_weak_local_read_escalates_to_claude(client, auth, local_model, claude_cli_mock):
    local_model["read"] = _local_read(number="9", total="999", conf=0.4)
    local_model["zoom"] = "none"
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert claude_cli_mock, "Claude should have been asked"
    assert r["identification"]["method"] == "claude_vision"
    assert r["card"]["catalog_id"] == "base1-4"
    assert any(x.startswith("claude (") for x in r["identification"]["route"])
    assert r["condition"]["grade_estimate"] == "NM"


async def test_high_value_card_gets_claude_review(client, auth, local_model, claude_cli_mock):
    os.environ["CLAUDE_REVIEW_MIN_USD"] = "150"
    from app.config import get_settings
    get_settings.cache_clear()
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["identification"]["method"] == "local_vision"
    assert r["identification"]["claude_review"]["agrees"] is True
    assert any("claude review" in x for x in r["identification"]["route"])
    assert len(claude_cli_mock) == 1


async def test_cheap_confident_card_never_touches_claude(client, auth, local_model, claude_cli_mock):
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["identification"]["method"] == "local_vision"
    assert claude_cli_mock == []


def test_claude_cli_env_strips_api_keys(monkeypatch, tmp_path):
    from app.config import get_settings
    from app.services import claude_cli

    tok = tmp_path / "tok"
    tok.write_text("oat-test-token\n")
    monkeypatch.setenv("CLAUDE_CLI_TOKEN_FILE", str(tok))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://elsewhere")
    get_settings.cache_clear()
    env = claude_cli._env()
    get_settings.cache_clear()
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oat-test-token"
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_BASE_URL" not in env


async def test_image_match_overrides_a_misread_number(client, auth, local_model, monkeypatch):
    """Local read gets the number wrong (glasses blur); the artwork match picks the right printing anyway."""
    from app.services import matcher

    local_model["read"] = _local_read(number="44", total="102", conf=0.8)
    local_model["zoom"] = "none"

    async def avail():
        return True

    async def fake_match(crop, name):
        assert crop and name == "Charizard"
        return {"ranked": [{"catalog_id": "base1-4", "number": "4", "sim": 0.93}, {"catalog_id": "base4-4", "number": "4", "sim": 0.85}],
                "top": "base1-4", "top_sim": 0.93, "margin": 0.08, "n": 12}

    monkeypatch.setattr(matcher, "available", avail)
    monkeypatch.setattr(matcher, "match", fake_match)
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["card"]["catalog_id"] == "base1-4"
    assert r["identification"]["query"]["image_match"]["top"] == "base1-4"
    assert r["identification"]["confidence"] >= 0.75


async def test_weak_image_match_stays_unconfident(client, auth, local_model, monkeypatch):
    from app.services import matcher

    async def avail():
        return True

    async def fake_match(crop, name):  # low similarity: maybe the wrong name -> must not be confident
        return {"ranked": [{"catalog_id": "base4-4", "number": "4", "sim": 0.82}, {"catalog_id": "base1-4", "number": "4", "sim": 0.81}],
                "top": "base4-4", "top_sim": 0.82, "margin": 0.01, "n": 12}

    local_model["zoom"] = "none"
    local_model["read"] = _local_read(number=None, total=None, conf=0.8)
    monkeypatch.setattr(matcher, "available", avail)
    monkeypatch.setattr(matcher, "match", fake_match)
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["identification"]["confidence"] < 0.75  # would escalate to Claude when it's set up


async def test_model_cannot_assert_first_edition_or_wrong_finish(client, auth, local_model):
    """Local model claims a 1st Edition stamp and no holo on an unlimited holo-only printing: neither is trusted."""
    local_model["read"] = _local_read() | {"first_edition_stamp": True, "holo_pattern": "none"}
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["card"]["catalog_id"] == "base1-4"
    assert "1st" not in r["card"]["variant"]
    assert r["card"]["variant"].startswith("holo")  # base1-4 only exists as a holo in the catalog


async def test_claude_cli_prompt_is_not_swallowed_by_list_options(monkeypatch, tmp_path):
    """--tools/--allowedTools take lists; the prompt must come after "--" or the CLI reads it as a tool name."""
    from app.config import get_settings
    from app.services import claude_cli

    tok = tmp_path / "tok"
    tok.write_text("oat-test")
    monkeypatch.setenv("CLAUDE_CLI_TOKEN_FILE", str(tok))
    get_settings.cache_clear()
    monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "/usr/bin/claude")
    seen = []

    async def fake_exec(args, stdin, timeout, cwd):
        seen.append((args, stdin))
        return [{"type": "system", "model": "claude-haiku"}, {"type": "result", "result": "OK", "structured_output": {"answer": 42}}]

    monkeypatch.setattr(claude_cli, "_exec", fake_exec)
    await claude_cli.run("say OK")
    await claude_cli.run("q", mcp_tools=["mcp__cardscout__ebay_best_offers"])
    claude_cli._image_mode = None
    out = await claude_cli.run("read", image=b"\xff\xd8\xff", schema={"type": "object"})
    get_settings.cache_clear()
    for args, stdin in seen[:2]:
        assert args[-2:] == ["--", args[-1]] and args[-1] in ("say OK", "q")
    img_args, img_stdin = seen[2]
    assert "--input-format" in img_args and b'"type": "image"' in img_stdin  # image goes in the message, not argv
    assert out["structured"] == {"answer": 42} and out["image_mode"] == "stream"


async def test_progressive_answers_first_then_refines(client, auth, local_model, claude_cli_mock):
    """ID + price + offers come back immediately; Claude review and the summary land in the background."""
    import asyncio

    from app.config import get_settings

    os.environ["PROGRESSIVE_RESULTS"] = "true"
    os.environ["CLAUDE_REVIEW_MIN_USD"] = "150"
    get_settings.cache_clear()
    try:
        r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
        assert r["card"]["catalog_id"] == "base1-4" and r["offer"]
        assert set(r["pending"]) == {"claude_review", "summary"}
        assert "Claude checking" in r["display"]["footer"]
        for _ in range(50):
            await asyncio.sleep(0.1)
            again = (await client.get(f"/api/v1/scans/{r['id']}", headers=auth)).json()
            if not again["pending"]:
                break
        assert again["pending"] == []
        assert again["identification"]["claude_review"]["agrees"] is True
        assert again["recommendation"]["generated_by"].startswith("local")
    finally:
        os.environ["PROGRESSIVE_RESULTS"] = "false"
        get_settings.cache_clear()


async def test_catalog_outage_never_reports_confidence(client, auth, local_model, monkeypatch):
    """TCGdex down: the card is recognised but there is no catalog record or price, so confidence must be 0."""
    from app.services import catalog

    async def down(*a, **k):
        raise catalog.CatalogError("catalog request failed: ConnectError")

    monkeypatch.setattr(catalog, "get_card", down)
    r = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")})).json()
    assert r["card"] is None and r["identification"]["confidence"] == 0.0
    assert r["identification"]["unconfirmed_pick"]["catalog_id"] == "base1-4"
    assert any("catalog unreachable" in e.lower() for e in r["errors"])
