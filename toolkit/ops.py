import difflib
from dataclasses import dataclass, field
from colorama import Fore
from toolkit import emojis
from toolkit import constants
from toolkit.film_identity import Film, FilmIndex
from toolkit.progress import ProgressBar
from toolkit.services.collection_manager import CollectionManager
from toolkit.services.plex_manager import get_plex_manager
from toolkit.utils import (
    normalize_title,
    read_index_or_skip,
    print_grid,
    read_line,
    UserAbort,
)


def format_plex_item(item) -> str:
    """Formats a Plex media item into 'Title (Year)'."""
    title = getattr(item, "title", str(item))
    year = getattr(item, "year", None)
    return f"{title} ({year})" if year else title


SKIPPED = object()


def pick_plex_match(raw_title, results):
    """Return a Plex movie, SKIPPED for an explicit skip, or None for no match."""
    if not results:
        return None

    film = Film.parse(raw_title)
    if isinstance(results, FilmIndex) or film.tmdb_id is not None:
        index = results if isinstance(results, FilmIndex) else FilmIndex(results)
        status, editions = index.resolve(film)
        if not editions:
            return None
        if status == "owned" and len(editions) == 1:
            return editions[0]
        return _review_match(film, editions)

    search_year = film.year
    search_norm = normalize_title(film.title)
    if not search_norm:
        return None

    good_matches = []

    for item in results:
        item_title = item.title
        item_year = getattr(item, "year", None)
        item_norm = normalize_title(item_title)

        # 1. Year Check
        years_match = False
        if search_year and item_year:
            if abs(search_year - item_year) <= 1:
                years_match = True
            else:
                continue  # Strict year mismatch

        # 2. Title Matching Logic
        # Exact match, or one is a prefix of the other (e.g. "Alien" vs "Alien 3")
        is_match = (
            search_norm == item_norm
            or item_norm.startswith(f"{search_norm} ")
            or search_norm.startswith(f"{item_norm} ")
        )

        if not is_match and years_match:
            ratio = difflib.SequenceMatcher(None, search_norm, item_norm).ratio()
            if ratio > 0.85:
                is_match = True

        if is_match:
            good_matches.append(item)

    if not good_matches:
        return None

    # Prefer the requested year, then title similarity, in the review list.
    good_matches.sort(
        key=lambda x: (
            search_year is not None and getattr(x, "year", None) == search_year,
            difflib.SequenceMatcher(None, search_norm, normalize_title(x.title)).ratio(),
        ),
        reverse=True,
    )

    # Prefix and fuzzy matches always require review, even with one result.
    # A supplied year must be verifiable before choosing automatically.
    exact_matches = [
        item
        for item in good_matches
        if normalize_title(item.title) == search_norm
        and (search_year is None or getattr(item, "year", None) is not None)
    ]
    if search_year is not None:
        exact_year_matches = [
            item for item in exact_matches if getattr(item, "year", None) == search_year
        ]
        if exact_year_matches:
            exact_matches = exact_year_matches

    if len(exact_matches) == 1:
        return exact_matches[0]

    return _review_match(film, good_matches)


def _review_match(raw_title, good_matches):
    print(f"\nReview Plex matches for '{raw_title}':")
    for i, item in enumerate(good_matches, 1):
        key = getattr(item, "ratingKey", None)
        detail = f" · Plex ID {key}" if key is not None else ""
        print(f"{i}. {format_plex_item(item)}{detail}")

    idx = read_index_or_skip(
        len(good_matches),
        "Type a number or S to skip, then press Enter. Esc cancels the whole run: ",
    )
    if idx is None:
        return SKIPPED
    return good_matches[idx - 1]


@dataclass
class MatchReport:
    found: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    upcoming: list = field(default_factory=list)
    undated: list = field(default_factory=list)
    failed: list = field(default_factory=list)


def _match_movies_in_plex(library, items):
    """Resolve source films, retaining the reason each unmatched entry was omitted."""
    report = MatchReport()
    absent = {
        "missing": report.missing,
        "upcoming": report.upcoming,
        "undated": report.undated,
    }
    seen_rating_keys = set()
    films = [Film.parse(item) for item in items]
    index = None
    if any(film.tmdb_id is not None for film in films):
        print("Checking Plex movie identifiers...")
        try:
            index = FilmIndex.from_library(library)
        except Exception:
            print("Could not read the Plex movie library. No collection changes made.")
            return None

    with ProgressBar(
        len(films),
        prefix=f"{emojis.INFO} Matching movies",
        suffix="items processed",
    ) as progress:
        for film in films:
            progress.update(custom_message=f"Searching: {film.title[:35]}")
            try:
                results = index if index is not None else library.search(film.title)
                chosen = pick_plex_match(film, results)
                if chosen is SKIPPED:
                    report.skipped.append(film)
                elif chosen is None:
                    absent[film.absence_status].append(film)
                else:
                    key = str(chosen.ratingKey or "").strip()
                    if not key:
                        report.failed.append(film)
                    elif key not in seen_rating_keys:
                        seen_rating_keys.add(key)
                        report.found.append(chosen)
            except UserAbort:
                raise
            except Exception:
                report.failed.append(film)
    return report


def process_and_create_collection(
    collection_name, items, config, pause_fn, is_pre_matched=False, smart_filter=None
):
    """Connects to Plex, finds movies, and creates the collection."""
    plex_token = config.get(constants.CONFIG_PLEX_TOKEN)
    plex_url = config.get(constants.CONFIG_PLEX_URL)
    if not plex_token or not plex_url:
        print(Fore.RED + f"\n{emojis.CROSS} Missing or invalid Plex Token or URL.")
        pause_fn()
        return

    try:
        plex_manager = get_plex_manager(plex_token, plex_url)
        library_name = (
            config.get(constants.CONFIG_PLEX_LIBRARY) or constants.DEFAULT_LIBRARY_NAME
        ).strip() or constants.DEFAULT_LIBRARY_NAME
        library = plex_manager.get_movie_library(library_name)
        if not library:
            raise ConnectionError(f"Movie library '{library_name}' not found.")
    except Exception as e:
        print(Fore.RED + f"\n{emojis.CROSS} Could not connect to Plex: {e}")
        pause_fn()
        return

    if smart_filter is not None:
        CollectionManager(library).create_smart_collection(
            collection_name, smart_filter
        )
        pause_fn()
        return

    # --- Static Collection Logic ---
    if is_pre_matched:
        report = MatchReport(found=items)
    else:
        try:
            report = _match_movies_in_plex(library, items)
        except (UserAbort, KeyboardInterrupt):
            print("Cancelled. No collection changes made.")
            return
        if report is None:
            pause_fn()
            return

    found_movies = report.found
    noun = "movie" if len(found_movies) == 1 else "movies"
    print(f"\nFound {len(found_movies)} {noun} in Plex.")
    for label, entries in (
        ("Missing from Plex", report.missing),
        ("Skipped", report.skipped),
        ("Not yet released", report.upcoming),
        ("Release date unknown", report.undated),
        ("Could not check", report.failed),
    ):
        if entries:
            print(Fore.YELLOW + f"\n{label} ({len(entries)})" + Fore.RESET)
            print_grid(entries, columns=2, padding=35)

    if report.failed:
        print("Matching was incomplete. No collection changes made. Try again.")
        pause_fn()
        return

    if not found_movies:
        print(f"{emojis.CROSS} No valid matches found.")
        pause_fn()
        return

    manager = CollectionManager(library)
    action = manager.handle_existing_collection(collection_name, found_movies, pause_fn)
    if action != "proceed":
        return

    confirm = read_line("Proceed to create collection with these movies? (y/n): ")
    if not confirm or confirm.strip().lower() != "y":
        print(Fore.RED + f"\n{emojis.CROSS} Aborted.")
        pause_fn()
        return

    try:
        library.createCollection(collection_name, items=found_movies)
        print(
            f"\n{emojis.CHECK} Created collection '{collection_name}' with {len(found_movies)} movies."
        )
    except Exception as e:
        print(Fore.RED + f"\n{emojis.CROSS} Failed to create collection: {e}")
    pause_fn()
