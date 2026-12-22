import json

import pytest

import config


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "global.json")
    monkeypatch.setattr(config, "PROJECT_CONFIG", tmp_path / "project.json")
    return config.GLOBAL_CONFIG, config.PROJECT_CONFIG


def test_env_beats_project_beats_global(files, monkeypatch):
    files[0].write_text(json.dumps({"priority": "quality", "local_model": "global-model"}))
    files[1].write_text(json.dumps({"local_model": "project-model"}))
    loaded = config.load()
    assert (loaded.priority, loaded.local_model) == ("quality", "project-model")
    monkeypatch.setenv("LOCAL_MODEL", "env-model")
    assert config.load().local_model == "env-model"


def test_explicit_value_beats_the_priority_profile(files):
    files[1].write_text(json.dumps({"priority": "speed", "chain": True}))
    loaded = config.load()
    assert loaded.chain is True
    assert loaded.timeout == config.PRIORITY_PROFILES["speed"]["timeout"]


def test_no_local_model_means_cloud_only(files):
    files[1].write_text(json.dumps({"local_model": ""}))
    loaded = config.load()
    assert loaded.cloud_threshold < 0 and loaded.chain is False


def test_broken_config_file_falls_back_to_defaults(files):
    files[1].write_text("{not json")
    assert config.load().priority == config.DEFAULTS["priority"]
