import pytest


@pytest.fixture(autouse=True)
def protected_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("REQVERDICT_HOME", str(home))
    return home
