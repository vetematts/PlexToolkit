"""Exercise the terminal workflow without connecting to a Plex server."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from toolkit import features, ops
from toolkit.input_handler import InputHandler
from toolkit.services.collection_manager import CollectionManager


@pytest.fixture
def flow(monkeypatch):
    config = {"PLEX_TOKEN": "test", "PLEX_URL": "http://example.invalid"}
    library = Mock(TYPE="movie")
    library.search.return_value = []
    library.all.return_value = [SimpleNamespace(studio="A24 Films")]
    manager = Mock()
    manager.get_movie_library.return_value = library
    for module in (ops, features):
        monkeypatch.setattr(module, "get_plex_manager", lambda *_: manager)

    confirm = Mock(return_value="y")
    menu = Mock(return_value="c")
    monkeypatch.setattr(InputHandler, "read_line", confirm)
    monkeypatch.setattr(InputHandler, "read_menu_choice", menu)
    pause = Mock()

    default_rule = {"studio": "A24"}

    def run(rule=default_rule):
        ops.process_and_create_collection(
            "A24",
            library.all.return_value,
            config,
            pause,
            is_pre_matched=True,
            smart_filter=rule,
        )
        pause.assert_called_once_with()

    return SimpleNamespace(
        run=run, library=library, confirm=confirm, menu=menu, config=config, pause=pause
    )


def collection(title="A24", smart=True):
    result = Mock(title=title, smart=smart)
    result.filters.return_value = {"libtype": "movie", "filters": {"year": "2020"}}
    return result


def assert_untouched(flow, *targets):
    flow.library.createCollection.assert_not_called()
    flow.library.createSmartCollection.assert_not_called()
    flow.menu.assert_not_called()
    for target in targets:
        target.updateFilters.assert_not_called()
        target.addItems.assert_not_called()
        target.delete.assert_not_called()


def test_new_smart_collection_ignores_partial_title(flow):
    other = collection("A24 Favourites")
    flow.library.search.return_value = [other]
    flow.run()
    flow.confirm.assert_called_once()
    assert "A24" in flow.confirm.call_args.args[0]
    flow.library.createCollection.assert_called_once_with(
        "A24", smart=True, libtype="movie", filters={"studio": "A24"}
    )
    other.delete.assert_not_called()
    other.updateFilters.assert_not_called()


def test_update_only_exact_target_after_confirmation(flow):
    other, target = collection("A24 Favourites"), collection("a24")
    target.filters.return_value.update(sort=["movie.year:desc"], limit=10)
    flow.library.search.return_value = [other, target]

    def confirm(prompt):
        assert "a24" in prompt and "A24" in prompt
        target.updateFilters.assert_not_called()
        return " Y "

    flow.confirm.side_effect = confirm
    flow.run()
    flow.confirm.assert_called_once()
    target.updateFilters.assert_called_once_with(
        libtype="movie", filters={"studio": "A24"}, sort=["movie.year:desc"], limit=10
    )
    target.delete.assert_not_called()
    assert_untouched(flow, other)


@pytest.mark.parametrize("answer", [None, "", "n", "unexpected"])
@pytest.mark.parametrize("existing", [False, True])
def test_cancellation_never_enters_static_flow(flow, existing, answer):
    target = collection()
    flow.library.search.return_value = [target] if existing else []
    flow.confirm.return_value = answer
    flow.run()
    flow.confirm.assert_called_once()
    assert_untouched(flow, target)


@pytest.mark.parametrize("conflict", ["duplicate", "static", "wrong_type"])
def test_unsafe_target_stops_before_confirmation(flow, conflict):
    targets = [collection(smart=conflict != "static")]
    if conflict == "duplicate":
        targets.append(collection("a24"))
    if conflict == "wrong_type":
        targets[0].filters.return_value["libtype"] = "episode"
    flow.library.search.return_value = targets
    flow.run()
    flow.confirm.assert_not_called()
    assert_untouched(flow, *targets)


@pytest.mark.parametrize(
    "rule", [{}, {"studio": "   "}, {"studio": "A24", "year": 2016}]
)
def test_invalid_rules_are_never_widened_or_converted_to_static(flow, rule):
    flow.run(rule=rule)
    flow.confirm.assert_not_called()
    assert_untouched(flow)


def test_non_movie_library_stops_before_search(flow):
    flow.library.TYPE = "show"
    flow.run()
    flow.library.search.assert_not_called()
    flow.confirm.assert_not_called()
    assert_untouched(flow)


@pytest.mark.parametrize("failure", ["lookup", "read_rules", "create", "update"])
def test_plex_failure_stops_without_retry_or_conversion(flow, failure, capsys):
    target = collection()
    flow.library.search.return_value = [] if failure == "create" else [target]
    operation = {
        "lookup": flow.library.search,
        "read_rules": target.filters,
        "create": flow.library.createCollection,
        "update": target.updateFilters,
    }[failure]
    operation.side_effect = ConnectionError(
        "Server unavailable at ?X-Plex-Token=private"
    )
    flow.run()
    message = capsys.readouterr().out
    assert "failed" in message.lower()
    assert "private" not in message
    operation.assert_called_once()
    assert flow.library.createCollection.call_count == int(failure == "create")
    assert target.updateFilters.call_count == int(failure == "update")
    target.delete.assert_not_called()
    flow.menu.assert_not_called()


def test_static_workflow_leaves_even_empty_smart_collections_intact(flow):
    # Plex collections use their item count for truth testing.
    target = MagicMock(title="A24", smart=True)
    target.__bool__.return_value = False
    flow.library.search.return_value = [target]
    flow.menu.return_value = "o"
    flow.run(rule=None)
    assert_untouched(flow, target)
    assert (
        CollectionManager(flow.library).handle_existing_collection(
            "A24", [], flow.pause
        )
        == "cancel"
    )
    assert_untouched(flow, target)


@pytest.mark.parametrize("choice", [None, "", "maybe", " Y ", "n"])
def test_studio_selection_requires_explicit_choice(flow, monkeypatch, choice):
    monkeypatch.setattr(features, "clear_screen", lambda: None)
    flow.menu.return_value = "3"
    flow.confirm.side_effect = [" A24 ", choice]
    result = features.run_studio_mode(None, flow.config, flow.pause)
    if choice in (None, "", "maybe"):
        assert result == (None, None, False, None)
    else:
        expected = {"studio": "A24"} if choice == " Y " else None
        assert result == ("A24", flow.library.all.return_value, True, expected)
