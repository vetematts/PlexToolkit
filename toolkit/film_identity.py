"""Shared film identities for TMDb imports and read-only Plex comparisons."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Optional

from toolkit.utils import extract_title_and_year, normalize_title


@dataclass(frozen=True)
class Film:
    title: str
    year: Optional[int] = None
    tmdb_id: Optional[int] = None
    release_date: Optional[date] = None

    def __str__(self):
        return f"{self.title} ({self.year})" if self.year else self.title

    @classmethod
    def parse(cls, value):
        """Manual, scraped and built-in lists still supply plain text."""
        if isinstance(value, cls):
            return value
        return cls(*extract_title_and_year(value))

    @classmethod
    def from_tmdb(cls, movie):
        raw_date = movie.get("release_date") or ""
        try:
            released = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            released = None
        year = released.year if released else None
        if isinstance(raw_date, str) and len(raw_date) == 4 and raw_date.isdecimal():
            year = int(raw_date)
        key = str(movie.get("id", ""))
        return cls(
            movie["title"].strip(),
            year,
            int(key) if key.isdecimal() and int(key) > 0 else None,
            released,
        )

    @property
    def absence_status(self):
        """An undated TMDb entry may be an announced film with no release yet."""
        if self.release_date is not None and self.release_date > date.today():
            return "upcoming"
        if self.tmdb_id is not None and self.year is None:
            return "undated"
        return "missing"


def _loaded(item, field, default=None):
    # PlexPartialObject normally refetches the entire movie for each absent
    # field. Use only the fields returned by the library scan, including Guid tags.
    try:
        return object.__getattribute__(item, field)
    except AttributeError:
        return default


def _tmdb_id(item):
    guids = [getattr(guid, "id", guid) for guid in _loaded(item, "guids", ()) or ()]
    guids.append(_loaded(item, "guid"))
    for guid in guids:
        if isinstance(guid, str):
            agent, _, key = guid.partition("://")
            key = key.partition("?")[0]
            if agent in ("tmdb", "com.plexapp.agents.themoviedb") and key.isdecimal():
                return int(key)
    return None


class FilmIndex:
    """Index one Plex library read by provider ID and normalised title."""

    @classmethod
    def from_library(cls, library):
        # TMDb movie and TV IDs are in separate namespaces.
        section_type = getattr(library, "TYPE", None)
        if isinstance(section_type, str) and section_type != "movie":
            raise ValueError("Select a movie library.")
        return cls(library.all())

    def __init__(self, movies):
        self.by_id = defaultdict(list)
        self.by_title = defaultdict(list)
        for movie in movies:
            key = _tmdb_id(movie)
            if key is not None:
                self.by_id[key].append(movie)
            title = normalize_title(movie.title)
            if title:
                self.by_title[title].append((key, movie))

    def resolve(self, film):
        """Return the scan status and eligible Plex editions for an interactive review."""
        exact = self.by_id.get(film.tmdb_id)
        if exact:
            return "owned", exact

        exact_year = []
        uncertain = []
        title = normalize_title(film.title)
        for key, movie in self.by_title.get(title, ()):
            # Both IDs are known and the ID lookup above found no match.
            if key is not None and film.tmdb_id is not None:
                continue
            year = _loaded(movie, "year")
            if film.year is None or year is None:
                uncertain.append(movie)
            elif year == film.year:
                exact_year.append(movie)
            elif abs(year - film.year) == 1:
                uncertain.append(movie)

        if exact_year:
            return "owned", exact_year
        if uncertain:
            return "review", uncertain
        return film.absence_status, []
