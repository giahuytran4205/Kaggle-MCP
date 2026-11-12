"""Never write synthetic session ids into the real user's discovery cache."""

import pytest


@pytest.fixture(autouse=True)
def isolated_session_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("KAGGLE_EXT_SESSION_CACHE", str(tmp_path / "session-ids.json"))
    monkeypatch.setenv("KAGGLE_EXT_AUTO_LOGIN", "0")  # Browser opening is tested with mocks.
    monkeypatch.setenv("KAGGLE_EXT_ACCOUNTS_DIR", str(tmp_path / "accounts"))
