"""Unit tests (no network): when the main text-AI provider refuses the platform's account, the fallback provider answers instead."""
import asyncio

import pytest

from app import ai, telemetry
from app.config import settings


class Resp:
    def __init__(self, status, content="OK"):
        self.status_code, self.text, self._c = status, "{}", content

    def json(self):
        return {"choices": [{"message": {"content": self._c}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


def client_factory(script, seen):
    """script(url, payload) -> status. seen collects (url, model, has_response_format)."""
    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, headers=None, json=None, **k):
            seen.append((url, json.get("model"), "response_format" in json, headers.get("Authorization")))
            st = script(url, json)
            return Resp(st, "from-fallback" if "fallback" in url else "from-main")

    return C


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(telemetry, "record_event", lambda *a, **k: None)
    monkeypatch.setattr(ai, "_record_tokens", lambda *a, **k: None)
    monkeypatch.setattr(settings, "ai_api_key", "sk-main")
    monkeypatch.setattr(settings, "ai_base_url", "https://main.example")
    monkeypatch.setattr(settings, "ai_model", "main-model")
    monkeypatch.setattr(settings, "ai_fallback_model", "fb-model")
    monkeypatch.setattr(settings, "ai_fallback_base_url", "https://fallback.example/v1")
    monkeypatch.setattr(settings, "ai_fallback_api_key", "sk-fb")
    monkeypatch.setattr(settings, "sensenova_api_key", "")
    monkeypatch.setattr(ai, "_refused_until", {})


def test_a_refused_main_account_is_served_by_the_fallback_and_then_remembered(monkeypatch):
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 402 if "main" in url else 200, seen))
    assert asyncio.run(ai.chat("s", "u")) == "from-fallback"
    assert [x[1] for x in seen] == ["main-model", "fb-model"]            # the main one was tried once, then the fallback
    assert seen[1][3] == "Bearer sk-fb"                                    # with its own key, never the main key
    seen.clear()
    assert asyncio.run(ai.chat("s", "u")) == "from-fallback"
    assert [x[1] for x in seen] == ["fb-model"]                            # remembered: no new call to the refused account
    ai._refused_until.clear()
    seen.clear()
    asyncio.run(ai.chat("s", "u"))
    assert seen[0][1] == "main-model"                                      # after the pause the main provider is tried again


def test_without_a_fallback_the_old_behaviour_is_unchanged(monkeypatch):
    monkeypatch.setattr(settings, "ai_fallback_model", "")
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 402, seen))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("s", "u"))
    assert "balance" in str(e.value) and isinstance(e.value, ai.AIAccountError) and len(seen) == 1


def test_a_provider_that_does_not_know_json_mode_is_asked_again_plainly(monkeypatch):
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 400 if "response_format" in p else 200, seen))
    assert asyncio.run(ai.chat("s", "u", json_mode=True)) == "from-main"
    assert [x[2] for x in seen] == [True, False]


def test_when_both_providers_refuse_the_customer_gets_one_plain_sentence(monkeypatch):
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 402, seen))
    with pytest.raises(ai.AIError) as e:
        asyncio.run(ai.chat("s", "u"))
    assert "not available right now" in str(e.value) and len(seen) == 2


def test_only_a_fallback_configured_works_without_the_main_key(monkeypatch):
    monkeypatch.setattr(settings, "ai_api_key", "")
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 200, seen))
    assert asyncio.run(ai.chat("s", "u")) == "from-fallback" and len(seen) == 1


def sense_on(monkeypatch):
    monkeypatch.setattr(settings, "sensenova_api_key", "sk-sense")
    monkeypatch.setattr(settings, "sensenova_base_url", "https://sense.example/v1")
    monkeypatch.setattr(settings, "sensenova_model", "sense-model")


def test_a_valid_sensenova_key_is_used_before_the_fallback(monkeypatch):
    sense_on(monkeypatch)
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 402 if "main" in url else 200, seen))
    assert asyncio.run(ai.chat("s", "u")) == "from-main"                 # the fake answers every url that is not 'fallback' with "from-main"
    assert [x[1] for x in seen] == ["main-model", "sense-model"] and seen[1][3] == "Bearer sk-sense"


def test_a_rejected_sensenova_key_falls_through_to_the_fallback_and_is_skipped_afterwards(monkeypatch):
    sense_on(monkeypatch)
    seen: list = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: 200 if "fallback" in url else 401 if "sense" in url else 402, seen))
    assert asyncio.run(ai.chat("s", "u")) == "from-fallback"
    assert [x[1] for x in seen] == ["main-model", "sense-model", "fb-model"]
    seen.clear()
    assert asyncio.run(ai.chat("s", "u")) == "from-fallback" and [x[1] for x in seen] == ["fb-model"]     # both refused providers are skipped for a while


def test_the_misspelt_env_name_of_the_sensenova_key_is_accepted(monkeypatch):
    from app.config import Settings
    monkeypatch.setenv("SENSONOVA_API_KEY", "sk-typo")
    assert Settings().sensenova_api_key == "sk-typo"


def test_a_thinking_model_that_ate_its_budget_gets_more_room_instead_of_an_empty_answer(monkeypatch):
    budgets: list = []

    class R:
        def __init__(self, tokens):
            self.status_code, self.text = 200, "{}"
            self._ok = tokens >= 400

        def json(self):
            return {"choices": [{"message": {"content": "answer" if self._ok else ""}, "finish_reason": "stop" if self._ok else "length"}], "usage": {}}

    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, headers=None, json=None, **k):
            budgets.append(json["max_tokens"])
            return R(json["max_tokens"])

    monkeypatch.setattr(ai.httpx, "AsyncClient", C)
    monkeypatch.setattr(settings, "ai_fallback_model", "")
    assert asyncio.run(ai.chat("s", "u", max_tokens=60)) == "answer"
    assert budgets == [60, 120, 240, 480] or budgets[-1] >= 400 and budgets[0] == 60          # doubled until the answer fitted


def test_the_sensenova_gateway_always_gets_room_to_think(monkeypatch):
    seen: list = []
    monkeypatch.setattr(settings, "ai_api_key", "")
    monkeypatch.setattr(settings, "ai_fallback_model", "")
    sense_on(monkeypatch)
    monkeypatch.setattr(ai.httpx, "AsyncClient", client_factory(lambda url, p: (seen.append(p["max_tokens"]), 200)[1], []))
    assert asyncio.run(ai.chat("s", "u", max_tokens=60)) == "from-main"
    assert seen == [ai.REASONING_FLOOR]
