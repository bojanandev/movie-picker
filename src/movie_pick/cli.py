"""Command-line interface for movie-pick."""
import argparse
import sys

from . import config, importer, pipeline, recommender, store


MAX_COUNT = 10


def _count(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if not 1 <= n <= MAX_COUNT:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_COUNT}")
    return n


def _tv_flag(cmd, help_text="TV shows instead of movies"):
    cmd.add_argument("--tv", action="store_true", help=help_text)


def _media(args) -> str:
    return "tv" if getattr(args, "tv", False) else "movie"


def _other(media: str) -> str:
    return "movie" if media == "tv" else "tv"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="movie-pick", description="Movie and TV show recommender")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("rate", help="rate a movie (or a show with --tv) 1-5")
    r.add_argument("title")
    r.add_argument("rating", help="0.5 to 5, half stars allowed (e.g. 3.5)")
    _tv_flag(r, "rate a TV show")

    rs = sub.add_parser("ratings", help="list your ratings")
    _tv_flag(rs, "list your TV show ratings")

    q = sub.add_parser("quickrate", help="rate well-known titles one after another (TMDB, no Claude)")
    _tv_flag(q, "rate TV shows")

    im = sub.add_parser("import", help="import ratings from a Letterboxd or IMDb CSV export")
    im.add_argument("file", help="Letterboxd ratings.csv or the IMDb ratings export")
    im.add_argument("--overwrite", action="store_true",
                    help="replace ratings you already have (default: keep them)")
    im.add_argument("--dry-run", action="store_true", help="show what would be imported, save nothing")

    s = sub.add_parser("services", help="manage streaming subscriptions")
    s.add_argument("action", choices=["add", "remove", "list"])
    s.add_argument("name", nargs="?")

    c = sub.add_parser("config", help="set configuration")
    c.add_argument("key", choices=["country"])
    c.add_argument("value")

    g = sub.add_parser("suggest", help="get recommendations for a mood or request, or with "
                                       "no request: picks for you from your ratings alone")
    g.add_argument("request", nargs="?",
                   help="what you are in the mood for; leave out for 'For you' picks")
    m = sub.add_parser("similar", help="find movies (or shows) similar to one you name")
    m.add_argument("title")
    for cmd in (g, m):
        _tv_flag(cmd, "recommend TV shows instead of movies")
        cmd.add_argument("--count", type=_count, default=5)
        cmd.add_argument("--any-service", action="store_true",
                         help="include titles not on your subscriptions")
        cmd.add_argument("--min-imdb", type=float, help="minimum IMDb rating, e.g. 7.0")
        cmd.add_argument("--min-rt", type=int, help="minimum Rotten Tomatoes %%, e.g. 75")
        cmd.add_argument("--ai", choices=recommender.PROVIDERS,
                         help="which AI to ask: claude, gemini or both (merged); "
                              "default MOVIE_PICK_PROVIDER. With 'similar' it implies --claude")

    m.add_argument("--claude", action="store_true",
                   help="ask Claude for similar movies instead of using TMDB's recommendations")

    lk = sub.add_parser("lookup", help="where a movie (or show) streams and its scores (no Claude)")
    lk.add_argument("title")
    _tv_flag(lk, "look up a TV show")

    wl = sub.add_parser("watchlist", help="manage your watchlist")
    _tv_flag(wl, "with add/remove/watched: the title is a TV show; with list: only shows")
    wl.add_argument("action", choices=["add", "remove", "list", "watched"])
    wl.add_argument("title", nargs="?")
    wl.add_argument("rating", nargs="?", help="with 'watched': your rating, 0.5-5")
    wl.add_argument("--year", type=int, help="with 'add': release year, helps matching")
    wl.add_argument("--check", action="store_true",
                    help="with 'list': also show streaming services and scores, "
                         "highest IMDb rating first")

    sub.add_parser("where", help="show where your data is stored (SQLite database)")

    sy = sub.add_parser("sync", help="two-way sync with the claude.ai artifact (driven by the "
                                     "/sync-artifact skill; see sync.py)")
    sy.add_argument("action", choices=["pull", "assets", "push"],
                    help="pull: apply newer artifact changes here and fetch watchlist details; "
                         "assets: record uploaded poster ids from DIR/assets.json; "
                         "push: write DIR/batch.json with the changes for the artifact")
    sy.add_argument("dir", help="working folder of this sync run")
    sy.add_argument("--no-details", action="store_true",
                    help="with pull: skip TMDB/OMDb lookups and poster downloads")

    sub.add_parser("models", help="list Gemini models your key can use (for MOVIE_PICK_GEMINI_MODEL)")

    w = sub.add_parser("web", help="start the local web interface")
    w.add_argument("--port", type=int, default=5000)
    return p


def _print_results(results: list[pipeline.Result], notes: list[str],
                   my_services: list[str] | None = None, show_sources: bool = False) -> None:
    if not results:
        print("No matching suggestions.")
    for i, r in enumerate(results, 1):
        where = ", ".join(r.providers) if r.providers else "not on subscription services"
        line = f"{i}. {r.movie.title} ({r.movie.year or r.pick.year})"
        info = r.info
        if info and info.certification:
            line += f" [{info.certification}]"
        line += "\n"
        facts = []
        if info and info.genres:
            facts.append(", ".join(info.genres[:3]))
        if info and info.runtime:
            facts.append(f"{info.runtime} min")
        if info and info.seasons:
            facts.append(f"{info.seasons} season{'s' if info.seasons != 1 else ''}")
        if facts:
            line += f"   {' | '.join(facts)}\n"
        if info and info.directors:
            label = "Created by" if r.movie.media == "tv" else "Director"
            line += f"   {label}: {', '.join(info.directors)}\n"
        if info and info.cast:
            line += f"   Cast: {', '.join(info.cast[:4])}\n"
        if r.pick.reason:
            line += f"   {r.pick.reason}\n"
        if r.pick.sources and (show_sources or len(r.pick.sources) > 1):
            line += f"   Suggested by: {' and '.join(r.pick.sources)}\n"
        line += f"   Streaming: {where}"
        line += f"\n   TMDB: {r.movie.url}"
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
        items = store.get_watchlist("tv" if args.tv else None)
        if not items:
            print("Watchlist is empty. Try: movie-pick watchlist add \"Heat\"")
        elif args.check:
            pairs, notes = pipeline.watchlist_status(items, store.get_country())
            _print_results([r for _, r in pairs], notes, store.get_services())
        else:
            for item in items:
                year = f" ({item['year']})" if item.get("year") else ""
                tag = " [TV]" if store.item_media(item) == "tv" else ""
                print(f"- {item['title']}{year}{tag}")
        return 0
    media = _media(args)
    if not args.title:
        print("Error: a title is required", file=sys.stderr)
        return 2
    if args.action == "add":
        store.add_to_watchlist(args.title, args.year, media=media)
        print(f"Added to watchlist: {args.title}")
    elif args.action == "remove":
        print("Removed." if store.remove_from_watchlist(args.title, media)
              else "Not on your watchlist.")
    else:  # watched
        if args.rating is None:
            print("Error: usage: movie-pick watchlist watched \"Title\" RATING", file=sys.stderr)
            return 2
        store.mark_watched(args.title, args.rating, media)
        print(f"Marked watched and rated {store.check_rating(args.rating)}/5: {args.title}")
    return 0


def _quickrate(media: str) -> int:
    print("Rate 0.5-5 (e.g. 4 or 3.5), Enter or s = haven't seen, q = quit.")
    rated, page = 0, 1
    while page is not None:
        exclude = [*store.get_ratings(media), *store.get_skips(media),
                   *(w["title"] for w in store.get_watchlist(media))]
        cards, page = pipeline.rate_queue(exclude, page, media=media)
        for movie, _info in cards:
            year = f" ({movie.year})" if movie.year else ""
            while True:
                try:
                    answer = input(f"{movie.title}{year}: ").strip().lower()
                except EOFError:
                    answer = "q"
                if answer in ("", "s"):
                    store.add_skip(movie.title, media)
                elif answer != "q":
                    try:
                        store.set_rating(movie.title, answer.replace(",", "."), media)
                    except ValueError:
                        print("  Type a rating from 0.5 to 5, s or q.")
                        continue
                    rated += 1
                break
            if answer == "q":
                page = None
                break
    print(f"Rated {rated} title(s).")
    return 0


def _import(args) -> int:
    try:
        with open(args.file, encoding="utf-8-sig", newline="") as f:
            parsed = importer.parse(f.read())
    except OSError as e:
        print(f"Error: cannot read {args.file} ({e.strerror})", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print(f"Error: {args.file} is not a UTF-8 text file", file=sys.stderr)
        return 2
    name = "Letterboxd" if parsed.source == "letterboxd" else "IMDb"
    print(f"{name} export: {len(parsed.rows)} rated title(s), {parsed.skipped} row(s) skipped.")
    for media in ("movie", "tv"):
        rows = [(r.title, r.rating) for r in parsed.rows if r.media == media]
        if not rows:
            continue
        label = "TV shows" if media == "tv" else "Movies"
        if args.dry_run:
            have = {t.lower() for t in store.get_ratings(media)}
            new = sum(1 for t, _ in rows if t.lower() not in have)
            print(f"{label}: {new} new, {len(rows) - new} already rated (dry run, nothing saved)")
        else:
            c = store.import_ratings(rows, media, args.overwrite)
            print(f"{label}: {c['added']} added, {c['updated']} updated, {c['kept']} kept")
    return 0


def _sync(args) -> int:
    import json
    from pathlib import Path

    from . import sync

    folder = Path(args.dir)
    folder.mkdir(parents=True, exist_ok=True)
    if args.action == "pull":
        result = sync.pull(folder, details=not args.no_details)
        (folder / "notes.json").write_text(json.dumps(result["notes"]), encoding="utf-8")
        print(f"Applied {result['counts']['pulled']} change(s) from the artifact.")
        print(f"Posters to upload: {len(result['uploads'])} (listed in uploads.json)")
        for note in result["notes"]:
            print(f"Note: {note}")
    elif args.action == "assets":
        path = folder / "assets.json"
        if not path.exists():
            print(f"Error: {path} not found", file=sys.stderr)
            return 2
        print(f"Recorded {sync.record_assets(json.loads(path.read_text(encoding='utf-8')))} "
              "poster asset(s).")
    else:
        notes_file = folder / "notes.json"
        notes = json.loads(notes_file.read_text(encoding="utf-8")) if notes_file.exists() else []
        result = sync.push(folder, notes)
        for doc, n in result["counts"].items():
            print(f"{doc}: {n} change(s)")
        print(f"{len(result['writes'])} write(s) in {folder / 'batch.json'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    config.load_env()
    args = build_parser().parse_args(argv)
    try:
        media = _media(args)
        if args.cmd == "rate":
            store.set_rating(args.title, args.rating, media)
            print(f"Saved: {args.title} = {store.check_rating(args.rating)}/5")
        elif args.cmd == "ratings":
            ratings = store.get_ratings(media)
            if not ratings:
                hint = "rate --tv \"The Wire\" 5" if media == "tv" else "rate \"Inception\" 5"
                print(f"No ratings yet. Try: movie-pick {hint}")
            for title, val in sorted(ratings.items(), key=lambda kv: -kv[1]):
                print(f"{val}/5  {title}")
        elif args.cmd == "quickrate":
            return _quickrate(media)
        elif args.cmd == "import":
            return _import(args)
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
            common = (store.get_ratings(media), store.get_services(), store.get_country(),
                      args.any_service, args.count)
            options = {"min_imdb": args.min_imdb, "min_rt": args.min_rt, "media": media,
                       "exclude": [w["title"] for w in store.get_watchlist(media)]}
            if args.cmd == "similar" and not args.claude and not args.ai:
                results, notes = pipeline.run_tmdb_similar(args.title, *common, **options)
            else:
                text = args.request if args.cmd == "suggest" else args.title
                kind = args.cmd
                if kind == "suggest" and not (text or "").strip():
                    kind, text = "for_you", None
                results, notes = pipeline.run(kind, text, *common, **options, ai=args.ai,
                                              other_ratings=store.get_ratings(_other(media)))
            sources = {src for r in results for src in r.pick.sources}
            _print_results(results, notes, show_sources=len(sources) > 1)
        elif args.cmd == "lookup":
            result, notes = pipeline.lookup(args.title, store.get_country(), media=media)
            _print_results([result], notes, store.get_services())
        elif args.cmd == "watchlist":
            return _watchlist(args)
        elif args.cmd == "sync":
            return _sync(args)
        elif args.cmd == "where":
            info = store.migration_info()
            print(f"Database: {info['db']}")
            if info["migrated_from"]:
                print(f"Imported from JSON in {info['migrated_from']} on {info['migrated_at']}")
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
