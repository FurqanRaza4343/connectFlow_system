"""Unit tests (no network): what happens when the AI provider refuses OUR account (wrong / deleted key, no balance)."""
import asyncio

import pytest

from app import ai, telemetry
from app.config import settings


class FakeResponse:
    def __init__(self, status, text="{}"):
        self.status_code, self.text = status, text

    def json(self):
        return {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}


def fake_client(status, text, calls):
    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, *a, **k):
            calls.append(1)
            return FakeResponse(status, text)

    return FakeClient


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(telemetry, "record_event", lambda *a, **k: got.append((a, k)))
    monkeypatch.setattr(settings, "ai_api_key", "sk-test")
    return got


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_one_plain_sentence_one_alert_and_no_retry(monkeypatch, events, status):
    calls: list = []
    leaky = '{"error":{"message":"Authentication Fails, Your api key: ****b5d5 is invalid (request_id: abc)"}}'
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(status, leaky, calls))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("sys", "user"))
    msg = str(e.value)
    assert "key is not accepted" in msg and "team has been told" in msg
    assert "b5d5" not in msg and "request_id" not in msg and "401" not in msg            # nothing of the provider's text reaches the customer
    assert len(calls) == 1                                                               # no pointless retries
    (args, kw), = events
    assert args[0] == "warn" and args[1] == "ai_key" and f"HTTP {status}" in args[2] and "AI_API_KEY" in args[2] and kw["dedupe"] == f"ai_account:{status}"


def test_no_balance_says_so_and_tells_the_admin_to_top_up(monkeypatch, events):
    calls: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(402, '{"error":{"message":"Insufficient Balance"}}', calls))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("sys", "user"))
    assert "balance" in str(e.value) and "Insufficient" not in str(e.value) and len(calls) == 1
    assert "no balance" in events[0][0][2] and "402" in events[0][0][2]


def test_a_failing_alert_never_hides_the_real_problem(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database down")

    monkeypatch.setattr(telemetry, "record_event", boom)
    monkeypatch.setattr(settings, "ai_api_key", "sk-test")
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(401, "{}", []))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("sys", "user"))
    assert "not accepted" in str(e.value)


def test_other_provider_errors_keep_their_old_behaviour(monkeypatch, events):
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(400, "bad request body", []))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("sys", "user"))
    assert str(e.value).startswith("AI provider 400") and not events


def test_a_good_answer_still_works(monkeypatch, events):
    monkeypatch.setattr(ai.httpx, "AsyncClient", fake_client(200, "{}", []))
    assert asyncio.run(ai.chat("sys", "user")) == "OK" and not events
