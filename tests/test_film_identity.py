"""Offline checks for film identities across imports, matching and scanning."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, call
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import fromstring

import pytest
from colorama import Fore
from plexapi.library import MovieSection
from tmdbv3api.as_obj import AsObj

from toolkit import features, ops
from toolkit.film_identity import Film, FilmIndex
from toolkit.services import tmdb_search


def movie(title, year, tmdb=None, key=1):
    return SimpleNamespace(
        title=title,
        year=year,
        ratingKey=key,
        guids=[SimpleNamespace(id=f"tmdb://{tmdb}")] if tmdb else [],
    )


@pytest.mark.parametrize(
    ("expected", "owned", "status"),
    [
        ("The Matrix (1999)", movie("The Matrix", 1999), "owned"),
        ("The Matrix! (1999)", movie(" THE   MATRIX ", 1999), "owned"),
        ("The Thing (1982)", movie("The Thing", 2011), "missing"),
        ("Alien (1979)", movie("Alien 3", 1992), "missing"),
        ("The Thing (1982)", movie("The Thing", None), "review"),
        ("The Thing (1982)", movie("The Thing", 1983), "review"),
        ("The Thing", movie("The Thing", 1982), "review"),
        (Film("Old title", 2000, 10), movie("New title", 2004, 10), "owned"),
        (Film("Same title", 2000, 10), movie("Same title", 2000, 20), "missing"),
        (Film("Same title", 2000, 10), movie("Same title", 2000), "owned"),
    ],
)
def test_owned_or_missing(expected, owned, status):
    assert FilmIndex([owned]).resolve(Film.parse(expected))[0] == status


def test_tmdb_collection_through_plex_xml_matches_without_extra_requests(monkeypatch):
    data = AsObj(
        {
            "parts": [
                {"id": 10, "title": "Original title", "release_date": "1999-03-31"},
                {"id": 20, "title": "Second", "release_date": "2016-01-01"},
                {"id": 30, "title": "Third", "release_date": ""},
            ]
        },
        key="parts",
    )
    monkeypatch.setattr(tmdb_search.Collection, "details", lambda self, key: data)
    source = object.__new__(tmdb_search.TMDbSearch)
    films = source.get_movies_from_collection(1)
    assert films[0] == Film("Original title", 1999, 10, date(1999, 3, 31))
    assert films[2] == Film("Third", tmdb_id=30)

    server = Mock()
    server.query.return_value = fromstring("""
        <MediaContainer size="3">
          <Video type="movie" title="Local title" ratingKey="1" key="/library/metadata/1" year="1999">
            <Guid id="imdb://tt0000001"/><Guid id="tmdb://10"/>
          </Video>
          <Video type="movie" title="Second" ratingKey="2" key="/library/metadata/2" year="2016"/>
          <Video type="movie" title="Legacy" ratingKey="3" key="/library/metadata/3"
                 guid="com.plexapp.agents.themoviedb://30?lang=en" />
        </MediaContainer>
    """)
    library = MovieSection(
        server, fromstring('<Directory key="7" type="movie" title="Movies"/>')
    )
    report = ops._match_movies_in_plex(library, films)
    assert [item.ratingKey for item in report.found] == [1, 2, 3]
    assert not report.failed
    server.query.assert_called_once()
    request = urlsplit(server.query.call_args.args[0])
    assert request.path == "/library/sections/7/all"
    assert parse_qs(request.query)["includeGuids"] == ["1"]


def test_discovery_keeps_distinct_ids_even_with_identical_titles_and_years(monkeypatch):
    source = object.__new__(tmdb_search.TMDbSearch)
    source.tmdb = SimpleNamespace(api_key="test")
    response = Mock(status_code=200)
    response.json.return_value = {
        "page": 1,
        "total_pages": 1,
        "results": [
            {"id": key, "title": "Example", "release_date": "2011-01-02"}
            for key in (1, 1, 2)
        ],
    }
    monkeypatch.setattr(tmdb_search.requests, "get", Mock(return_value=response))
    films = source.discover_movies(company_id=1)
    assert [film.tmdb_id for film in films] == [1, 2]


def test_conflicting_id_cannot_override_exact_provider_match():
    wrong = movie("The Thing", 1982, 20)
    right = movie("La Cosa", 1982, 10, key=2)
    film = Film("The Thing", 1982, 10)
    assert ops.pick_plex_match(film, [wrong, right]) is right
    assert ops.pick_plex_match(film, [wrong]) is None


def test_multiple_editions_are_owned_but_require_selection(monkeypatch):
    first, second = movie("Example", 2000, 123), movie("Example", 2000, 123, key=2)
    index = FilmIndex([first, second])
    film = Film("Example", 2000, 123)
    assert index.resolve(film) == ("owned", [first, second])
    monkeypatch.setattr(ops, "read_index_or_skip", lambda *_: 2)
    assert ops.pick_plex_match(film, index) is second


@pytest.fixture
def library(monkeypatch):
    manager = Mock()
    library = manager.get_movie_library.return_value
    library.TYPE = "movie"
    for module in (features, ops):
        monkeypatch.setattr(module, "get_plex_manager", lambda *_: manager)
    monkeypatch.setattr(features, "clear_screen", lambda: None)
    monkeypatch.setattr(
        features, "pick_from_list_case_insensitive", lambda *_: "The Matrix"
    )
    return library


def test_scanner_separates_owned_missing_uncertain_and_future(library, capsys):
    tmdb = Mock()
    tmdb.get_movies_from_collection.return_value = [
        "The Matrix (1999)",
        "The Thing (1982)",
        "The Thing (2011)",
        "Unknown (2000)",
        Film("Future", 2999, 42, date(2999, 1, 1)),
    ]
    library.all.return_value = [
        movie("The Matrix", 1999),
        movie("The Thing", 1982),
        movie("Unknown", None),
    ]
    features.run_missing_movies_tool(tmdb, {}, Mock())
    output = capsys.readouterr().out
    assert "2 of 5 in Plex" in output
    assert "Missing from Plex (1)\n - The Thing (2011)" in output
    assert "Needs review (1)\n - Unknown (2000)" in output
    assert "Not yet released (1)\n - Future (2999)" in output
    assert library.mock_calls == [call.all()]


def test_scan_failure_never_claims_owned_or_missing(library, capsys):
    tmdb = Mock()
    tmdb.get_movies_from_collection.return_value = ["The Matrix (1999)"]
    library.all.side_effect = ConnectionError("private")
    features.run_missing_movies_tool(tmdb, {}, Mock())
    output = capsys.readouterr().out
    assert "Could not complete" in output
    assert "Missing from Plex" not in output and "private" not in output


def test_lookup_failure_blocks_partial_changes_and_reports_each_reason(
    library, monkeypatch, capsys
):
    library.search.side_effect = [
        [movie("Heat", 1995)],
        [],
        [movie("Alien 3", 1992)],
        TimeoutError("private"),
    ]
    monkeypatch.setattr(ops, "read_index_or_skip", lambda *_: None)
    ops.process_and_create_collection(
        "Example",
        ["Heat", "Absent", "Alien", "Timeout"],
        {"PLEX_URL": "http://example.invalid", "PLEX_TOKEN": "test"},
        Mock(),
    )
    output = capsys.readouterr().out.replace(Fore.RESET, "")
    assert "Found 1 movie in Plex" in output
    assert "Missing from Plex (1)\nAbsent" in output
    assert "Skipped (1)\nAlien" in output
    assert "Could not check (1)\nTimeout" in output
    assert "No collection changes" in output and "private" not in output
    assert library.mock_calls == [
        call.search(t) for t in ("Heat", "Absent", "Alien", "Timeout")
    ]


def test_title_fallback_excludes_remakes_from_uncertain_review(monkeypatch):
    film = Film("The Thing", 1982, 10)
    unknown = movie("The Thing", None)
    candidates = [movie("The Thing", 2011), unknown]
    select = Mock(return_value=1)
    monkeypatch.setattr(ops, "read_index_or_skip", select)
    assert ops.pick_plex_match(film, candidates) is unknown
    assert select.call_args.args[0] == 1


@pytest.mark.parametrize("problem", ["wrong_library", "connection_error"])
def test_unavailable_library_does_not_trigger_static_flow(library, problem, capsys):
    if problem == "wrong_library":
        library.TYPE = "show"
    else:
        library.all.side_effect = TimeoutError("private")
    ops.process_and_create_collection(
        "Example",
        [Film("Heat", 1995, 1)],
        {"PLEX_URL": "http://example.invalid", "PLEX_TOKEN": "test"},
        Mock(),
    )
    output = capsys.readouterr().out
    assert "No collection changes" in output and "private" not in output
    assert "Missing from Plex" not in output
    library.search.assert_not_called()
    library.createCollection.assert_not_called()


def test_unreleased_film_is_separate_from_missing_and_existing_copy(library):
    library.all.return_value = [movie("Existing", 2999, 42)]
    report = ops._match_movies_in_plex(
        library,
        [
            Film("Existing", 2999, 42, date(2999, 1, 1)),
            Film("Future", 2999, 43, date(2999, 1, 1)),
            Film("Missing", 2000, 44),
        ],
    )
    assert report.found == library.all.return_value
    assert [f.title for f in report.upcoming] == ["Future"]
    assert [f.title for f in report.missing] == ["Missing"]
    assert library.mock_calls == [call.all()]


def test_missing_release_date_does_not_imply_missing_from_plex(library, capsys):
    tmdb = Mock()
    film = Film.from_tmdb({"id": "777", "title": "Announced", "release_date": ""})
    tmdb.get_movies_from_collection.return_value = [film]
    library.all.return_value = []
    features.run_missing_movies_tool(tmdb, {}, Mock())
    output = capsys.readouterr().out
    assert "Release date unknown (1)\n - Announced" in output
    assert "Missing from Plex" not in output
    report = ops._match_movies_in_plex(library, [film])
    assert report.undated == [film]
    assert not report.missing


def test_verified_movies_flow_through_to_creation_once_per_plex_id(
    library, monkeypatch
):
    target = movie("Local title", 1999, 10)
    library.all.return_value = [target]
    library.search.return_value = []
    monkeypatch.setattr(ops, "read_line", lambda _: "y")
    ops.process_and_create_collection(
        "Example",
        [Film("Original title", 1999, 10), Film("Alternate", 1999, 10)],
        {"PLEX_URL": "http://example.invalid", "PLEX_TOKEN": "test"},
        Mock(),
    )
    library.createCollection.assert_called_once_with("Example", items=[target])
    library.all.assert_called_once_with()


def test_cancelling_edition_selection_discards_earlier_id_matches(library, monkeypatch):
    library.all.return_value = [
        movie("First", 2000, 10),
        movie("Second", 2001, 20, key=2),
        movie("Second", 2001, 20, key=3),
    ]
    monkeypatch.setattr(ops, "read_index_or_skip", Mock(side_effect=ops.UserAbort))
    pause = Mock()
    ops.process_and_create_collection(
        "Example",
        [Film("First", 2000, 10), Film("Second", 2001, 20)],
        {"PLEX_URL": "http://example.invalid", "PLEX_TOKEN": "test"},
        pause,
    )
    assert library.mock_calls == [call.all()]
    pause.assert_not_called()
