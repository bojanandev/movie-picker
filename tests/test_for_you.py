"""'For you' picks (from ratings alone), trimmed rating prompts and rating-required watched."""
import json
from types import SimpleNamespace

import pytest

from movie_pick import cli, pipeline, prompts, recommender, store
from movie_pick.tmdb import Movie
from movie_pick.web import create_app


def fake_claude(*titles):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        text = json.dumps({"picks": [{"title": t, "year": y, "reason": "r"} for t, y in titles]})
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=text)])

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    client.calls = calls
    return client


class FakeTmdb:
    def __init__(self, movies):
        self.movies = movies

    def check(self):
        pass

    def find_movie(self, title, year):
        return self.movies.get(title)

    def details(self, movie_id, country):
        return ["Netflix"], None


# ---- prompt ----
def test_for_you_prompt_has_no_request_and_lists_ratings():
    client = fake_claude(("Heat", 1995))
    picks = recommender.for_you({"Inception": 5, "Cats": 0.5}, count=4, client=client)
    assert [p.title for p in picks] == ["Heat"]
    text = client.calls[0]["messages"][0]["content"]
    assert "Recommend 4 movies this user is likely to love" in text
    assert "Inception: 5/5" in text and "Cats: 0.5/5" in text


def test_for_you_needs_ratings():
    with pytest.raises(recommender.RecommenderError, match="Rate a few"):
        recommender.for_you({}, client=fake_claude())


def test_short_rating_list_is_sent_in_full():
    ratings = {f"Film {i}": 3 for i in range(prompts.MAX_FULL)}
    block = prompts.ratings_block(ratings)
    assert all(f"Film {i}: 3/5" in block for i in range(prompts.MAX_FULL))
    assert "highest rated" not in block


def test_long_rating_list_sends_only_best_and_worst():
    ratings = {f"Loved {i}": 5 for i in range(100)}
    ratings |= {f"Meh {i}": 3 for i in range(100)}
    ratings |= {f"Hated {i}": 1 for i in range(48)}  # 248 ratings, like a big IMDb import
    block = prompts.ratings_block(ratings)
    assert "248 in total" in block
    assert block.count("Loved ") == prompts.KEEP_TOP
    assert block.count("Hated ") == prompts.KEEP_BOTTOM
    assert "Meh " not in block
    assert f"rated {248 - prompts.KEEP_TOP - prompts.KEEP_BOTTOM} more titles" in block


def test_long_other_media_ratings_are_trimmed_too():
    other = {f"Show {i}": 4 for i in range(prompts.MAX_OTHER_FULL + 10)}
    block = prompts.ratings_block({"Heat": 5}, "movie", other)
    assert block.count("Show ") == prompts.OTHER_TOP + prompts.OTHER_BOTTOM


# ---- pipeline ----
def test_pipeline_for_you_drops_rated_by_tmdb_title(monkeypatch):
    seen = {}

    def fake_for_you(ratings, count, **kw):
        seen["count"] = count
        # "The Matrix" is rated as "Matrix": the reply's title differs, TMDB's matches.
        return [recommender.Pick("The Matrix", 1999, "a"), recommender.Pick("Heat", 1995, "b")]

    monkeypatch.setattr(recommender, "for_you", fake_for_you)
    tmdb = FakeTmdb({"The Matrix": Movie(1, "Matrix", 1999), "Heat": Movie(2, "Heat", 1995)})
    results, notes = pipeline.run("for_you", None, {"Matrix": 5}, ["Netflix"], "NL",
                                  count=2, tmdb_client=tmdb)
    assert [r.movie.title for r in results] == ["Heat"]
    assert seen["count"] == 2 * pipeline.FOR_YOU_OVER_GENERATE
    assert any("1 title(s) you already rated skipped" in n for n in notes)


# ---- cli ----
def test_cli_suggest_without_request_is_for_you(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    store.set_rating("Inception", 5)
    seen = {}

    def fake_run(kind, text, ratings, *a, **kw):
        seen.update(kind=kind, text=text, ratings=ratings)
        return [], []

    monkeypatch.setattr(pipeline, "run", fake_run)
    assert cli.main(["suggest"]) == 0
    assert seen == {"kind": "for_you", "text": None, "ratings": {"Inception": 5}}
    assert cli.main(["suggest", "heist"]) == 0
    assert seen["kind"] == "suggest" and seen["text"] == "heist"


# ---- web ----
def post(client, path, body):
    return client.post(path, data=json.dumps(body), content_type="application/json")


def test_web_for_you_needs_no_text(monkeypatch):
    seen = {}

    def fake_run(kind, text, ratings, *a, **kw):
        seen.update(kind=kind, text=text, media=kw["media"])
        return [], ["n"]

    monkeypatch.setattr(pipeline, "run", fake_run)
    client = create_app().test_client()
    res = post(client, "/api/suggest", {"kind": "for_you", "media": "tv"})
    assert res.status_code == 200 and res.get_json()["notes"] == ["n"]
    assert seen == {"kind": "for_you", "text": None, "media": "tv"}


def test_web_page_defaults_to_for_you():
    page = create_app().test_client().get("/").get_data(as_text=True)
    assert '<option value="for_you" selected>' in page


def test_web_watched_without_rating_changes_nothing():
    store.add_to_watchlist("Heat", 1995)
    client = create_app().test_client()
    assert post(client, "/api/watchlist/watched", {"title": "Heat"}).status_code == 400
    assert post(client, "/api/watchlist/watched", {"title": "Heat", "rating": 0}).status_code == 400
    assert [w["title"] for w in store.get_watchlist()] == ["Heat"] and store.get_ratings() == {}
    assert post(client, "/api/watchlist/watched", {"title": "Heat", "rating": 3.5}).status_code == 200
    assert store.get_watchlist() == [] and store.get_ratings() == {"Heat": 3.5}
