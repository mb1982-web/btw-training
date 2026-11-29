import pytest


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    from app import wellness

    monkeypatch.setattr(wellness, "PAUSE_S", 0)
