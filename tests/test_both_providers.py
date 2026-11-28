"""MOVIE_PICK_PROVIDER / --ai / web ai = 'both': ask Claude and Gemini, merge, fall back."""
import json
from types import SimpleNamespace

import pytest

from movie_pick import cli, pipeline, recommender, store
from movie_pick.tmdb import Movie
from movie_pick.web import create_app


def reply(*titles):
    return json.dumps({"picks": [{"title": t, "year": y, "reason": f"why {t}"} for t, y in titles]})


def fake_claude(text=None, error=None):
    def create(**kwargs):
        if error:
            raise error
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=text)])
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))


def fake_gemini(text=None, error=None):
    def generate_content(**kwargs):
        if error:
            raise error
        return SimpleNamespace(text=text)
    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


CLAUDE = reply(("Heat", 1995), ("Alien", 1979), ("Thief", 1981))
GEMINI = reply(("Ronin", 1998), ("heat", 1996), ("Collateral", 2004))


def test_both_merges_and_ranks_shared_titles_first():
    clients = {"claude": fake_claude(CLAUDE), "gemini": fake_gemini(GEMINI)}
    picks = recommender.suggest("tense", {}, client=clients, ai="both")
    assert [p.title for p in picks] == ["Heat", "Ronin", "Alien", "Thief", "Collateral"]
    assert picks[0].sources == ["Claude", "Gemini"]
    assert picks[0].reason == "why Heat"  # Claude ranked it higher
    assert picks[1].sources == ["Gemini"] and picks[2].sources == ["Claude"]


def test_both_from_env_and_single_provider_still_works(monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_PROVIDER", "both")
    clients = {"claude": fake_claude(CLAUDE), "gemini": fake_gemini(GEMINI)}
    assert len(recommender.suggest("x", {}, client=clients)) == 5
    picks = recommender.suggest("x", {}, client=fake_gemini(GEMINI), ai="gemini")
    assert [p.sources for p in picks] == [["Gemini"]] * 3


def test_both_falls_back_when_one_fails():
    notes = []
    clients = {"claude": fake_claude(error=RuntimeError("boom")), "gemini": fake_gemini(GEMINI)}
    picks = recommender.suggest("x", {}, client=clients, ai="both", notes=notes)
    assert [p.title for p in picks] == ["Ronin", "heat", "Collateral"]
    assert len(notes) == 1 and notes[0].startswith("Claude:") and "other model" in notes[0]


def test_both_all_fail_raises():
    clients = {"claude": fake_claude(error=RuntimeError("a")), "gemini": fake_gemini(text="")}
    with pytest.raises(recommender.RecommenderError, match="All AI providers failed"):
        recommender.suggest("x", {}, client=clients, ai="both")


def test_both_uses_only_providers_with_keys(monkeypatch):
    calls = []
    monkeypatch.setattr(recommender, "_call_gemini",
                        lambda prompt, client: calls.append("gemini") or GEMINI)
    monkeypatch.setattr(recommender, "_call_claude",
                        lambda prompt, client: calls.append("claude") or CLAUDE)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    notes = []
    picks = recommender.suggest("x", {}, ai="both", notes=notes)
    assert calls == ["gemini"] and len(picks) == 3
    assert "ANTHROPIC_API_KEY" in notes[0]
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(recommender.RecommenderError, match="No AI key"):
        recommender.suggest("x", {}, ai="both")


class FakeTmdb:
    movies = {"heat": Movie(1, "Heat", 1995), "alien": Movie(2, "Alien", 1979),
              "ronin": Movie(3, "Ronin", 1998)}

    def check(self):
        pass

    def find_movie(self, title, year):
        return self.movies.get(title.lower())

    def details(self, movie_id, country):
        return ["Netflix"], None


def test_pipeline_passes_ai_and_notes_and_unions_sources_by_tmdb_id():
    gemini = reply(("Ronin", 1998), ("HEAT", 1990))  # year too far to merge by title
    clients = {"claude": fake_claude(reply(("Heat", 1995), ("Alien", 1979))),
               "gemini": fake_gemini(gemini)}
    results, notes = pipeline.run("suggest", "x", {}, ["Netflix"], "NL", count=5,
                                  claude_client=clients, tmdb_client=FakeTmdb(), ai="both")
    by_title = {r.movie.title: r.pick.sources for r in results}
    assert by_title == {"Heat": ["Claude", "Gemini"], "Alien": ["Claude"], "Ronin": ["Gemini"]}


def test_cli_ai_flag(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    seen = {}

    def fake_run(*a, **k):
        seen.update(k)
        pick = recommender.Pick("Heat", 1995, "tense", ["Claude", "Gemini"])
        return [pipeline.Result(pick, Movie(1, "Heat", 1995), ["Netflix"])], ["Only Gemini..."]

    monkeypatch.setattr(pipeline, "run", fake_run)
    assert cli.main(["similar", "Ronin", "--ai", "both"]) == 0  # --ai implies the AI path
    out = capsys.readouterr().out
    assert seen["ai"] == "both"
    assert "Suggested by: Claude and Gemini" in out and "Note: Only Gemini" in out


def test_web_ai_field(monkeypatch):
    seen = {}

    def fake_run(*a, **k):
        seen.update(k)
        pick = recommender.Pick("Heat", 1995, "tense", ["Gemini"])
        return [pipeline.Result(pick, Movie(1, "Heat", 1995), [])], []

    monkeypatch.setattr(pipeline, "run", fake_run)
    client = create_app().test_client()
    res = client.post("/api/suggest", json={"kind": "suggest", "text": "x", "ai": "both"})
    assert res.status_code == 200 and seen["ai"] == "both"
    assert res.get_json()["results"][0]["sources"] == ["Gemini"]
    bad = client.post("/api/suggest", json={"kind": "suggest", "text": "x", "ai": "gpt"})
    assert bad.status_code == 400
