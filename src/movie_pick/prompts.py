"""Prompt text for the recommender."""

SYSTEM_PROMPT = """You are a film recommender with broad, accurate knowledge of cinema.

Rules:
- Recommend real, existing feature films only. If unsure a film exists, leave it out.
- Never recommend a title the user has already rated.
- Give each pick a one-sentence reason tied to the user's request or their ratings.
- Do not state streaming availability or review scores; another system supplies those.
"""

SUGGEST_TEMPLATE = """Recommend {count} movies for this request: {request}

The user's ratings (1 = disliked, 5 = loved):
{ratings}
"""

SIMILAR_TEMPLATE = """Recommend {count} movies similar to "{title}" (similar in tone, themes or style).

The user's ratings (1 = disliked, 5 = loved):
{ratings}
"""


def format_ratings(ratings: dict[str, int]) -> str:
    if not ratings:
        return "(none yet)"
    return "\n".join(f"- {t}: {r}/5" for t, r in sorted(ratings.items(), key=lambda kv: -kv[1]))
