"""Prompt text for the recommender."""

SYSTEM_PROMPT = """You are a film and TV recommender with broad, accurate knowledge of cinema and television.

Rules:
- Recommend real, existing titles of the kind asked for: feature films when asked for movies,
  TV series when asked for TV shows (year = the year it first aired). If unsure a title
  exists, leave it out.
- Never recommend a title the user has already rated.
- Give each pick a one-sentence reason tied to the user's request or their ratings.
- Do not state streaming availability or review scores; another system supplies those.
"""

SUGGEST_TEMPLATE = """Recommend {count} {noun} for this request: {request}

{ratings}
"""

SIMILAR_TEMPLATE = """Recommend {count} {noun} similar to "{title}" (similar in tone, themes or style).

{ratings}
"""

# No request from the user: recommend purely from their taste.
FOR_YOU_TEMPLATE = """Recommend {count} {noun} this user is likely to love, based only on their ratings.
Look for what their favourites have in common (directors, writers, genres, eras, countries,
tone, themes) and steer away from what they rated low. Mix well-known picks with a few
lesser-known ones they are unlikely to have seen. In each reason, name one or two of their
favourites it connects to.

{ratings}
"""

NOUNS = {"movie": "movies", "tv": "TV shows"}

# Above these sizes only the best and worst rated titles are sent: they say the most about
# taste, and the middle of a long list mostly costs tokens. Already-rated titles are
# filtered out after the reply anyway, so the model does not need the full list.
MAX_FULL = 120
KEEP_TOP, KEEP_BOTTOM = 80, 30
MAX_OTHER_FULL, OTHER_TOP, OTHER_BOTTOM = 40, 25, 10


def _sorted(ratings: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(ratings.items(), key=lambda kv: (-kv[1], kv[0].lower()))


def _lines(items) -> str:
    return "\n".join(f"- {t}: {r}/5" for t, r in items)


def _trimmed(ratings: dict[str, float], max_full: int, top: int, bottom: int,
             heading: str) -> str:
    items = _sorted(ratings)
    if len(items) <= max_full:
        return heading + ":\n" + (_lines(items) if items else "(none yet)")
    best, worst = items[:top], list(reversed(items[-bottom:]))
    middle = len(items) - top - bottom
    return (f"{heading}, {len(items)} in total. Their {top} highest rated:\n{_lines(best)}\n\n"
            f"Their {bottom} lowest rated (lowest first):\n{_lines(worst)}\n\n"
            f"They have rated {middle} more titles in between; do not suggest well-known "
            "titles they have very likely seen already.")


def ratings_block(ratings: dict[str, float], media: str = "movie",
                  other_ratings: dict[str, float] | None = None) -> str:
    """The user's ratings of this media type, plus the other type's ratings for taste.

    Long lists are cut to the highest and lowest rated titles (see MAX_FULL).
    """
    other = "tv" if media == "movie" else "movie"
    text = _trimmed(ratings, MAX_FULL, KEEP_TOP, KEEP_BOTTOM,
                    f"The user's {NOUNS[media]} ratings (out of 5 in half stars; "
                    "0.5 = hated, 5 = loved)")
    if other_ratings:
        text += "\n\n" + _trimmed(other_ratings, MAX_OTHER_FULL, OTHER_TOP, OTHER_BOTTOM,
                                  f"Their {NOUNS[other]} ratings, as a hint to their taste")
    return text

