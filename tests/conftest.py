import pytest


@pytest.fixture(autouse=True)
def isolate_env(tmp_path, monkeypatch):
    """Never read the real .env or data folder, and never inherit real keys."""
    monkeypatch.setenv("MOVIE_PICK_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("MOVIE_PICK_DATA", str(tmp_path / "data"))
    for var in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TMDB_READ_TOKEN", "TMDB_API_KEY", "OMDB_API_KEY"):
        monkeypatch.delenv(var, raising=False)
