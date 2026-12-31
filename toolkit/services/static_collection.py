"""Preview, apply and verify membership changes on a single static collection."""

from toolkit.utils import read_line


def _index(items):
    """Plex can supply the same rating key as a number or a string."""
    indexed = {}
    for item in items:
        key = getattr(item, "ratingKey", None)
        if key is None or not str(key).strip():
            raise ValueError("Missing Plex item ID")
        indexed[str(key)] = item
    return indexed


def _show(label, items):
    print(f"{label} ({len(items)})")
    for item in items:
        year = getattr(item, "year", None)
        suffix = f" ({year})" if year else ""
        print(f"  {item.title}{suffix}")


def _difference(left, right):
    return [item for key, item in left.items() if key not in right]


def _recover(collection, read_members, original, added, removed):
    """Only reverse changes attempted by this run, keeping unrelated edits."""
    try:
        current = read_members()
        missing = _difference(removed, current)
        if missing:
            collection.addItems(missing)
            current = read_members()
        # Never remove new members while any original is still missing.
        extras = [current[key] for key in added if key in current]
        if extras and original.keys() <= current.keys():
            collection.removeItems(extras)
    except Exception:
        # A timeout can occur after Plex has already applied a write.
        print("Recovery request failed. Checking what Plex saved.")

    try:
        current = read_members()
    except Exception:
        print(
            "Could not verify recovery. Check the collection in Plex before retrying."
        )
        return

    if current.keys() == original.keys():
        print("Verified the original membership. Check any custom ordering in Plex.")
    else:
        print("Recovery incomplete. Review these differences in Plex before retrying.")
        _show("Original movies still missing", _difference(original, current))
        _show("Extra movies", _difference(current, original))


def replace_members(collection, movies):
    """Change membership in place, retaining the collection and its metadata."""

    def read_members():
        # PlexAPI caches items() even after addItems() and removeItems().
        collection.reload()
        if collection.smart or (collection.ratingKey, collection.title) != identity:
            raise ValueError("Collection changed")
        members = _index(collection.items())
        count = getattr(collection, "childCount", None)
        if isinstance(count, int) and count != len(members):
            raise ValueError("Incomplete collection membership")
        return members

    try:
        identity = (collection.ratingKey, collection.title)
        if not identity[0]:
            raise ValueError("Missing collection ID")
        original = read_members()
        desired = _index(movies)
    except Exception:
        print("Could not verify the collection or movie IDs. No changes made.")
        return False

    if not desired:
        print("No movies selected. No changes made.")
        return False
    additions = _difference(desired, original)
    removals = _difference(original, desired)
    if not additions and not removals:
        print("The collection already contains exactly these movies.")
        return True

    print(f"\nReview changes to '{collection.title}'")
    _show("Add", additions)
    _show("Remove", removals)
    _show("Keep", [item for key, item in original.items() if key in desired])
    answer = read_line(f"Apply these changes to '{collection.title}'? (y/N): ")
    if not answer or answer.strip().lower() != "y":
        print("Cancelled.")
        return False

    try:
        if read_members().keys() != original.keys():
            print(
                "Membership changed since the preview. Review it again before applying."
            )
            return False
    except Exception:
        print("Could not recheck the collection. No changes made.")
        return False

    attempted_removals = {}
    try:
        if additions:
            collection.addItems(additions)
            if read_members().keys() != original.keys() | desired.keys():
                raise ValueError("Unexpected membership after additions")

        # PlexAPI removes one item per request. Track how far the batch got.
        for item in removals:
            attempted_removals[str(item.ratingKey)] = item
            collection.removeItems([item])
        if removals and read_members().keys() != desired.keys():
            raise ValueError("Unexpected membership after removals")
    except (Exception, KeyboardInterrupt):
        print("Update interrupted or unverified. Checking the original membership.")
        _recover(
            collection, read_members, original, _index(additions), attempted_removals
        )
        return False

    noun = "movie" if len(desired) == 1 else "movies"
    print(f"Verified {len(desired)} {noun} in '{collection.title}'.")
    return True
