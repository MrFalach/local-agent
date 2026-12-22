import asyncio
import json
import time

import pytest

import providers
import server
import telemetry
from providers import ProviderResult


@pytest.fixture(autouse=True)
def isolated(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CFG", cfg)
    monkeypatch.setattr(telemetry, "LOG_PATH", tmp_path / "telemetry.jsonl")


def call(tool, **arguments):
    return asyncio.run(server.call_tool(tool, arguments))[0].text


def events():
    return [json.loads(line) for line in telemetry.LOG_PATH.read_text(encoding="utf-8").splitlines()]


def cloud(*_args, **_kwargs):
    return ProviderResult("from cloud", "cloud", "cloud-model", in_tokens=10, out_tokens=5)


def local(*_args, **_kwargs):
    return ProviderResult("from local", "local", "local-model")


def test_simple_edit_stays_local(monkeypatch):
    monkeypatch.setattr(providers, "ask_local", local)
    assert call("dev", task="rename the variable").startswith("[LOCAL")


def test_code_generation_uses_chain(monkeypatch):
    monkeypatch.setattr(providers, "ask_cloud", cloud)
    monkeypatch.setattr(providers, "ask_local", local)
    assert call("dev", task="write a parser").startswith("[CHAIN")


def test_unknown_task_asks_the_local_model(monkeypatch):
    monkeypatch.setattr(providers, "classify_local", lambda *a: "cloud")
    monkeypatch.setattr(providers, "ask_cloud", cloud)
    assert call("ask", question="hello there").startswith("[CLOUD")


def test_slow_local_model_still_reaches_the_cloud(cfg, monkeypatch):
    cfg.timeout = 0.2

    def times_out(*_args):
        time.sleep(cfg.timeout)
        raise RuntimeError("timed out")

    def slow_cloud(*args, **kwargs):
        time.sleep(0.05)
        return cloud()

    monkeypatch.setattr(providers, "ask_local", times_out)
    monkeypatch.setattr(providers, "ask_cloud", slow_cloud)
    assert "from cloud" in call("local", prompt="rename the variable")


@pytest.mark.parametrize("task, planned", [("rename the variable", "local"), ("write a parser", "chain")])
def test_fallback_to_cloud_is_visible_in_stats(task, planned, monkeypatch):
    def fail(*_args):
        raise RuntimeError("local model is down")

    monkeypatch.setattr(providers, "ask_local", fail)
    monkeypatch.setattr(providers, "ask_cloud", cloud)
    call("dev", task=task)
    [event] = events()
    assert (event["routed_as"], event["provider"]) == (planned, "cloud")
    assert "נפילות local→cloud : 1" in telemetry.stats()


def test_error_is_returned_and_logged(monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("no key")

    monkeypatch.setattr(providers, "ask_cloud", fail)
    assert call("cloud", prompt="task") == "[ERROR] no key"
    assert events()[0]["ok"] is False


def test_missing_argument():
    assert "Missing required argument: task" in call("dev")


def test_context_is_cut_to_the_budget_and_survives_missing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_MAX_CONTEXT_CHARS", 5)
    big = tmp_path / "big.py"
    big.write_text("123456789")
    context = server._read_context([str(tmp_path / "missing.py"), str(big), str(big)])
    assert "could not read" in context
    assert "12345\n... [truncated]" in context
    assert "budget exhausted" in context
