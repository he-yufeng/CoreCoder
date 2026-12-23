"""Estimated-cost budget checks in the provider layer."""

import sys
import threading
import time
import types
from unittest import mock

import pytest

from corecoder.config import Config
from corecoder.llm import LLM, LiteLLM


def _stream(content="ok", prompt=1000, completion=500):
    usage = types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)
    delta = types.SimpleNamespace(content=content, tool_calls=None)
    return iter([types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(delta=delta, finish_reason="stop")])])


def _llm(budget, model="gpt-4o-mini"):
    llm = LLM(model=model, api_key="sk-test", max_cost_usd=budget)
    llm.client = mock.Mock()
    return llm


def test_minimax_m4_budget_uses_the_models_token_rates(monkeypatch, tmp_path):
    monkeypatch.setattr("corecoder.llm.PRICING_FILE", tmp_path / "pricing.json")
    llm = _llm(0.002, model="MiniMax-M4")
    llm.client.chat.completions.create.return_value = _stream(prompt=1000, completion=500)
    llm.chat(messages=[{"role": "user", "content": "hi"}])

    assert llm.estimated_cost == pytest.approx(0.00235)
    with pytest.raises(RuntimeError, match="reached the budget"):
        llm.chat(messages=[{"role": "user", "content": "again"}])
    llm.client.chat.completions.create.assert_called_once()


def test_config_reads_optional_budget(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CORECODER_MAX_COST_USD", raising=False)
    assert Config.from_env().max_cost_usd is None
    monkeypatch.setenv("CORECODER_MAX_COST_USD", "1.25")
    assert Config.from_env().max_cost_usd == 1.25
    monkeypatch.setenv("CORECODER_MAX_COST_USD", "0")
    assert Config.from_env().max_cost_usd == 0


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "not-a-number"])
def test_config_rejects_invalid_budget(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORECODER_MAX_COST_USD", value)
    with pytest.raises(ValueError, match="CORECODER_MAX_COST_USD"):
        Config.from_env()


def test_zero_budget_blocks_before_the_first_provider_call():
    llm = _llm(0)
    with pytest.raises(RuntimeError, match="budget") as blocked:
        llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    llm.client.chat.completions.create.assert_not_called()


@pytest.mark.parametrize("budget", [0.00045, 0.0001])
def test_completed_response_can_reach_budget_but_next_call_stops(budget):
    llm = _llm(budget)
    create = llm.client.chat.completions.create
    create.return_value = _stream()

    first = llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert first.content == "ok"
    assert llm.estimated_cost == pytest.approx(0.00045)

    with pytest.raises(RuntimeError, match="budget") as blocked:
        llm.chat(messages=[{"role": "user", "content": "again"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    assert create.call_count == 1


def test_unknown_price_blocks_later_calls_instead_of_ignoring_budget():
    llm = _llm(1, model="custom-unpriced-model")
    create = llm.client.chat.completions.create
    create.return_value = _stream()

    assert llm.chat(messages=[{"role": "user", "content": "hi"}]).content == "ok"
    with pytest.raises(RuntimeError, match="pricing") as blocked:
        llm.chat(messages=[{"role": "user", "content": "again"}])
    assert type(blocked.value).__name__ == "BudgetExceededError"
    assert create.call_count == 1


def test_budget_also_guards_litellm_backend():
    fake = types.ModuleType("litellm")
    fake.completion = mock.MagicMock()
    sys.modules["litellm"] = fake
    try:
        llm = LiteLLM(model="openai/gpt-4o-mini", max_cost_usd=0)
        with pytest.raises(RuntimeError, match="budget"):
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        fake.completion.assert_not_called()
    finally:
        sys.modules.pop("litellm", None)


def test_configured_budget_serializes_shared_llm_calls():
    llm = _llm(1)
    create = llm.client.chat.completions.create
    barrier = threading.Barrier(2)
    state = {"active": 0, "peak": 0}
    state_lock = threading.Lock()

    def streaming_call(**kwargs):
        def chunks():
            with state_lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.05)
            usage = types.SimpleNamespace(prompt_tokens=1, completion_tokens=1)
            delta = types.SimpleNamespace(content="ok", tool_calls=None)
            yield types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(delta=delta, finish_reason="stop")])
            with state_lock:
                state["active"] -= 1

        return chunks()

    create.side_effect = streaming_call
    errors = []

    def worker():
        try:
            barrier.wait(timeout=2)
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        except (RuntimeError, TypeError, ValueError) as exc:  # captured for one main assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert not errors
    assert create.call_count == 2
    assert state["peak"] == 1
