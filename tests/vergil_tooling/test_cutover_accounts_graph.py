"""Tests for ``lib/cutover/accounts`` and ``lib/cutover/graph``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from vergil_tooling.lib.cutover.accounts import (
    Accounts,
    AccountsError,
    bare_login,
    is_fleet,
    load_accounts,
)
from vergil_tooling.lib.cutover.graph import (
    Edge,
    FleetItem,
    GraphFileError,
    IssueFacts,
    LinkGraph,
    OutsideItem,
    read_graph,
    write_graph,
)

if TYPE_CHECKING:
    from pathlib import Path

GOOD = """
[[account]]
login = "WPhillipMoore"
type = "User"

[[account]]
login = "dependabot"
type = "Bot"
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "accounts.toml"
    path.write_text(text)
    return path


def test_load_accounts_lowers_logins_and_keeps_types(tmp_path: Path) -> None:
    accounts = load_accounts(write(tmp_path, GOOD))
    assert dict(accounts.types) == {"wphillipmoore": "User", "dependabot": "Bot"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not toml [", "cannot read"),
        ("", "no .*account"),
        ("account = [1]", "not a table"),
        ('[[account]]\ntype = "User"', "no login"),
        ('[[account]]\nlogin = "app/x"\ntype = "Bot"', "must be bare"),
        ('[[account]]\nlogin = "x[bot]"\ntype = "Bot"', "must be bare"),
        ('[[account]]\nlogin = "x"', "needs a type"),
        ('[[account]]\nlogin = "x"\ntype = "Organization"', "needs a type"),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\n[[account]]\nlogin = "X"\ntype = "Bot"',
            "twice",
        ),
    ],
)
def test_load_accounts_refuses(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(AccountsError, match=message):
        load_accounts(write(tmp_path, text))


def test_load_accounts_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(AccountsError, match="cannot read"):
        load_accounts(tmp_path / "missing.toml")


def test_load_accounts_without_a_mapping_has_no_forge_logins_or_ids(tmp_path: Path) -> None:
    accounts = load_accounts(write(tmp_path, GOOD))
    assert dict(accounts.forge_logins) == {}
    assert dict(accounts.github_ids) == {}


MAPPED = """
[[account]]
login = "WPhillipMoore"
type = "User"
forge_login = "WPhillipMoore-Forge"
github_id = 3788880

[[account]]
login = "dependabot"
type = "Bot"
"""


def test_load_accounts_keeps_forge_logins_as_written_and_ids_by_bare_login(tmp_path: Path) -> None:
    accounts = load_accounts(write(tmp_path, MAPPED))
    assert dict(accounts.types) == {"wphillipmoore": "User", "dependabot": "Bot"}
    assert dict(accounts.forge_logins) == {"wphillipmoore": "WPhillipMoore-Forge"}
    assert dict(accounts.github_ids) == {"wphillipmoore": 3788880}


def _two_users(alpha: str, beta: str) -> str:
    """Two User accounts, ``alpha`` and ``beta``, each with the mapping lines given for it."""
    return (
        f'[[account]]\nlogin = "alpha"\ntype = "User"\n{alpha}\n'
        f'[[account]]\nlogin = "beta"\ntype = "User"\n{beta}\n'
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "x"',
            "forge_login and github_id together",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\ngithub_id = 5',
            "forge_login and github_id together",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "  "\ngithub_id = 5',
            "non-blank string",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = 5\ngithub_id = 5',
            "non-blank string",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "x"\ngithub_id = 0',
            "positive integer",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "x"\ngithub_id = -4',
            "positive integer",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "x"\ngithub_id = "5"',
            "positive integer",
        ),
        (
            '[[account]]\nlogin = "x"\ntype = "User"\nforge_login = "x"\ngithub_id = true',
            "positive integer",
        ),
        (
            _two_users(
                'forge_login = "shared"\ngithub_id = 1', 'forge_login = "SHARED"\ngithub_id = 2'
            ),
            "forge login 'SHARED' is given to both 'alpha' and 'beta'",
        ),
        (
            _two_users('forge_login = "one"\ngithub_id = 7', 'forge_login = "two"\ngithub_id = 7'),
            "GitHub id 7 is given to both 'alpha' and 'beta'",
        ),
    ],
)
def test_load_accounts_refuses_a_bad_mapping(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(AccountsError, match=message):
        load_accounts(write(tmp_path, text))


@pytest.mark.parametrize(
    ("login", "account_type", "expected"),
    [
        ("wphillipmoore", "User", True),
        ("WPHILLIPMOORE", "User", True),
        ("app/dependabot", "Bot", True),
        ("dependabot[bot]", "Bot", True),
        ("app/dependabot[bot]", "Bot", True),
        ("dependabot", "User", False),
        ("wphillipmoore", "Bot", False),
        ("wphillipmoore", None, False),
        ("someone-else", "User", False),
    ],
)
def test_is_fleet(login: str, account_type: str | None, expected: bool) -> None:
    accounts = Accounts({"wphillipmoore": "User", "dependabot": "Bot"})
    assert is_fleet(login, account_type, accounts) is expected


def test_bare_login() -> None:
    assert bare_login("app/Foo[bot]") == "foo"


def sample() -> LinkGraph:
    return LinkGraph(
        org="org",
        captured_at="2026-12-15T00:00:00Z",
        issues={
            "b#2": IssueFacts("OPEN", ("x", "a")),
            "a#1": IssueFacts("CLOSED", ()),
        },
        edges=[
            Edge("ordering", "b#2", "a#1", "native-blocked-by", replay=True, outside=False),
            Edge("membership", "a#1", "b#2", "sub-issue", replay=False, outside=True),
        ],
        continuations={"z#9": "a#1"},
        outside_items=[
            OutsideItem("review", "b#2", 2, "bob"),
            OutsideItem("comment", "a#1", 1, "al"),
        ],
        fleet_items=[
            FleetItem("review", "b#2", 5, "wphillipmoore", 3788880),
            FleetItem("issue-body", "a#1", 4, "dependabot", 49699333),
        ],
    )


def test_graph_round_trips_sorted(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    write_graph(path, sample())
    loaded = read_graph(path)
    assert [e.dependent for e in loaded.edges] == ["a#1", "b#2"]
    assert [i.kind for i in loaded.outside_items] == ["comment", "review"]
    assert loaded.fleet_items == [
        FleetItem("issue-body", "a#1", 4, "dependabot", 49699333),
        FleetItem("review", "b#2", 5, "wphillipmoore", 3788880),
    ]
    assert loaded.issues["b#2"] == IssueFacts("OPEN", ("a", "x"))
    assert loaded.continuations == {"z#9": "a#1"}
    assert loaded.edges[0].replay is False
    assert loaded.edges[0].outside is True
    text = path.read_text()
    assert text.endswith("}\n")
    assert text == json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n"


def test_graph_rewrite_is_byte_identical(tmp_path: Path) -> None:
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    write_graph(first, sample())
    write_graph(second, read_graph(first))
    assert first.read_bytes() == second.read_bytes()


def test_a_graph_without_fleet_items_has_none(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    write_graph(path, LinkGraph("org", "t", {}, [], {}, []))
    assert read_graph(path).fleet_items == []


def test_read_graph_refuses_a_missing_or_unparsable_file(tmp_path: Path) -> None:
    with pytest.raises(GraphFileError, match="cannot read"):
        read_graph(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(GraphFileError, match="cannot read"):
        read_graph(bad)


def good_document(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "graph.json"
    write_graph(path, sample())
    document: dict[str, Any] = json.loads(path.read_text())
    return document


def _bad_version(d: dict[str, Any]) -> None:
    d["version"] = 99


def _no_org(d: dict[str, Any]) -> None:
    del d["org"]


def _issues_not_object(d: dict[str, Any]) -> None:
    d["issues"] = []


def _issue_not_object(d: dict[str, Any]) -> None:
    d["issues"]["a#1"] = 1


def _edges_not_list(d: dict[str, Any]) -> None:
    d["edges"] = {}


def _edge_kind(d: dict[str, Any]) -> None:
    d["edges"][0]["kind"] = "other"


def _edge_flag(d: dict[str, Any]) -> None:
    d["edges"][0]["replay"] = "yes"


def _item_id(d: dict[str, Any]) -> None:
    d["outside_items"][0]["item_id"] = True


def _item_ref(d: dict[str, Any]) -> None:
    d["outside_items"][0]["ref"] = 3


def _top_level_list(d: dict[str, Any]) -> None:
    d.clear()


def _version_one(d: dict[str, Any]) -> None:
    d["version"] = 1
    del d["fleet_items"]


def _fleet_not_list(d: dict[str, Any]) -> None:
    d["fleet_items"] = {}


def _fleet_author_id_bool(d: dict[str, Any]) -> None:
    d["fleet_items"][0]["author_id"] = True


def _fleet_author_id_missing(d: dict[str, Any]) -> None:
    del d["fleet_items"][0]["author_id"]


def _fleet_kind(d: dict[str, Any]) -> None:
    d["fleet_items"][0]["kind"] = "other"


def _fleet_author(d: dict[str, Any]) -> None:
    d["fleet_items"][0]["author"] = 7


@pytest.mark.parametrize(
    "corrupt",
    [
        _bad_version,
        _no_org,
        _issues_not_object,
        _issue_not_object,
        _edges_not_list,
        _edge_kind,
        _edge_flag,
        _item_id,
        _item_ref,
        _top_level_list,
        _version_one,
        _fleet_not_list,
        _fleet_author_id_bool,
        _fleet_author_id_missing,
        _fleet_kind,
        _fleet_author,
    ],
)
def test_read_graph_refuses_a_malformed_file(tmp_path: Path, corrupt: Any) -> None:
    document = good_document(tmp_path)
    corrupt(document)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(document))
    with pytest.raises(GraphFileError, match="not a link graph file"):
        read_graph(path)


def test_read_graph_refuses_a_document_that_is_not_an_object(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[]")
    with pytest.raises(GraphFileError, match="not a link graph file"):
        read_graph(path)
