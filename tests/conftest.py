"""Keep tests offline and away from the developer's real config, key and telemetry.

The modules read HOME and the API key at import time, so this runs before any import.
"""
import os
import tempfile

os.environ["HOME"] = tempfile.mkdtemp(prefix="local-agent-tests-")
os.environ["ANTHROPIC_API_KEY"] = "test-key"
for name in ("LOCAL_MODEL", "CLOUD_MODEL", "LOCAL_AGENT_PRIORITY",
             "LOCAL_AGENT_CLOUD_THRESHOLD", "LOCAL_AGENT_TIMEOUT", "LOCAL_AGENT_CHAIN"):
    os.environ.pop(name, None)

import pytest

import config
import providers


@pytest.fixture
def cfg():
    return config.Config(
        priority="cost", local_model="local-model", cloud_model="cloud-model",
        telemetry=True, cloud_threshold=0.6, timeout=1.0, chain=True,
    )


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any test that forgets to fake a model call fails instead of reaching the network."""
    def blocked(*_args, **_kwargs):
        raise AssertionError("test tried to reach a real model")
    monkeypatch.setattr(providers.ollama, "Client", blocked)
    monkeypatch.setattr(providers.ollama, "chat", blocked)
    monkeypatch.setattr(providers, "_get_anthropic", blocked)
