import json
import os

import httpx
import pytest
import respx

from app.config import get_settings
from app.services import local_llm

URL = "http://vlm.test/v1"


@pytest.fixture
def server():
    """A fake vLLM server that replays queued replies and records every request body."""
    state = {"bodies": [], "replies": []}

    def handler(request):
        state["bodies"].append(json.loads(request.content))
        content, finish = state["replies"].pop(0) if state["replies"] else ('{"ok":true}', "stop")
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content},
                                                      "finish_reason": finish}], "usage": {}})

    with respx.mock(assert_all_called=False) as m:
        m.post(f"{URL}/chat/completions").mock(side_effect=handler)
        os.environ["LOCAL_VLM_URL"] = URL
        get_settings.cache_clear()
        yield state
    for k in ("LOCAL_VLM_URL", "LOCAL_VLM_REASONING_EFFORT", "LOCAL_VLM_EXTRA_BODY"):
        os.environ.pop(k, None)
    os.environ["LOCAL_VLM_URL"] = ""
    get_settings.cache_clear()


def _effort(value: str, extra: str = "") -> None:
    os.environ["LOCAL_VLM_REASONING_EFFORT"] = value
    if extra:
        os.environ["LOCAL_VLM_EXTRA_BODY"] = extra
    get_settings.cache_clear()


async def test_no_effort_sends_the_request_unchanged(server):
    _effort("")  # card-vlm
    await local_llm.chat([{"role": "user", "content": "hi"}], max_tokens=20, timeout=5)
    body = server["bodies"][0]
    assert "reasoning_effort" not in body and body["max_tokens"] == 20


async def test_high_effort_raises_token_floors(server):
    _effort("high")
    await local_llm.chat([{"role": "user", "content": "number?"}], max_tokens=20)
    await local_llm.chat([{"role": "user", "content": "tools"}], tools=[{"type": "function", "function": {"name": "f"}}])
    assert server["bodies"][0]["reasoning_effort"] == "high" and server["bodies"][0]["max_tokens"] == 16000
    assert server["bodies"][1]["max_tokens"] == 48000


async def test_medium_maps_to_high_and_thinking_flag_is_dropped(server):
    _effort("medium", '{"chat_template_kwargs":{"enable_thinking":false}}')
    await local_llm.chat([{"role": "user", "content": "hi"}])
    body = server["bodies"][0]
    assert body["reasoning_effort"] == "high" and "chat_template_kwargs" not in body


async def test_bad_effort_is_rejected(server):
    _effort("max")
    with pytest.raises(ValueError):
        await local_llm.chat([{"role": "user", "content": "hi"}])


async def test_cut_off_reply_is_retried_with_more_room(server):
    _effort("high")
    server["replies"] = [("", "length"), ('{"name":"Pikachu"}', "stop")]
    msg, _ = await local_llm.chat([{"role": "user", "content": "read"}])
    assert msg["content"] == '{"name":"Pikachu"}'
    assert [b["max_tokens"] for b in server["bodies"]] == [16000, 32000]


async def test_cjk_slip_is_retried_with_a_new_seed(server):
    _effort("high")
    server["replies"] = [('{"name":"Pikachu 的"}', "stop"), ('{"name":"Pikachu"}', "stop")]
    msg, _ = await local_llm.chat([{"role": "user", "content": "read"}])
    assert msg["content"] == '{"name":"Pikachu"}' and "seed" in server["bodies"][1]
