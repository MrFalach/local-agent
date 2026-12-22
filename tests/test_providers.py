from types import SimpleNamespace

import pytest

import providers
from providers import ProviderResult


def cloud_result(**kwargs):
    return ProviderResult(text="cloud", provider="cloud", model="cloud-model", **kwargs)


def fail(*_args, **_kwargs):
    raise RuntimeError("local model is down")


@pytest.mark.parametrize("prompt, is_code", [
    ("write a parser", True),
    ("unit tests for the parser", True),
    ("כתוב פונקציה", True),
    ("what is the latest version", False),  # "test" is inside "latest"
    ("what is the fastest option", False),
])
def test_code_task_detection_uses_whole_words(prompt, is_code):
    assert providers._is_code_task(prompt) is is_code


def test_local_failure_falls_back_to_cloud(cfg, monkeypatch):
    monkeypatch.setattr(providers, "ask_local", fail)
    monkeypatch.setattr(providers, "ask_cloud", lambda *a, **k: cloud_result())
    assert providers.ask_local_with_fallback("task", cfg).provider == "cloud"


def test_chain_counts_only_the_plan_when_local_writes_the_body(cfg, monkeypatch):
    monkeypatch.setattr(providers, "ask_cloud", lambda *a, **k: cloud_result(in_tokens=10, out_tokens=5))
    monkeypatch.setattr(providers, "ask_local",
                        lambda *a: ProviderResult("body", "local", "local-model", 900, 900))
    result = providers.chain("task", cfg)
    assert (result.provider, result.text) == ("chain", "body")
    assert (result.in_tokens, result.out_tokens) == (10, 5)


def test_chain_counts_both_cloud_calls_when_local_fails(cfg, monkeypatch):
    replies = iter([cloud_result(in_tokens=10, out_tokens=5, cached_tokens=1),
                    cloud_result(in_tokens=100, out_tokens=50, cached_tokens=2)])
    monkeypatch.setattr(providers, "ask_cloud", lambda *a, **k: next(replies))
    monkeypatch.setattr(providers, "ask_local", fail)
    result = providers.chain("task", cfg)
    assert result.provider == "cloud"
    assert (result.in_tokens, result.out_tokens, result.cached_tokens) == (110, 55, 3)


def test_cloud_reply_skips_thinking_blocks(cfg, monkeypatch):
    message = SimpleNamespace(
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="answer")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=3, output_tokens=2, cache_read_input_tokens=None),
    )
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **_: message))
    monkeypatch.setattr(providers, "_get_anthropic", lambda: client)
    result = providers.ask_cloud("task", cfg)
    assert (result.text, result.in_tokens, result.cached_tokens) == ("answer", 3, 0)
