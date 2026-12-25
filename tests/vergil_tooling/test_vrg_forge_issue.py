from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_forge_issue
from vergil_tooling.lib.epics import IssueRef
from vergil_tooling.lib.forgejo import issues
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SLUG = f"{OWNER}/{REPO}"


def _ref(n: int) -> IssueRef:
    return IssueRef(OWNER, REPO, n)


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        monkeypatch.setattr(vrg_forge_issue, "forge_client", lambda: ForgejoClient(f.origin, "t"))
        yield f


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    rc = vrg_forge_issue.main(argv)
    out = capsys.readouterr()
    return rc, out.out, out.err


def _body(tmp_path: Path, text: str = "the body") -> str:
    path = tmp_path / "body.md"
    path.write_text(text)
    return str(path)


def test_read_shows_original_author(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.add_issue(
        1, title="T", body="B", labels=("epic",), author="migrator", original_author="out"
    )
    fake.add_comment(1, "fleet words", author="agent")
    fake.add_comment(1, "outside words", author="migrator", original_author="stranger")

    rc, out, _ = _run(["read", f"{_SLUG}#1"], capsys)

    assert rc == 0
    assert "== org/repo#1 issue open: T" in out
    assert "labels: epic" in out
    assert "-- body by migrator (original author: out)\nB" in out
    assert "by agent\nfleet words" in out
    assert "by migrator (original author: stranger)\noutside words" in out
    assert out.count("original author:") == 2  # shown only where one is set


def test_read_a_pull_request_with_no_labels(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, pull=True)
    _, out, _ = _run(["read", f"{_SLUG}#1"], capsys)
    assert "pull request open" in out
    assert "labels: (none)" in out


def test_read_json(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.add_issue(1, labels=("b", "a"), original_author="out")
    fake.add_comment(1, "c", author="agent")

    rc, out, _ = _run(["read", f"{_SLUG}#1", "--json"], capsys)

    data = json.loads(out)
    assert rc == 0
    assert data["ref"] == f"{_SLUG}#1"
    assert data["labels"] == ["a", "b"]
    assert data["original_author"] == "out"
    assert data["comments"] == [
        {
            "id": 1,
            "body": "c",
            "author": "agent",
            "original_author": None,
            "migrated": False,
        }
    ]


@pytest.mark.parametrize(
    ("author", "original", "migrated"),
    [
        ("Ghost", "", True),
        ("migrator", "", True),
        ("migrator", "out", False),
        ("agent", "", False),
    ],
)
def test_read_json_flags_unknown_authorship_of_the_issue(
    fake: ForgeFake,
    capsys: pytest.CaptureFixture[str],
    author: str,
    original: str,
    migrated: bool,
) -> None:
    fake.add_issue(1, author=author, original_author=original)

    rc, out, _ = _run(["read", f"{_SLUG}#1", "--json"], capsys)

    assert rc == 0
    assert json.loads(out)["migrated"] is migrated


def test_read_json_flags_unknown_authorship_of_each_comment(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1)
    fake.add_comment(1, "ghost words", author="Ghost")
    fake.add_comment(1, "migrated words", author="migrator")
    fake.add_comment(1, "kept words", author="migrator", original_author="stranger")
    fake.add_comment(1, "fleet words", author="agent")

    _, out, _ = _run(["read", f"{_SLUG}#1", "--json"], capsys)

    comments = json.loads(out)["comments"]
    assert [cm["migrated"] for cm in comments] == [True, True, False, False]
    assert [cm["author"] for cm in comments] == ["Ghost", "migrator", "migrator", "agent"]


def test_read_text_names_no_author_for_unknown_authorship(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, body="B", author="Ghost")
    fake.add_comment(1, "ghost words", author="Ghost")
    fake.add_comment(1, "migrated words", author="migrator")
    fake.add_comment(1, "kept words", author="migrator", original_author="stranger")
    fake.add_comment(1, "fleet words", author="agent")

    rc, out, _ = _run(["read", f"{_SLUG}#1"], capsys)

    assert rc == 0
    assert "-- body by unknown author (migrated; posted as Ghost)\nB" in out
    assert "by unknown author (migrated; posted as Ghost)\nghost words" in out
    assert "by unknown author (migrated; posted as migrator)\nmigrated words" in out
    assert "by migrator (original author: stranger)\nkept words" in out
    assert "by agent\nfleet words" in out
    assert "by Ghost\n" not in out
    assert "by migrator\n" not in out


def test_create_with_epic_adds_membership(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake.add_issue(1, labels=("epic",))
    fake.add_label("x")
    fake.add_label("y")

    rc, out, _ = _run(
        ["create", "--repo", _SLUG, "--title", "T", "--body-file", _body(tmp_path),
         "--label", "x", "--label", "y", "--epic", f"{_SLUG}#1"],
        capsys,
    )  # fmt: skip

    new = _ref(100)
    assert (rc, out.strip()) == (0, new.slug)
    c = ForgejoClient(fake.origin, "t")
    assert issues.dependencies(c, _ref(1)) == [new]  # the epic depends on the new issue
    assert issues.dependencies(c, new) == []
    assert issues.get_issue(c, new).labels == frozenset({"x", "y"})
    assert issues.get_issue(c, new).body == "the body"


def test_create_with_blocked_by_adds_ordering(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake.add_issue(1)
    fake.add_issue(2)

    rc, _, _ = _run(
        ["create", "--repo", _SLUG, "--title", "T", "--body-file", _body(tmp_path),
         "--blocked-by", f"{_SLUG}#1", "--blocked-by", f"{_SLUG}#2"],
        capsys,
    )  # fmt: skip

    c = ForgejoClient(fake.origin, "t")
    assert rc == 0
    assert issues.dependencies(c, _ref(100)) == [_ref(1), _ref(2)]  # the new issue depends on them


def test_create_reads_the_body_from_stdin(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    rc, _, _ = _run(["create", "--repo", _SLUG, "--title", "T", "--body-file", "-"], capsys)
    assert rc == 0
    assert fake.issues[100]["body"] == "from stdin"


def test_create_names_the_issue_when_a_later_step_fails(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, out, err = _run(
        ["create", "--repo", _SLUG, "--title", "T", "--body-file", _body(tmp_path),
         "--epic", f"{_SLUG}#7"],
        capsys,
    )  # fmt: skip
    assert rc == 1
    assert out == ""
    assert f"created {_SLUG}#100, not finished" in err


def test_create_names_the_created_issue_when_its_label_fails(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/issues/100/labels", 422, {"message": "no label"})
    rc, out, err = _run(
        ["create", "--repo", _SLUG, "--title", "T", "--body-file", _body(tmp_path),
         "--label", "nope"],
        capsys,
    )  # fmt: skip
    assert (rc, out) == (1, "")
    assert "vrg-forge-issue:" in err
    assert f"issue {_SLUG}#100 was created, but labelling it failed" in err


def test_read_of_a_reshaped_row_exits_1_naming_the_field(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1)
    fake.issues[1]["user"]["login"] = None
    rc, out, err = _run(["read", f"{_SLUG}#1"], capsys)
    assert (rc, out) == (1, "")
    assert "vrg-forge-issue:" in err
    assert f"{_SLUG}#1" in err
    assert "null 'login'" in err


def test_read_of_a_comment_count_mismatch_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1)
    fake.add_comment(1, "one", author="agent")
    fake.issues[1]["comments"] = 2
    rc, out, err = _run(["read", f"{_SLUG}#1"], capsys)
    assert (rc, out) == (1, "")
    assert "returned 1 comments, but the issue says it has 2" in err


def test_comment(fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    fake.add_issue(1)
    rc, out, _ = _run(["comment", f"{_SLUG}#1", "--body-file", _body(tmp_path, "hi")], capsys)
    assert (rc, out.strip()) == (0, "1")
    assert fake.comments[1][0]["body"] == "hi"


def test_label_add_of_an_unknown_label_exits_1_naming_it(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, labels=("keep",))
    rc, out, err = _run(["label", "add", f"{_SLUG}#1", "nope"], capsys)
    assert (rc, out) == (1, "")
    assert "vrg-forge-issue:" in err
    assert "'nope'" in err
    c = ForgejoClient(fake.origin, "t")
    assert issues.get_issue(c, _ref(1)).labels == frozenset({"keep"})


def test_label_add_and_remove(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.add_issue(1, labels=("keep",))
    fake.add_label("a")
    fake.add_label("b")
    assert _run(["label", "add", f"{_SLUG}#1", "a", "b"], capsys)[0] == 0
    assert _run(["label", "remove", f"{_SLUG}#1", "a", "keep"], capsys)[0] == 0
    c = ForgejoClient(fake.origin, "t")
    assert issues.get_issue(c, _ref(1)).labels == frozenset({"b"})


def test_close_and_blocked_close(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.add_issue(1)
    fake.add_issue(2)
    fake.add_issue(3)
    assert _run(["dep", "add", f"{_SLUG}#1", f"{_SLUG}#2"], capsys)[0] == 0

    rc, _, err = _run(["close", f"{_SLUG}#1"], capsys)
    assert rc == 1
    assert "blocked by open issues: org/repo#2" in err
    assert fake.issues[1]["state"] == "open"

    assert _run(["close", f"{_SLUG}#3"], capsys)[0] == 0
    assert fake.issues[3]["state"] == "closed"


def test_dep_add_list_remove(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.add_issue(1)
    fake.add_issue(2)
    assert _run(["dep", "add", f"{_SLUG}#1", f"{_SLUG}#2"], capsys)[0] == 0

    _, out, _ = _run(["dep", "list", f"{_SLUG}#1"], capsys)
    assert out == "depends on:\n  org/repo#2\nblocks:\n"
    _, out, _ = _run(["dep", "list", f"{_SLUG}#2"], capsys)
    assert out == "depends on:\nblocks:\n  org/repo#1\n"

    assert _run(["dep", "remove", f"{_SLUG}#1", f"{_SLUG}#2"], capsys)[0] == 0
    assert fake.deps[1] == []


def test_a_forge_error_exits_1_naming_the_path(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = _run(["read", f"{_SLUG}#9"], capsys)
    assert (rc, out) == (1, "")
    assert "vrg-forge-issue:" in err
    assert "/issues/9" in err
    assert "404" in err


def test_a_bad_ref_exits_1(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, err = _run(["read", "#1"], capsys)
    assert rc == 1
    assert "cannot resolve repo" in err


def test_an_unreadable_body_file_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, _, err = _run(
        ["create", "--repo", _SLUG, "--title", "T", "--body-file", str(tmp_path / "none")], capsys
    )
    assert rc == 1
    assert "none" in err


def test_a_missing_credential_exits_1_naming_the_path(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token /h/forge-human-token holds no token")

    monkeypatch.setattr(vrg_forge_issue, "forge_client", refuse)
    rc, _, err = _run(["close", f"{_SLUG}#1"], capsys)
    assert rc == 1
    assert "/h/forge-human-token" in err


@pytest.mark.parametrize(
    "argv",
    [["dep", "add", f"{_SLUG}#1"], ["dep", "list", f"{_SLUG}#1", f"{_SLUG}#2"]],
)
def test_dep_arguments_are_checked(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_issue.parse_args(argv)
    assert exc.value.code == 2
    assert "dep add and remove take a blocker" in capsys.readouterr().err


@pytest.fixture()
def listed(fake: ForgeFake) -> ForgeFake:
    """Three items: an open issue, a closed issue and an open pull request."""
    fake.add_issue(1, title="Alpha fix", labels=("epic",), body="about parsers")
    fake.add_issue(2, title="Beta", state="closed", labels=("epic", "x"))
    fake.add_issue(3, title="Gamma pull", pull=True)
    return fake


def test_list_prints_every_item_by_default(
    listed: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = _run(["list", "--repo", _SLUG], capsys)
    assert (rc, err) == (0, "")
    assert out == (
        f"{_SLUG}#1\topen\tAlpha fix\n{_SLUG}#2\tclosed\tBeta\n{_SLUG}#3\topen\tGamma pull\n"
    )


@pytest.mark.parametrize(
    ("extra", "numbers"),
    [
        (["--state", "open"], [1, 3]),
        (["--state", "closed"], [2]),
        (["--label", "epic"], [1, 2]),
        (["--label", "epic", "--label", "x"], [2]),
        (["--search", "PARSERS"], [1]),
        (["--kind", "pulls"], [3]),
        (["--kind", "issues", "--state", "closed"], [2]),
        ([], [1, 2, 3]),
    ],
)
def test_list_applies_its_filters(
    listed: ForgeFake, capsys: pytest.CaptureFixture[str], extra: list[str], numbers: list[int]
) -> None:
    rc, out, _ = _run(["list", "--repo", _SLUG, *extra], capsys)
    assert rc == 0
    assert [line.split("\t")[0] for line in out.splitlines()] == [f"{_SLUG}#{n}" for n in numbers]


def test_list_json_gives_one_object_per_item(
    listed: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    listed.add_issue(4, title="Delta", author="Ghost", labels=("b", "a"))
    rc, out, _ = _run(["list", "--repo", _SLUG, "--json", "--kind", "issues"], capsys)
    assert rc == 0
    assert json.loads(out) == [
        {
            "ref": f"{_SLUG}#1",
            "title": "Alpha fix",
            "state": "open",
            "labels": ["epic"],
            "author": "agent",
            "original_author": None,
            "migrated": False,
            "is_pull": False,
        },
        {
            "ref": f"{_SLUG}#2",
            "title": "Beta",
            "state": "closed",
            "labels": ["epic", "x"],
            "author": "agent",
            "original_author": None,
            "migrated": False,
            "is_pull": False,
        },
        {
            "ref": f"{_SLUG}#4",
            "title": "Delta",
            "state": "open",
            "labels": ["a", "b"],
            "author": "Ghost",
            "original_author": None,
            "migrated": True,
            "is_pull": False,
        },
    ]


def test_list_json_of_no_items_is_an_empty_list(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, _ = _run(["list", "--repo", _SLUG, "--json"], capsys)
    assert (rc, json.loads(out)) == (0, [])


def test_list_with_a_bad_repo_exits_1(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = _run(["list", "--repo", "norepo"], capsys)
    assert (rc, out) == (1, "")
    assert "must be <owner>/<repo>" in err


def test_list_of_a_failed_read_exits_1(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.force("GET", f"/api/v1/repos/{_SLUG}/issues", 500, {"message": "down"})
    rc, out, err = _run(["list", "--repo", _SLUG], capsys)
    assert (rc, out) == (1, "")
    assert "/issues" in err
    assert "500" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["list", "--repo", _SLUG, "--state", "merged"],
        ["list", "--repo", _SLUG, "--kind", "pull"],
        ["ensure-label", "--repo", _SLUG],
    ],
)
def test_new_subcommand_arguments_are_checked(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_issue.parse_args(argv)
    assert exc.value.code == 2


def test_edit_replaces_the_body_from_a_file(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake.add_issue(1, body="old", labels=("keep",))
    rc, out, _ = _run(["edit", f"{_SLUG}#1", "--body-file", _body(tmp_path, "new\nbody")], capsys)
    assert (rc, out) == (0, "")
    assert fake.issues[1]["body"] == "new\nbody"
    assert fake.issues[1]["labels"] == [{"name": "keep", "id": 1}]


def test_edit_reads_the_body_from_stdin(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.add_issue(1)
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert _run(["edit", f"{_SLUG}#1", "--body-file", "-"], capsys)[0] == 0
    assert fake.issues[1]["body"] == "from stdin"


def test_edit_of_a_missing_issue_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, _, err = _run(["edit", f"{_SLUG}#9", "--body-file", _body(tmp_path)], capsys)
    assert rc == 1
    assert "/issues/9" in err


def test_edit_with_an_unreadable_file_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake.add_issue(1, body="old")
    rc, _, err = _run(["edit", f"{_SLUG}#1", "--body-file", str(tmp_path / "none")], capsys)
    assert rc == 1
    assert "none" in err
    assert fake.issues[1]["body"] == "old"


def test_reopen_sets_a_closed_issue_open(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, state="closed")
    assert _run(["reopen", f"{_SLUG}#1"], capsys) == (0, "", "")
    assert fake.issues[1]["state"] == "open"


def test_reopen_of_a_missing_issue_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, out, err = _run(["reopen", f"{_SLUG}#9"], capsys)
    assert (rc, out) == (1, "")
    assert "/issues/9" in err


def test_ensure_label_says_created_or_exists(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_issue(1, labels=("epic",))
    rc, out, err = _run(["ensure-label", "--repo", _SLUG, "epic", "bug"], capsys)
    assert (rc, err) == (0, "")
    assert out == "exists epic\ncreated bug\n"
    assert fake.calls("POST")[0][3] == {"name": "bug", "color": "#ededed", "description": ""}


def test_ensure_label_takes_a_colour_and_description(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["ensure-label", "--repo", _SLUG, "--color", "#00ff00", "--description", "d", "new"]
    assert _run(argv, capsys)[0] == 0
    assert fake.calls("POST")[0][3] == {"name": "new", "color": "#00ff00", "description": "d"}


def test_ensure_label_of_a_refused_create_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/labels", 422, {"message": "bad colour"})
    rc, out, err = _run(["ensure-label", "--repo", _SLUG, "bug"], capsys)
    assert (rc, out) == (1, "")
    assert "vrg-forge-issue:" in err
    assert "bad colour" in err


def test_ensure_label_with_a_bad_repo_exits_1(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    rc, _, err = _run(["ensure-label", "--repo", "org", "bug"], capsys)
    assert rc == 1
    assert "must be <owner>/<repo>" in err
