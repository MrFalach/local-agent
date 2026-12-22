import pytest

import hardware


@pytest.mark.parametrize("ram_gb, tier", [
    (0, "cloud-only"), (7, "cloud-only"), (8, "7b"), (16, "14b"), (32, "32b"), (64, "72b"), (128, "72b"),
])
def test_ram_decides_the_model(ram_gb, tier, monkeypatch):
    monkeypatch.setattr(hardware, "_ram_bytes", lambda: ram_gb * 1024 ** 3)
    monkeypatch.setattr(hardware, "_chip_name", lambda: "")
    assert hardware.detect()["tier"] == tier
