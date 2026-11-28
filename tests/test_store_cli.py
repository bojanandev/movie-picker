import pytest

from movie_pick import cli, store


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_DATA", str(tmp_path))


def test_rating_roundtrip_and_update():
    store.set_rating("Inception", 5)
    store.set_rating("Inception", 4)
    assert store.get_ratings() == {"Inception": 4}


@pytest.mark.parametrize("bad", [0, 6, -1])
def test_rating_out_of_range(bad):
    with pytest.raises(ValueError):
        store.set_rating("X", bad)


def test_services_case_insensitive():
    store.add_service("Netflix")
    store.add_service("netflix")
    assert store.get_services() == ["Netflix"]
    assert store.remove_service("NETFLIX") is True
    assert store.remove_service("Netflix") is False


def test_country_validation():
    store.set_country("nl")
    assert store.get_country() == "NL"
    with pytest.raises(ValueError):
        store.set_country("Netherlands")


def test_cli_rate_and_list(capsys):
    assert cli.main(["rate", "Parasite", "5"]) == 0
    assert cli.main(["ratings"]) == 0
    assert "5/5  Parasite" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["0", "-3", "99", "abc"])
def test_cli_rejects_bad_count(bad, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["suggest", "x", "--count", bad])
    assert exc.value.code == 2
    assert "--count" in capsys.readouterr().err


def test_corrupt_data_file_names_the_file(tmp_path, capsys):
    (tmp_path / "ratings.json").write_text("{oops", encoding="utf-8")
    assert cli.main(["ratings"]) == 2
    assert "ratings.json is not valid JSON" in capsys.readouterr().err


def test_cli_bad_rating_returns_error(capsys):
    assert cli.main(["rate", "X", "9"]) == 2
    assert "Error" in capsys.readouterr().err
