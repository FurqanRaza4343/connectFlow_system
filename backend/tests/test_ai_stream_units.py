"""The streamed agent turn: words arrive as the model writes them, tool-call arguments are put together from pieces, and the provider chain still skips a refused account."""
import asyncio
import json

import httpx
import pytest

from app import ai, telemetry
from app.config import settings


def sse(*chunks):
    return [f"data: {json.dumps(c)}" if c != "[DONE]" else "data: [DONE]" for c in chunks] + [""]


def delta(content=None, tool=None, finish=None, usage=None):
    d: dict = {}
    if content is not None:
        d["content"] = content
    if tool is not None:
        d["tool_calls"] = [tool]
    out = {"choices": [{"delta": d, "finish_reason": finish}]}
    if usage:
        out["usage"] = usage
    return out


class Resp:
    def __init__(self, status, lines):
        self.status_code, self._lines = status, lines

    async def aread(self):
        return b"{}"

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class CM:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp

    async def __aexit__(self, *a):
        return False


def fake_client(script, seen):
    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        def stream(self, method, url, headers=None, json=None):
            seen.append((url, json))
            return CM(script(url, json))
    return C


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    usage: list = []
    monkeypatch.setattr(telemetry, "record_event", lambda *a, **k: None)
    monkeypatch.setattr(ai, "_record_tokens", lambda tid, tin, tout, cached: usage.append((tin, tout)))
    monkeypatch.setattr(settings, "ai_api_key", "sk-main")
    monkeypatch.setattr(settings, "ai_base_url", "https://main.example")
    monkeypatch.setattr(settings, "ai_model", "main-model")
    monkeypatch.setattr(settings, "sensenova_api_key", "")
    monkeypatch.setattr(settings, "ai_fallback_model", "")
    monkeypatch.setattr(ai, "_refused_until", {})
    return usage


def collect(system="s", messages=None):
    async def go():
        return [e async for e in ai.chat_tools_stream(system, messages or [{"role": "user", "content": "hi"}], [])]
    return asyncio.run(go())


def test_words_arrive_one_by_one_and_the_tool_call_is_put_together_from_its_pieces(monkeypatch, setup):
    lines = sse(delta("Salam "), delta("dost, "), delta("ek sawal."),
                delta(tool={"index": 0, "id": "c1", "function": {"name": "ask_user", "arguments": '{"question": "Kitni '}}),
                delta(tool={"index": 0, "function": {"arguments": 'lambi?", "kind": "video_length"}'}}),
                delta(finish="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 7}), "[DONE]")
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(lambda url, p: Resp(200, lines), seen))
    evs = collect()
    assert [e["delta"] for e in evs if e["kind"] == "text"] == ["Salam ", "dost, ", "ek sawal."]
    done = evs[-1]
    assert done["kind"] == "done" and done["content"] == "Salam dost, ek sawal." and done["tool_calls"] == [{"id": "c1", "name": "ask_user", "arguments": '{"question": "Kitni lambi?", "kind": "video_length"}'}]
    assert seen[0][1]["stream"] is True and seen[0][1]["stream_options"] == {"include_usage": True} and setup == [(10, 7)]      # usage is counted from the last chunk


def test_a_refused_account_is_skipped_before_a_single_word_is_shown(monkeypatch):
    monkeypatch.setattr(settings, "ai_fallback_model", "fb-model")
    monkeypatch.setattr(settings, "ai_fallback_base_url", "https://fb.example/v1")
    monkeypatch.setattr(settings, "ai_fallback_api_key", "sk-fb")
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(lambda url, p: Resp(402, []) if "main" in url else Resp(200, sse(delta("Ho gaya."), delta(finish="stop"), "[DONE]")), seen))
    evs = collect()
    assert evs[-1]["content"] == "Ho gaya." and [u for u, _p in seen] == ["https://main.example/chat/completions", "https://fb.example/v1/chat/completions"]
    assert "DeepSeek" in ai._refused_until


def test_a_gateway_that_does_not_know_stream_options_is_asked_again_without_it(monkeypatch):
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(lambda url, p: Resp(400, []) if "stream_options" in p else Resp(200, sse(delta("ok"), delta(finish="stop"), "[DONE]")), seen))
    assert collect()[-1]["content"] == "ok" and ["stream_options" in p for _u, p in seen] == [True, False]


def test_a_dropped_connection_is_retried_before_any_word_but_reported_after_one(monkeypatch):
    calls = []

    def script(url, p):
        calls.append(1)
        return httpx.ConnectError("down") if len(calls) == 1 else Resp(200, sse(delta("Phir se"), delta(finish="stop"), "[DONE]"))
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(script, []))
    real_sleep = asyncio.sleep
    monkeypatch.setattr(ai.asyncio, "sleep", lambda s: real_sleep(0))
    assert collect()[-1]["content"] == "Phir se" and len(calls) == 2

    class Broken(Resp):
        async def aiter_lines(self):
            yield "data: " + json.dumps(delta("Half "))
            raise httpx.ReadError("cut")
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(lambda url, p: Broken(200, []), []))
    with pytest.raises(ai.AIError) as e:
        collect()
    assert "broke while it was writing" in str(e.value)


def test_an_empty_answer_and_a_thinking_model_that_ran_out_of_room(monkeypatch):
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(lambda url, p: Resp(200, sse(delta(finish="stop"), "[DONE]")), []))
    with pytest.raises(ai.AIError) as e:
        collect()
    assert "empty" in str(e.value)
    budgets: list = []

    def script(url, p):
        budgets.append(p["max_tokens"])
        return Resp(200, sse(delta(finish="length"), "[DONE]")) if len(budgets) == 1 else Resp(200, sse(delta("Ab theek"), delta(finish="stop"), "[DONE]"))
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(script, []))
    assert collect()[-1]["content"] == "Ab theek" and budgets[1] == budgets[0] * 2
