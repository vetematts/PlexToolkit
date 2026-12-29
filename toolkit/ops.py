import difflib
from colorama import Fore
from toolkit import emojis
from toolkit import constants
from toolkit.progress import ProgressBar
from toolkit.services.collection_manager import CollectionManager
from toolkit.services.plex_manager import get_plex_manager
from toolkit.utils import (
    extract_title_and_year,
    normalize_title,
    read_index_or_skip,
    print_grid,
    read_line,
    read_menu_choice,
    UserAbort,
)


def format_plex_item(item) -> str:
    """Formats a Plex media item into 'Title (Year)'."""
    title = getattr(item, "title", str(item))
    year = getattr(item, "year", None)
    return f"{title} ({year})" if year else title


def pick_plex_match(raw_title: str, results):
    """Automatically select unique exact matches and ask about uncertain ones."""
    if not results:
        return None

    # Parse the search term
    search_title, search_year = extract_title_and_year(raw_title)
    search_norm = normalize_title(search_title)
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

    print(f"\nReview Plex matches for '{raw_title}':")
    for i, item in enumerate(good_matches, 1):
        print(f"{i}. {format_plex_item(item)}")

    idx = read_index_or_skip(
        len(good_matches), "Pick a number + Enter, 's' to skip, or Esc to cancel: "
    )
    if idx is None:
        return None
    return good_matches[idx - 1]


def _handle_existing_collection(library, collection_name, found_movies, pause_fn):
    """
    Checks if a collection exists and handles user interaction (Append/Overwrite).
    Returns 'proceed' if the caller should confirm creating a new collection.
    Returns 'overwrite' if replacement was confirmed and the old collection deleted.
    Returns 'stop' if the action is complete (appended) or cancelled.
    """
    existing_collections = library.search(
        title=collection_name, libtype=constants.PLEX_LIBTYPE_COLLECTION
    )
    existing_collection = next(
        (c for c in existing_collections if c.title.lower() == collection_name.lower()),
        None,
    )

    if existing_collection is None:
        return "proceed"

    is_smart = getattr(existing_collection, constants.COLLECTION_ATTR_SMART, False)
    type_label = "Smart" if is_smart else "Static"
    print(
        Fore.YELLOW
        + f"\n{emojis.INFO} Collection '{existing_collection.title}' already exists (Type: {type_label})."
        + Fore.RESET
    )

    if is_smart:
        print("Choose another name to keep this smart collection intact.")
        pause_fn()
        return "stop"

    choice = read_menu_choice(
        "Do you want to (A)ppend, (O)verwrite, or (C)ancel? ", set("aAoOcC")
    )

    if choice in ("c", "C", "ESC"):
        print("Canceled.")
        pause_fn()
        return "stop"

    if choice in ("a", "A"):
        try:
            current_items = existing_collection.items()
            current_keys = {str(x.ratingKey) for x in current_items}

            to_add = []
            skipped = 0
            for movie in found_movies:
                if str(movie.ratingKey) not in current_keys:
                    to_add.append(movie)
                else:
                    skipped += 1

            if to_add:
                existing_collection.addItems(to_add)
                print(
                    f"\n{emojis.CHECK} Added {len(to_add)} new movies to '{existing_collection.title}'."
                )
            else:
                print(
                    f"\n{emojis.CHECK} No new movies to add. All items were already in '{existing_collection.title}'."
                )

            if skipped > 0:
                print(
                    Fore.LIGHTBLACK_EX
                    + f"{skipped} movies were already in the collection."
                    + Fore.RESET
                )
        except Exception as e:
            print(Fore.RED + f"\n{emojis.CROSS} Failed to append items: {e}")

        pause_fn()
        return "stop"

    if choice in ("o", "O"):
        confirm = read_line(
            f"Overwrite '{existing_collection.title}' with these movies? (y/n): "
        )
        if not confirm or confirm.strip().lower() != "y":
            print("Cancelled.")
            pause_fn()
            return "stop"

        print(
            Fore.YELLOW
            + f"\n{emojis.INFO} Deleting existing collection '{existing_collection.title}'..."
            + Fore.RESET
        )
        try:
            existing_collection.delete()
        except Exception as e:
            print(Fore.RED + f"\n{emojis.CROSS} Failed to delete collection: {e}")
            pause_fn()
            return "stop"
        return "overwrite"

    return "stop"


def _match_movies_in_plex(library, items):
    """Finds Plex items corresponding to a list of titles."""
    found_movies = []
    not_found = []
    seen_rating_keys = set()

    total = len(items)
    print(f"\n{emojis.INFO} Searching Plex for {total} items...")

    with ProgressBar(
        total,
        prefix=f"{emojis.INFO} Matching movies",
        suffix="items processed",
    ) as progress:
        for raw in items:
            title, _ = extract_title_and_year(raw)
            progress.update(custom_message=f"Searching: {title[:35]}")
            try:
                results = library.search(title)
                chosen = pick_plex_match(raw, results)
                if chosen is None:
                    not_found.append(raw)
                    continue
                rating_key = str(getattr(chosen, "ratingKey", ""))
                if rating_key and rating_key not in seen_rating_keys:
                    seen_rating_keys.add(rating_key)
                    found_movies.append(chosen)
            except Exception as e:
                print(f"\nError searching for '{raw}': {e}")
                not_found.append(raw)

    return found_movies, not_found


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
    found_movies, not_found = [], []

    if is_pre_matched:
        found_movies = items
    else:
        try:
            found_movies, not_found = _match_movies_in_plex(library, items)
        except UserAbort:
            print("Canceled.")
            pause_fn()
            return

    print(f"\nFound {len(found_movies)} movies in Plex.")

    if not_found:
        print(
            Fore.YELLOW
            + f"\n{emojis.INFO} Missing {len(not_found)} movies from the list:"
            + Fore.RESET
        )
        # Show the missing movies in a grid
        print_grid(not_found, columns=2, padding=35)

    if not found_movies:
        print(f"{emojis.CROSS} No valid matches found.")
        pause_fn()
        return

    # Handle existing collections (Append/Overwrite/Cancel)
    action = _handle_existing_collection(
        library, collection_name, found_movies, pause_fn
    )
    if action == "stop":
        return
    elif action == "proceed":
        # New collections need confirmation; overwrites were already confirmed.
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
