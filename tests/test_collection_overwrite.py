from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolkit import ops
from toolkit.input_handler import InputHandler


def movie(key, title, year=1999):
    return SimpleNamespace(ratingKey=key, title=title, year=year, type="movie")


@pytest.fixture
def overwrite_flow(monkeypatch):
    collection = Mock(title="Example", smart=False, ratingKey=100, subtype="movie")
    original = movie(1, "Alien", 1979)
    members = {"1": original}

    # Emulate PlexAPI's cached items until the collection is reloaded.
    def reload():
        collection.items.return_value = list(members.values())

    def add(items):
        members.update({str(item.ratingKey): item for item in items})

    def remove(items):
        for item in items:
            del members[str(item.ratingKey)]

    reload()
    collection.reload.side_effect = reload
    collection.addItems.side_effect = add
    collection.removeItems.side_effect = remove
    library = Mock()
    library.search.return_value = [collection]
    manager = Mock()
    manager.get_movie_library.return_value = library
    monkeypatch.setattr(ops, "get_plex_manager", Mock(return_value=manager))
    choice = Mock(return_value="o")
    confirmation = Mock(return_value="y")
    monkeypatch.setattr(InputHandler, "read_menu_choice", choice)
    monkeypatch.setattr(InputHandler, "read_line", confirmation)
    movies = [movie("42", "The Matrix")]
    pause = Mock()

    def run():
        ops.process_and_create_collection(
            "Example",
            movies,
            {"PLEX_TOKEN": "test-token", "PLEX_URL": "http://example.invalid"},
            pause,
            is_pre_matched=True,
        )

    return SimpleNamespace(
        collection=collection,
        library=library,
        choice=choice,
        confirmation=confirmation,
        movies=movies,
        run=run,
        members=members,
        original=original,
        add=add,
        remove=remove,
    )


@pytest.mark.parametrize("answer", [None, "", "n", "N", "   ", "no"])
def test_declining_overwrite_leaves_collection_untouched(overwrite_flow, answer):
    overwrite_flow.confirmation.return_value = answer

    overwrite_flow.run()

    overwrite_flow.confirmation.assert_called_once()
    overwrite_flow.collection.delete.assert_not_called()
    overwrite_flow.collection.removeItems.assert_not_called()
    overwrite_flow.collection.addItems.assert_not_called()
    overwrite_flow.library.createCollection.assert_not_called()


@pytest.mark.parametrize("answer", ["y", " Y "])
def test_confirmed_overwrite_updates_membership_in_place(
    overwrite_flow, answer, capsys
):
    flow = overwrite_flow
    flow.confirmation.return_value = answer
    flow.run()

    flow.confirmation.assert_called_once()
    flow.collection.addItems.assert_called_once_with(flow.movies)
    flow.collection.removeItems.assert_called_once_with([flow.original])
    flow.collection.delete.assert_not_called()
    flow.library.createCollection.assert_not_called()
    assert flow.members == {"42": flow.movies[0]}
    assert "Verified" in capsys.readouterr().out


def test_reviews_changes_and_verifies_additions_before_removing(overwrite_flow, capsys):
    flow = overwrite_flow
    retained = movie(9, "Arrival", 2016)
    flow.members["9"] = retained
    flow.movies.extend([movie("9", "Arrival", 2016), flow.movies[0]])

    def confirm(prompt):
        assert "Example" in prompt
        preview = capsys.readouterr().out
        assert "Add (1)" in preview and "The Matrix (1999)" in preview
        assert "Remove (1)" in preview and "Alien (1979)" in preview
        assert "Keep (1)" in preview and "Arrival (2016)" in preview
        flow.collection.addItems.assert_not_called()
        flow.collection.removeItems.assert_not_called()
        return "y"

    def remove(items):
        assert {str(i.ratingKey) for i in flow.collection.items()} == {"1", "9", "42"}
        flow.remove(items)

    flow.confirmation.side_effect = confirm
    flow.collection.removeItems.side_effect = remove
    flow.run()
    flow.collection.addItems.assert_called_once_with([flow.movies[0]])
    flow.collection.removeItems.assert_called_once_with([flow.original])
    assert flow.members == {"9": retained, "42": flow.movies[0]}


@pytest.mark.parametrize("only", ["add", "remove"])
def test_one_sided_changes_are_verified_without_empty_writes(
    overwrite_flow, only, capsys
):
    flow = overwrite_flow
    if only == "add":
        flow.members.clear()
    else:
        flow.members["42"] = flow.movies[0]
    flow.run()
    assert flow.collection.addItems.call_count == int(only == "add")
    assert flow.collection.removeItems.call_count == int(only == "remove")
    assert flow.members == {"42": flow.movies[0]}
    assert "Verified 1 movie" in capsys.readouterr().out


def test_interruption_preserves_unrelated_additions(overwrite_flow, capsys):
    flow = overwrite_flow

    def add(items):
        flow.add(items)
        flow.members["8"] = movie(8, "Someone else's addition")
        raise KeyboardInterrupt()

    flow.collection.addItems.side_effect = add
    flow.run()
    assert set(flow.members) == {"1", "8"}
    report = capsys.readouterr().out
    assert "Recovery incomplete" in report
    assert "Someone else's addition" in report


def test_unchanged_membership_needs_no_confirmation_or_write(overwrite_flow):
    flow = overwrite_flow
    flow.movies[:] = [flow.original]
    flow.run()
    flow.confirmation.assert_not_called()
    assert_no_writes(flow)


def assert_no_writes(flow):
    flow.collection.addItems.assert_not_called()
    flow.collection.removeItems.assert_not_called()
    flow.collection.delete.assert_not_called()
    flow.library.createCollection.assert_not_called()


@pytest.mark.parametrize(
    "problem",
    [
        "duplicate",
        "unavailable",
        "invalid_key",
        "missing_id",
        "incomplete",
        "read_error",
    ],
)
def test_unsafe_preview_stops_without_changes(overwrite_flow, problem):
    flow = overwrite_flow
    if problem == "duplicate":
        flow.library.search.return_value.append(Mock(title="EXAMPLE", smart=False))
    elif problem == "unavailable":
        flow.library.search.side_effect = ConnectionError()
    elif problem == "missing_id":
        flow.collection.ratingKey = None
    elif problem == "incomplete":
        flow.collection.childCount = 2
    elif problem == "invalid_key":
        flow.movies[0].ratingKey = None
    else:
        flow.collection.items.side_effect = ConnectionError()
    flow.run()
    flow.confirmation.assert_not_called()
    assert_no_writes(flow)


@pytest.mark.parametrize("change", ["members", "smart", "title", "ratingKey"])
def test_preview_is_rechecked_before_writing(overwrite_flow, change):
    flow = overwrite_flow

    def confirm(prompt):
        if change == "members":
            flow.members["2"] = movie(2, "Another film")
        else:
            setattr(
                flow.collection,
                change,
                {"smart": True, "title": "Other", "ratingKey": 101}[change],
            )
        return "y"

    flow.confirmation.side_effect = confirm
    flow.run()
    assert_no_writes(flow)


@pytest.mark.parametrize("mode", ["rejected", "partial", "ignored"])
def test_failed_additions_never_remove_originals(overwrite_flow, mode, capsys):
    flow = overwrite_flow
    flow.movies.append(movie(2, "Another film"))

    def add(items):
        if mode == "partial":
            flow.add(items[:1])
        if mode != "ignored":
            raise TimeoutError("private")

    flow.collection.addItems.side_effect = add
    flow.run()
    assert flow.members == {"1": flow.original}
    flow.collection.delete.assert_not_called()
    flow.library.createCollection.assert_not_called()
    output = capsys.readouterr().out
    assert "original membership" in output.lower()
    assert "private" not in output


def test_partial_removal_restores_originals_before_undoing_additions(
    overwrite_flow, capsys
):
    flow = overwrite_flow
    flow.members["2"] = movie(2, "Another film")
    original = flow.members.copy()

    def remove(items):
        if flow.original in items:
            flow.remove([flow.original])
            raise TimeoutError()
        assert original.keys() <= flow.members.keys()
        flow.remove(items)

    flow.collection.removeItems.side_effect = remove
    flow.run()
    assert flow.members == original
    assert "original membership" in capsys.readouterr().out.lower()


def test_silent_removal_failure_is_detected_and_recovered(overwrite_flow, capsys):
    flow = overwrite_flow

    def remove(items):
        if flow.original not in items:
            flow.remove(items)

    flow.collection.removeItems.side_effect = remove
    flow.run()
    assert flow.members == {"1": flow.original}
    assert "original membership" in capsys.readouterr().out.lower()


def test_incomplete_recovery_names_differences_and_protects_other_edits(
    overwrite_flow, capsys
):
    flow = overwrite_flow
    flow.members["2"] = movie(2, "Another film")

    def remove(items):
        flow.remove([flow.original])
        flow.members["3"] = movie(3, "Concurrent edit")
        raise TimeoutError()

    def add(items):
        if flow.original in items:
            raise ConnectionError()
        flow.add(items)

    flow.collection.addItems.side_effect = add
    flow.collection.removeItems.side_effect = remove
    flow.run()
    assert set(flow.members) == {"2", "3", "42"}
    output = capsys.readouterr().out
    assert "Recovery incomplete" in output
    report = output.split("Recovery incomplete")[-1]
    assert "Alien (1979)" in report and "The Matrix (1999)" in report
    assert "Concurrent edit" in report
    flow.collection.removeItems.assert_called_once()


def test_lost_connection_does_not_guess_what_to_undo(overwrite_flow, capsys):
    flow = overwrite_flow

    def add(items):
        flow.add(items)
        flow.collection.reload.side_effect = ConnectionError()
        raise TimeoutError()

    flow.collection.addItems.side_effect = add
    flow.run()
    flow.collection.removeItems.assert_not_called()
    assert "could not verify" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("choice", ["c", "C", "ESC"])
def test_cancelling_collection_menu_does_not_prompt_or_write(overwrite_flow, choice):
    overwrite_flow.choice.return_value = choice

    overwrite_flow.run()

    overwrite_flow.confirmation.assert_not_called()
    overwrite_flow.collection.delete.assert_not_called()
    overwrite_flow.collection.removeItems.assert_not_called()
    overwrite_flow.collection.addItems.assert_not_called()
    overwrite_flow.library.createCollection.assert_not_called()


@pytest.mark.parametrize("answer", ["n", "y"])
def test_new_collection_keeps_its_confirmation(overwrite_flow, answer):
    overwrite_flow.library.search.return_value = []
    overwrite_flow.confirmation.return_value = answer

    overwrite_flow.run()

    overwrite_flow.choice.assert_not_called()
    overwrite_flow.confirmation.assert_called_once()
    overwrite_flow.collection.delete.assert_not_called()
    if answer == "y":
        overwrite_flow.library.createCollection.assert_called_once_with(
            "Example", items=overwrite_flow.movies
        )
    else:
        overwrite_flow.library.createCollection.assert_not_called()


def test_append_adds_items_without_deleting_or_recreating(overwrite_flow):
    overwrite_flow.choice.return_value = "a"
    overwrite_flow.collection.items.return_value = []

    overwrite_flow.run()

    overwrite_flow.collection.addItems.assert_called_once_with(overwrite_flow.movies)
    overwrite_flow.confirmation.assert_not_called()
    overwrite_flow.collection.delete.assert_not_called()
    overwrite_flow.library.createCollection.assert_not_called()
