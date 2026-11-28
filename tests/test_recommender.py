import json
from types import SimpleNamespace

import pytest

from movie_pick import cli, recommender, store


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_DATA", str(tmp_path))


def fake_client(text, stop_reason="end_turn"):
    """Stand-in for anthropic.Anthropic that records the request."""
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)]
        )

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    client.calls = calls
    return client


def reply(*picks):
    return json.dumps({"picks": [{"title": t, "year": y, "reason": "r"} for t, y in picks]})


def test_parse_drops_rated_and_malformed():
    text = json.dumps({"picks": [
        {"title": "Heat", "year": 1995, "reason": "x"},
        {"title": "inception", "year": 2010, "reason": "x"},  # already rated, case-insensitive
        {"title": "Broken"},  # missing fields
    ]})
    picks = recommender.parse_picks(text, rated={"Inception"})
    assert [p.title for p in picks] == ["Heat"]


@pytest.mark.parametrize("bad", ["not json", "{}", "[]"])
def test_parse_bad_reply_raises(bad):
    with pytest.raises(recommender.RecommenderError):
        recommender.parse_picks(bad)


def test_suggest_sends_ratings_and_request():
    client = fake_client(reply(("Heat", 1995)))
    picks = recommender.suggest("tense heist", {"Inception": 5}, count=3, client=client)
    assert picks[0].title == "Heat"
    sent = client.calls[0]
    assert "tense heist" in sent["messages"][0]["content"]
    assert "Inception: 5/5" in sent["messages"][0]["content"]
    assert sent["output_config"]["format"]["type"] == "json_schema"


def test_similar_excludes_the_named_title():
    client = fake_client(reply(("Parasite", 2019), ("Heat", 1995)))
    picks = recommender.similar("Parasite", {}, client=client)
    assert [p.title for p in picks] == ["Heat"]


def test_refusal_and_truncation_raise():
    with pytest.raises(recommender.RecommenderError):
        recommender.suggest("x", {}, client=fake_client("", stop_reason="refusal"))
    with pytest.raises(recommender.RecommenderError):
        recommender.suggest("x", {}, client=fake_client("", stop_reason="max_tokens"))


def test_cli_reports_recommender_error(monkeypatch, capsys):
    from movie_pick import pipeline

    def boom(*a, **k):
        raise recommender.RecommenderError("Invalid API key.")

    monkeypatch.setattr(pipeline, "run", boom)
    assert cli.main(["suggest", "x"]) == 2
    assert "Invalid API key" in capsys.readouterr().err
