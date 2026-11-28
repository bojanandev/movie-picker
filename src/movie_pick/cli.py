"""Command-line interface for movie-pick."""
import argparse
import sys

from . import config, pipeline, recommender, store


MAX_COUNT = 10


def _count(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if not 1 <= n <= MAX_COUNT:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_COUNT}")
    return n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="movie-pick", description="Movie recommender")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("rate", help="rate a movie 1-5")
    r.add_argument("title")
    r.add_argument("rating", type=int)

    sub.add_parser("ratings", help="list your ratings")

    s = sub.add_parser("services", help="manage streaming subscriptions")
    s.add_argument("action", choices=["add", "remove", "list"])
    s.add_argument("name", nargs="?")

    c = sub.add_parser("config", help="set configuration")
    c.add_argument("key", choices=["country"])
    c.add_argument("value")

    g = sub.add_parser("suggest", help="get recommendations for a mood or request")
    g.add_argument("request")
    m = sub.add_parser("similar", help="find movies similar to one you name")
    m.add_argument("title")
    for cmd in (g, m):
        cmd.add_argument("--count", type=_count, default=5)
        cmd.add_argument("--any-service", action="store_true",
                         help="include titles not on your subscriptions")
        cmd.add_argument("--min-imdb", type=float, help="minimum IMDb rating, e.g. 7.0")
        cmd.add_argument("--min-rt", type=int, help="minimum Rotten Tomatoes %%, e.g. 75")

    m.add_argument("--claude", action="store_true",
                   help="ask Claude for similar movies instead of using TMDB's recommendations")

    lk = sub.add_parser("lookup", help="where a movie streams and its scores (no Claude)")
    lk.add_argument("title")

    wl = sub.add_parser("watchlist", help="manage your watchlist")
    wl.add_argument("action", choices=["add", "remove", "list", "watched"])
    wl.add_argument("title", nargs="?")
    wl.add_argument("rating", nargs="?", type=int, help="with 'watched': your 1-5 rating")
    wl.add_argument("--year", type=int, help="with 'add': release year, helps matching")
    wl.add_argument("--check", action="store_true",
                    help="with 'list': also show streaming services and scores")

    sub.add_parser("models", help="list Gemini models your key can use (for MOVIE_PICK_GEMINI_MODEL)")

    w = sub.add_parser("web", help="start the local web interface")
    w.add_argument("--port", type=int, default=5000)
    return p


def _print_results(results: list[pipeline.Result], notes: list[str],
                   my_services: list[str] | None = None) -> None:
    if not results:
        print("No matching suggestions.")
    for i, r in enumerate(results, 1):
        where = ", ".join(r.providers) if r.providers else "not on subscription services"
        line = f"{i}. {r.movie.title} ({r.movie.year or r.pick.year})\n"
        if r.pick.reason:
            line += f"   {r.pick.reason}\n"
        line += f"   Streaming: {where}"
        line += f"\n   TMDB: https://www.themoviedb.org/movie/{r.movie.id}"
        if my_services is not None:
            mine = [p for p in r.providers if pipeline.on_service([p], my_services)]
            line += f"\n   On your services: {', '.join(mine) if mine else 'no'}"
        if r.scores and (r.scores.imdb is not None or r.scores.rt is not None):
            imdb = f"IMDb {r.scores.imdb}" if r.scores.imdb is not None else "IMDb n/a"
            rt = f"RT {r.scores.rt}%" if r.scores.rt is not None else "RT n/a"
            line += f"\n   Scores: {imdb} | {rt}"
        print(line)
    for note in notes:
        print(f"Note: {note}")


def _watchlist(args) -> int:
    if args.action == "list":
        items = store.get_watchlist()
        if not items:
            print("Watchlist is empty. Try: movie-pick watchlist add \"Heat\"")
        elif args.check:
            pairs, notes = pipeline.watchlist_status(items, store.get_country())
            _print_results([r for _, r in pairs], notes, store.get_services())
        else:
            for item in items:
                year = f" ({item['year']})" if item.get("year") else ""
                print(f"- {item['title']}{year}")
        return 0
    if not args.title:
        print("Error: a title is required", file=sys.stderr)
        return 2
    if args.action == "add":
        store.add_to_watchlist(args.title, args.year)
        print(f"Added to watchlist: {args.title}")
    elif args.action == "remove":
        print("Removed." if store.remove_from_watchlist(args.title) else "Not on your watchlist.")
    else:  # watched
        if args.rating is None:
            print("Error: usage: movie-pick watchlist watched \"Title\" RATING", file=sys.stderr)
            return 2
        store.mark_watched(args.title, args.rating)
        print(f"Marked watched and rated {args.rating}/5: {args.title}")
    return 0


def main(argv: list[str] | None = None) -> int:
    config.load_env()
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "rate":
            store.set_rating(args.title, args.rating)
            print(f"Saved: {args.title} = {args.rating}/5")
        elif args.cmd == "ratings":
            ratings = store.get_ratings()
            if not ratings:
                print("No ratings yet. Try: movie-pick rate \"Inception\" 5")
            for title, val in sorted(ratings.items(), key=lambda kv: -kv[1]):
                print(f"{val}/5  {title}")
        elif args.cmd == "services":
            if args.action == "list":
                services = store.get_services()
                print("\n".join(services) if services else "No services yet.")
            elif not args.name:
                print("Error: service name required", file=sys.stderr)
                return 2
            elif args.action == "add":
                store.add_service(args.name)
                print(f"Added: {args.name}")
            else:
                ok = store.remove_service(args.name)
                print("Removed." if ok else "Not found.")
        elif args.cmd == "config":
            store.set_country(args.value)
            print(f"Country set to {args.value.upper()}")
        elif args.cmd in ("suggest", "similar"):
            common = (store.get_ratings(), store.get_services(), store.get_country(),
                      args.any_service, args.count)
            options = {"min_imdb": args.min_imdb, "min_rt": args.min_rt,
                       "exclude": [w["title"] for w in store.get_watchlist()]}
            if args.cmd == "similar" and not args.claude:
                results, notes = pipeline.run_tmdb_similar(args.title, *common, **options)
            else:
                text = args.request if args.cmd == "suggest" else args.title
                results, notes = pipeline.run(args.cmd, text, *common, **options)
            _print_results(results, notes)
        elif args.cmd == "lookup":
            result, notes = pipeline.lookup(args.title, store.get_country())
            _print_results([result], notes, store.get_services())
        elif args.cmd == "watchlist":
            return _watchlist(args)
        elif args.cmd == "models":
            names = recommender.list_gemini_models()
            print("\n".join(names) if names else "No text-generation models found.")
            print("Set one in .env as MOVIE_PICK_GEMINI_MODEL=<name>. "
                  "Free-tier quota is per model; see Google's rate-limits page.")
        elif args.cmd == "web":
            from . import web  # imported here so the CLI works without Flask installed

            web.run(args.port)
    except pipeline.USER_ERRORS as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
