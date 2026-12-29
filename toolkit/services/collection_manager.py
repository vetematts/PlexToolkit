"""
CollectionManager class to centralize all collection-related operations.
"""

from colorama import Fore
from toolkit import emojis
from toolkit import constants
from toolkit.utils import read_line, read_menu_choice, pause


class CollectionManager:
    """Manages collection operations for a Plex library."""

    def __init__(self, library):
        """
        Initialize CollectionManager with a Plex library.

        Args:
            library: Plex library section (e.g., from get_movie_library())
        """
        self.library = library

    def find_collection(self, collection_name):
        """
        Find a collection by name (case-insensitive).

        Args:
            collection_name: Name of the collection to find

        Returns:
            Collection object if found, None otherwise
        """
        existing_collections = self.library.search(
            title=collection_name, libtype=constants.PLEX_LIBTYPE_COLLECTION
        )
        return next(
            (
                c
                for c in existing_collections
                if c.title.lower() == collection_name.lower()
            ),
            None,
        )

    def collection_exists(self, collection_name):
        """
        Check if a collection exists.

        Args:
            collection_name: Name of the collection to check

        Returns:
            True if collection exists, False otherwise
        """
        return self.find_collection(collection_name) is not None

    def is_smart_collection(self, collection):
        """
        Check if a collection is a smart collection.

        Args:
            collection: Collection object

        Returns:
            True if smart collection, False otherwise
        """
        return getattr(collection, constants.COLLECTION_ATTR_SMART, False)

    def get_all_collections(self):
        """
        Get all collections in the library.

        Returns:
            List of collection objects
        """
        return self.library.collections()

    def get_collection_items(self, collection_name):
        """
        Get items in a collection.

        Args:
            collection_name: Name of the collection

        Returns:
            List of items in the collection, or None if collection doesn't exist
        """
        collection = self.find_collection(collection_name)
        if collection:
            return collection.items()
        return None

    def create_static_collection(self, collection_name, items):
        """
        Create a static collection with items.

        Args:
            collection_name: Name for the new collection
            items: List of Plex media items to add

        Returns:
            Created collection object, or None on failure
        """
        try:
            collection = self.library.createCollection(collection_name, items=items)
            print(
                f"\n{emojis.CHECK} Created collection '{collection_name}' with {len(items)} items."
            )
            return collection
        except Exception as e:
            print(Fore.RED + f"\n{emojis.CROSS} Failed to create collection: {e}")
            return None

    def create_smart_collection(self, collection_name, smart_filter):
        """Confirm a movie studio rule and create or update without deleting anything."""
        if self.library.TYPE != "movie":
            print("Select a movie library to create a smart movie collection.")
            return False
        if not isinstance(smart_filter, dict) or set(smart_filter) != {"studio"}:
            print("Smart collections currently support a single studio rule.")
            return False
        name = collection_name.strip()
        studio = smart_filter["studio"]
        if not name or not isinstance(studio, str) or not studio.strip():
            print("Enter a collection name and studio.")
            return False

        # Plex title searches include partial matches. Only one exact name is safe.
        try:
            results = self.library.search(
                title=name, libtype=constants.PLEX_LIBTYPE_COLLECTION
            )
            matches = [
                item for item in results if item.title.casefold() == name.casefold()
            ]
            if len(matches) > 1:
                print(
                    f"Multiple collections named '{name}'. Resolve the duplicates in Plex."
                )
                return False

            target = matches[0] if matches else None
            options = {}
            if target is not None:
                if not self.is_smart_collection(target):
                    print(
                        f"'{target.title}' is a static collection. Choose another name."
                    )
                    return False

                current = target.filters()
                if current.get("libtype", "movie") != "movie":
                    print(
                        f"'{target.title}' uses a different media type. Choose another name."
                    )
                    return False
                # updateFilters replaces the whole query, including its sort and limit.
                options = {
                    key: current[key] for key in ("sort", "limit") if key in current
                }
        except Exception as exc:
            print(
                Fore.RED
                + f"Failed to check smart collection '{name}' ({type(exc).__name__})."
            )
            return False

        studio = studio.strip()
        if target is None:
            action = f"Create smart collection '{name}'"
        else:
            action = f"Replace all filters on smart collection '{target.title}'"
        answer = read_line(f"{action} with studio containing '{studio}'? (y/N): ")
        if not answer or answer.strip().lower() != "y":
            print("Cancelled.")
            return False

        try:
            if target is None:
                self.library.createCollection(
                    name, smart=True, libtype="movie", filters={"studio": studio}
                )
                print(f"Created smart collection '{name}'.")
            else:
                target.updateFilters(
                    libtype="movie", filters={"studio": studio}, **options
                )
                print(f"Updated smart collection '{target.title}'.")
        except Exception as exc:
            print(
                Fore.RED
                + f"Failed to save smart collection '{name}' ({type(exc).__name__})."
            )
            print("Check the collection in Plex before trying again.")
            return False
        return True

    def append_items(self, collection_name, items):
        """
        Append items to an existing collection.

        Args:
            collection_name: Name of the collection
            items: List of Plex media items to add

        Returns:
            Tuple of (added_count, skipped_count) or None if collection doesn't exist
        """
        collection = self.find_collection(collection_name)
        if not collection:
            return None

        if self.is_smart_collection(collection):
            print(
                Fore.RED
                + f"\n{emojis.CROSS} Cannot append items to a Smart Collection."
                + Fore.RESET
            )
            return None

        try:
            current_items = collection.items()
            current_keys = {str(x.ratingKey) for x in current_items}

            to_add = []
            skipped = 0
            for item in items:
                if str(item.ratingKey) not in current_keys:
                    to_add.append(item)
                else:
                    skipped += 1

            if to_add:
                collection.addItems(to_add)
                print(
                    f"\n{emojis.CHECK} Added {len(to_add)} new items to '{collection_name}'."
                )
            else:
                print(
                    f"\n{emojis.CHECK} No new items to add. All items were already in '{collection_name}'."
                )

            if skipped > 0:
                print(
                    Fore.LIGHTBLACK_EX
                    + f"{skipped} items were already in the collection."
                    + Fore.RESET
                )

            return (len(to_add), skipped)
        except Exception as e:
            print(Fore.RED + f"\n{emojis.CROSS} Failed to append items: {e}")
            return None

    def delete_collection(self, collection_name):
        """
        Delete a collection.

        Args:
            collection_name: Name of the collection to delete

        Returns:
            True on success, False if collection doesn't exist
        """
        collection = self.find_collection(collection_name)
        if not collection:
            return False

        try:
            collection.delete()
            print(f"\n{emojis.CHECK} Deleted collection '{collection_name}'.")
            return True
        except Exception as e:
            print(Fore.RED + f"\n{emojis.CROSS} Failed to delete collection: {e}")
            return False

    def handle_existing_collection(self, collection_name, items, pause_fn=pause):
        """
        Handle interaction when a collection already exists.
        Prompts user for Append/Overwrite/Cancel.

        Args:
            collection_name: Name of the collection
            items: List of items to potentially add
            pause_fn: Function to call for pausing (default: pause from utils)

        Returns:
            'append' - Items were appended
            'overwrite' - Collection should be overwritten (caller should delete and recreate)
            'cancel' - User cancelled
            'proceed' - Collection doesn't exist, proceed with creation
        """
        existing_collection = self.find_collection(collection_name)

        if existing_collection is None:
            return "proceed"

        is_smart = self.is_smart_collection(existing_collection)
        type_label = "Smart" if is_smart else "Static"
        print(
            Fore.YELLOW
            + f"\n{emojis.INFO} Collection '{existing_collection.title}' already exists (Type: {type_label})."
            + Fore.RESET
        )

        if is_smart:
            print("Choose another name to keep this smart collection intact.")
            pause_fn()
            return "cancel"

        choice = read_menu_choice(
            "Do you want to (A)ppend, (O)verwrite, or (C)ancel? ", set("aAoOcC")
        )

        if choice in ("c", "C", "ESC"):
            print("Canceled.")
            pause_fn()
            return "cancel"

        if choice in ("a", "A"):
            result = self.append_items(collection_name, items)
            pause_fn()
            return "append" if result else "cancel"

        if choice in ("o", "O"):
            print(
                Fore.YELLOW
                + f"\n{emojis.INFO} Deleting existing collection '{existing_collection.title}'..."
                + Fore.RESET
            )
            self.delete_collection(collection_name)
            return "overwrite"

        return "cancel"
