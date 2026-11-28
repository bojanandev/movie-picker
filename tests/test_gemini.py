import json
from types import SimpleNamespace

import pytest
from google.genai import errors

from movie_pick import recommender


def fake_gemini(text=None, error=None):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return SimpleNamespace(text=text)

    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    client.calls = calls
    return client


REPLY = json.dumps({"picks": [{"title": "Heat", "year": 1995, "reason": "tense"},
                              {"title": "Inception", "year": 2010, "reason": "rated"}]})


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_PROVIDER", "gemini")


def test_provider_default_and_validation(monkeypatch):
    assert recommender.provider() == "claude"
    monkeypatch.setenv("MOVIE_PICK_PROVIDER", " Gemini ")
    assert recommender.provider() == "gemini"
    monkeypatch.setenv("MOVIE_PICK_PROVIDER", "openai")
    with pytest.raises(recommender.RecommenderError, match="MOVIE_PICK_PROVIDER"):
        recommender.provider()


def test_gemini_path_sends_json_config_and_filters_rated(gemini, monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_GEMINI_MODEL", "my-model")
    client = fake_gemini(REPLY)
    picks = recommender.suggest("tense", {"Inception": 5}, count=3, client=client)
    assert [p.title for p in picks] == ["Heat"]
    sent = client.calls[0]
    assert sent["model"] == "my-model"
    assert "tense" in sent["contents"] and "Inception: 5/5" in sent["contents"]
    assert sent["config"].response_mime_type == "application/json"
    assert '"picks"' in sent["config"].system_instruction


def test_gemini_default_model_when_unset(gemini):
    client = fake_gemini(REPLY)
    recommender.similar("Heat", {}, client=client)
    assert client.calls[0]["model"] == recommender.DEFAULT_GEMINI_MODEL


def test_gemini_empty_text_is_clear_error(gemini):
    with pytest.raises(recommender.RecommenderError, match="no text"):
        recommender.suggest("x", {}, client=fake_gemini(text=None))


def test_gemini_api_errors_are_mapped(gemini):
    quota = errors.APIError(429, {"error": {"message": "quota hit", "status": "RESOURCE_EXHAUSTED"}})
    with pytest.raises(recommender.RecommenderError, match="rate limit or free-tier quota"):
        recommender.suggest("x", {}, client=fake_gemini(error=quota))
    bad_key = errors.APIError(400, {"error": {"message": "API key not valid.", "status": "INVALID_ARGUMENT"}})
    with pytest.raises(recommender.RecommenderError, match="GEMINI_API_KEY"):
        recommender.suggest("x", {}, client=fake_gemini(error=bad_key))


def test_gemini_message_mapping():
    assert "was not found" in recommender.gemini_error_message(404, "nope", "m1")
    assert "Gemini error (500): boom" == recommender.gemini_error_message(500, "boom", "m1")


def test_missing_key_gives_hint(gemini, monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(recommender.RecommenderError, match="GEMINI_API_KEY"):
        recommender.suggest("x", {})


def test_list_gemini_models_filters_and_strips_prefix(capsys):
    def m(name, actions):
        return SimpleNamespace(name=name, supported_actions=actions)

    client = SimpleNamespace(models=SimpleNamespace(list=lambda: [
        m("models/gemini-b", ["generateContent"]), m("models/embed-1", ["embedContent"]),
        m("models/gemini-a", ["generateContent", "countTokens"]), m("models/none", None),
    ]))
    assert recommender.list_gemini_models(client) == ["gemini-a", "gemini-b"]


def test_cli_models_command(monkeypatch, capsys):
    from movie_pick import cli

    monkeypatch.setattr(recommender, "list_gemini_models", lambda: ["gemini-a"])
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "gemini-a" in out and "MOVIE_PICK_GEMINI_MODEL" in out


def test_parse_picks_accepts_code_fenced_json():
    fenced = "```json\n" + REPLY + "\n```"
    assert [p.title for p in recommender.parse_picks(fenced)] == ["Heat", "Inception"]
