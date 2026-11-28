import json
import sqlite3

import pytest

from movie_pick import cli, store


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    db_dir, json_dir = tmp_path / "db", tmp_path / "old"
    json_dir.mkdir()
    monkeypatch.setenv("MOVIE_PICK_DATA", str(db_dir))
    monkeypatch.setenv("MOVIE_PICK_JSON_DIR", str(json_dir))
    return db_dir, json_dir


def _write(folder, name, value):
    (folder / name).write_text(json.dumps(value), encoding="utf-8")


def test_migrates_all_json_files_once(dirs):
    db_dir, old = dirs
    _write(old, "ratings.json", {"Inception": 5, "Heat": 4})
    _write(old, "tv_ratings.json", {"Severance": 5})
    _write(old, "watchlist.json", [{"title": "Dune", "year": 2021, "tmdb_id": 438631},
                                   {"title": "Dark", "year": 2017, "media": "tv"},
                                   {"title": "Alien", "year": None}])
    _write(old, "services.json", ["Netflix", "Max"])
    _write(old, "config.json", {"country": "NL"})

    assert store.get_ratings() == {"Inception": 5, "Heat": 4}
    assert store.get_ratings("tv") == {"Severance": 5}
    assert store.get_watchlist() == [{"title": "Dune", "year": 2021, "tmdb_id": 438631},
                                     {"title": "Dark", "year": 2017, "media": "tv"},
                                     {"title": "Alien", "year": None}]
    assert store.get_services() == ["Netflix", "Max"]
    assert store.get_country() == "NL"

    # JSON untouched and backed up next to the database
    assert json.loads((old / "ratings.json").read_text()) == {"Inception": 5, "Heat": 4}
    assert sorted(p.name for p in (db_dir / "json-backup").iterdir()) == sorted(
        ["ratings.json", "tv_ratings.json", "watchlist.json", "services.json", "config.json"])
    info = store.migration_info()
    assert info["migrated_from"] == str(old) and info["migrated_at"]

    # later JSON edits are not imported again
    _write(old, "ratings.json", {"Other": 1})
    store.set_rating("Heat", 2)
    assert store.get_ratings() == {"Inception": 5, "Heat": 2}


def test_fresh_install_without_json(dirs):
    db_dir, _ = dirs
    assert store.get_ratings() == {} and store.get_watchlist() == []
    assert store.migration_info()["migrated_from"] is None
    assert not (db_dir / "json-backup").exists()


def test_broken_json_leaves_no_database(dirs):
    db_dir, old = dirs
    (old / "watchlist.json").write_text("[oops", encoding="utf-8")
    with pytest.raises(ValueError, match="watchlist.json is not valid JSON"):
        store.get_ratings()
    assert not (db_dir / store.DB_NAME).exists()
    assert not (db_dir / (store.DB_NAME + ".tmp")).exists()
    _write(old, "watchlist.json", [{"title": "Dune", "year": 2021}])  # fixed: retry works
    assert store.get_watchlist() == [{"title": "Dune", "year": 2021}]


def test_data_lives_in_sqlite(dirs):
    db_dir, _ = dirs
    store.set_rating("Heat", 4)
    store.add_to_watchlist("Dark", 2017, media="tv")
    conn = sqlite3.connect(db_dir / store.DB_NAME)
    assert conn.execute("SELECT media, title, rating FROM ratings").fetchall() == [
        ("movie", "Heat", 4)]
    assert conn.execute("SELECT media, title FROM watchlist").fetchall() == [("tv", "Dark")]
    conn.close()


def test_default_folder_is_outside_the_repo(monkeypatch, tmp_path):
    monkeypatch.delenv("MOVIE_PICK_DATA")
    monkeypatch.setattr(store.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert store.data_dir() == tmp_path / "Roaming" / "movie-picker"


def test_cli_where(dirs, capsys):
    db_dir, old = dirs
    _write(old, "ratings.json", {"Heat": 4})
    assert cli.main(["where"]) == 0
    out = capsys.readouterr().out
    assert str(db_dir / store.DB_NAME) in out and "Imported from JSON" in out
