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

NOUNS = {"movie": "movies", "tv": "TV shows"}


def ratings_block(ratings: dict[str, float], media: str = "movie",
                  other_ratings: dict[str, float] | None = None) -> str:
    """The user's ratings of this media type, plus the other type's ratings for taste."""
    other = "tv" if media == "movie" else "movie"
    text = (f"The user's {NOUNS[media]} ratings (out of 5 in half stars; 0.5 = hated, 5 = loved):\n"
            + format_ratings(ratings))
    if other_ratings:
        text += (f"\n\nTheir {NOUNS[other]} ratings, as a hint to their taste:\n"
                 + format_ratings(other_ratings))
    return text


def format_ratings(ratings: dict[str, float]) -> str:
    if not ratings:
        return "(none yet)"
    return "\n".join(f"- {t}: {r}/5" for t, r in sorted(ratings.items(), key=lambda kv: -kv[1]))
