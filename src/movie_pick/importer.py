"""Read ratings from a Letterboxd or IMDb CSV export and convert them to 1-5 stars.

Letterboxd: Settings > Data > Export your data, then `ratings.csv` from the zip
(columns Date, Name, Year, Letterboxd URI, Rating; 0.5-5 in half stars; movies only).
IMDb: Your ratings > Export (columns Const, Your Rating, Title, Title Type, Year, ...; 1-10).

Both map exactly onto the app's 0.5-5 half-star scale: Letterboxd as is, IMDb points
halved (9/10 = 4.5 stars, 1/10 = 0.5). Nothing is saved here.
"""
import csv
import io
from dataclasses import dataclass

MAX_ROWS = 20000

# IMDb "Title Type" values (older exports use "movie"/"tvSeries", newer "Movie"/"TV Series").
_IMDB_MEDIA = {"movie": "movie", "tvmovie": "movie", "tvseries": "tv", "tvminiseries": "tv"}


@dataclass
class Row:
    title: str
    year: int | None
    rating: int | float  # 0.5-5 in half stars (int when whole)
    original: str      # the rating as written in the file, e.g. "3.5" or "7/10"
    media: str = "movie"


@dataclass
class Parsed:
    source: str              # "letterboxd" or "imdb"
    rows: list[Row]
    skipped: int             # unrated rows and types we don't keep (episodes, shorts, games)


def stars(out_of_ten: float) -> int | float:
    """1-10 points to 0.5-5 stars (nearest half star; whole numbers as int)."""
    half_stars = max(1, min(10, int(out_of_ten + 0.5)))
    return half_stars // 2 if half_stars % 2 == 0 else half_stars / 2


def _year(value: str) -> int | None:
    value = (value or "").strip()[:4]
    return int(value) if value.isdigit() else None


def _number(value: str) -> float | None:
    try:
        return float((value or "").strip())
    except ValueError:
        return None


def parse(text: str) -> Parsed:
    """Parse a whole CSV file. Raises ValueError for a file that is neither export."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    fields = {(f or "").strip() for f in reader.fieldnames or []}
    if {"Name", "Rating", "Letterboxd URI"} <= fields:
        source = "letterboxd"
    elif {"Title", "Your Rating", "Title Type"} <= fields:
        source = "imdb"
    else:
        raise ValueError("Not a Letterboxd ratings.csv or IMDb ratings export "
                         "(expected columns Name/Rating or Title/Your Rating).")

    rows, skipped, seen = [], 0, {}
    try:
        for i, raw in enumerate(reader):
            if i >= MAX_ROWS:
                raise ValueError(f"File has more than {MAX_ROWS} rows.")
            raw = {(k or "").strip(): (v or "") for k, v in raw.items() if isinstance(v, str)}
            if source == "letterboxd":
                title, value, media = raw.get("Name", "").strip(), _number(raw.get("Rating")), "movie"
                points = None if value is None or not 0 < value <= 5 else value * 2
                original = raw.get("Rating", "").strip()
            else:
                title, value = raw.get("Title", "").strip(), _number(raw.get("Your Rating"))
                kind = raw.get("Title Type", "").replace(" ", "").replace("-", "").lower()
                media = _IMDB_MEDIA.get(kind)
                points = None if value is None or not 1 <= value <= 10 or media is None else value
                original = f"{raw.get('Your Rating', '').strip()}/10"
            if not title or points is None:
                skipped += 1
                continue
            row = Row(title, _year(raw.get("Year", "")), stars(points), original, media)
            key = (media, title.lower())
            if key in seen:  # same title twice (e.g. a remake): the later row wins
                rows[seen[key]] = row
            else:
                seen[key] = len(rows)
                rows.append(row)
    except csv.Error as e:
        raise ValueError(f"Could not read the CSV file ({e}).") from None
    return Parsed(source, rows, skipped)
