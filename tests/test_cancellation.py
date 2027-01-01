"""Exercise the terminal prompts with keystrokes and offline library data."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from toolkit import features, ops
from toolkit.input_handler import InputHandler


@pytest.fixture
def keyboard(monkeypatch):
    monkeypatch.setattr(features, "clear_screen", lambda: None)
    monkeypatch.setattr(InputHandler, "_terminal_mode", nullcontext)
    keys = Mock()
    monkeypatch.setattr(InputHandler, "_read_char_raw", keys)
    return keys


@pytest.fixture
def matching(monkeypatch):
    first = SimpleNamespace(title="Arrival", year=2016, ratingKey=1)
    sequel = SimpleNamespace(title="Alien 3", year=1992, ratingKey=2)
    last = SimpleNamespace(title="The Matrix", year=1999, ratingKey=3)
    library = Mock()
    library.search.side_effect = [[first], [sequel], [last], []]
    manager = Mock()
    manager.get_movie_library.return_value = library
    monkeypatch.setattr(ops, "get_plex_manager", lambda *_: manager)
    pause = Mock()

    def run():
        ops.process_and_create_collection(
            "Sci-fi",
            ["Arrival", "Alien", "The Matrix"],
            {"PLEX_TOKEN": "test", "PLEX_URL": "http://example.invalid"},
            pause,
        )

    return SimpleNamespace(
        library=library, run=run, pause=pause, first=first, last=last
    )


@pytest.mark.parametrize("keys", ["\x1b", "1\x1b", "\x03", "esc\n", "ESCAPE\n"])
def test_cancel_stops_matching_even_after_an_exact_match(
    keyboard, matching, keys, capsys
):
    keyboard.side_effect = keys
    matching.run()

    assert matching.library.mock_calls == [call.search("Arrival"), call.search("Alien")]
    assert keyboard.call_count == len(keys)
    matching.pause.assert_not_called()
    output = capsys.readouterr().out
    assert "Cancelled" in output
    assert "Error searching" not in output
    assert "Proceed to create" not in output


def test_interrupt_during_search_discards_previous_matches(matching, capsys):
    matching.library.search.side_effect = [[matching.first], KeyboardInterrupt()]
    matching.run()
    assert matching.library.mock_calls == [call.search("Arrival"), call.search("Alien")]
    assert "Cancelled" in capsys.readouterr().out


@pytest.mark.parametrize("keys", ["s\n", " S \n", "\n0\ns\n"])
def test_skip_only_omits_the_reviewed_movie(keyboard, matching, keys, capsys):
    keyboard.side_effect = keys + "y\n"
    matching.run()

    matching.library.createCollection.assert_called_once_with(
        "Sci-fi", items=[matching.first, matching.last]
    )
    output = capsys.readouterr().out
    assert "Skipped (1)" in output
    assert "Missing from Plex" not in output


@pytest.mark.parametrize("method", ["2", "4"], ids=["online", "built-in"])
@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("\x1b", None),
        ("Some text\x1b", None),
        ("\x03", None),
        ("\n", "A24"),
        ("   \n", "A24"),
        ("  Weekend  \n", "Weekend"),
    ],
)
def test_list_name_default_requires_enter(
    keyboard, monkeypatch, method, keys, expected, capsys
):
    titles = ["Moonlight"]
    monkeypatch.setattr(
        features.scraper, "scrape_wikipedia_film_list", lambda _: titles
    )
    monkeypatch.setattr(features, "load_fallback_data", lambda _: {"A24": titles})
    keyboard.side_effect = method + "A24\n" + keys
    result = features.run_studio_mode(None, {}, Mock())

    if expected is None:
        assert result == (None, None, False, None)
    else:
        assert result == (expected, titles, False, None)
    prompt = capsys.readouterr().out
    assert "Enter for 'A24'" in prompt
    assert "Esc to cancel" in prompt


def test_manual_escape_discards_the_whole_draft(keyboard):
    pause = Mock()
    keyboard.side_effect = "Weekend\nArrival\nAlien\x1b"
    assert features.run_manual_mode(pause) == (None, None)
    pause.assert_not_called()


def test_name_without_default_requires_input_and_blank_title_finishes(keyboard):
    keyboard.side_effect = "   \nWeekend\nArrival\n\n"
    assert features.run_manual_mode(Mock()) == ("Weekend", ["Arrival"])


def test_blank_required_name_can_still_be_cancelled(keyboard):
    keyboard.side_effect = "\n\x1b"
    assert features.run_manual_mode(Mock()) == (None, None)
    assert keyboard.call_count == 2


@pytest.mark.parametrize("online", [False, True])
def test_franchise_naming_can_be_cancelled_after_a_blank_line(
    keyboard, monkeypatch, online
):
    monkeypatch.setattr(features, "load_fallback_data", lambda _: {"Alien": ["Alien"]})
    tmdb = Mock() if online else None
    keyboard.side_effect = "Alien\n\n\x1b"
    assert features.run_franchise_mode(tmdb, Mock()) == (None, None)


def test_discovery_name_can_be_cancelled_after_search(keyboard):
    tmdb = Mock()
    tmdb.discover_movies.return_value = ["Moonlight"]
    keyboard.side_effect = "1A24\n\n\x1b"
    assert features.run_studio_mode(tmdb, {}, Mock()) == (None, None, False, None)
    tmdb.discover_movies.assert_called_once()
