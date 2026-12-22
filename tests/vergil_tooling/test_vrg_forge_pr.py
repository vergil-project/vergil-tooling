from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING, cast

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_forge_pr
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_SLUG = f"{OWNER}/{REPO}"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        monkeypatch.setattr(vrg_forge_pr, "forge_client", lambda: ForgejoClient(f.origin, "t"))
        yield f


def _body(tmp_path: Path, text: str = "the body") -> str:
    path = tmp_path / "body.md"
    path.write_text(text)
    return str(path)


def _create(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "create",
        "--repo",
        _SLUG,
        "--head",
        "feature/1-a",
        "--title",
        "feat: a",
        "--body-file",
        _body(tmp_path),
        *extra,
    ]


def test_create_prints_the_pr_url_and_defaults_the_base_to_develop(
    fake: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_forge_pr.main(_create(tmp_path)) == 0
    assert capsys.readouterr().out == f"{fake.origin}{_SLUG}/pulls/100\n"
    (call,) = fake.calls("POST")
    assert call[3] == {
        "head": "feature/1-a",
        "base": "develop",
        "title": "feat: a",
        "body": "the body",
    }


def test_create_takes_an_explicit_base(fake: ForgeFake, tmp_path: Path) -> None:
    assert vrg_forge_pr.main(_create(tmp_path, "--base", "main")) == 0
    assert fake.calls("POST")[0][3]["base"] == "main"


def test_create_reads_the_body_from_stdin(
    fake: ForgeFake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    argv = _create(tmp_path)
    argv[argv.index("--body-file") + 1] = "-"
    assert vrg_forge_pr.main(argv) == 0
    assert fake.calls("POST")[0][3]["body"] == "from stdin"


def test_pr_create_never_sets_automerge(fake: ForgeFake, tmp_path: Path) -> None:
    assert vrg_forge_pr.main(_create(tmp_path)) == 0
    assert [(m, p) for m, p, _a, _b in fake.requests] == [("POST", f"/api/v1/repos/{_SLUG}/pulls")]
    body = fake.calls("POST")[0][3]
    assert set(body) == {"head", "base", "title", "body"}


@pytest.mark.parametrize("flag", ["--auto-merge", "--automerge", "--merge"])
def test_create_has_no_auto_merge_flag(
    fake: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(_create(tmp_path, flag))
    assert exc.value.code == 2  # noqa: PLR2004
    assert fake.requests == []
    assert "unrecognized arguments" in capsys.readouterr().err


def test_forge_error_exits_one_naming_it(
    fake: ForgeFake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.force("POST", f"/api/v1/repos/{_SLUG}/pulls", 409, {"message": "pull request exists"})
    assert vrg_forge_pr.main(_create(tmp_path)) == 1
    assert "pull request exists" in capsys.readouterr().err


def test_missing_credential_exits_one_naming_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def _no_token() -> ForgejoClient:
        raise ForgeCredentialError("the human forge token /h/forge-human-token is unreadable")

    monkeypatch.setattr(vrg_forge_pr, "forge_client", _no_token)
    assert vrg_forge_pr.main(_create(tmp_path)) == 1
    assert "/h/forge-human-token" in capsys.readouterr().err


# -- status -------------------------------------------------------------------


def _status(*extra: str) -> list[str]:
    return ["status", "--repo", _SLUG, "--number", "7", *extra]


def _await_argv(*extra: str) -> list[str]:
    return ["await", "--repo", _SLUG, "--number", "7", *extra]


def _json_out(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    out: object = json.loads(capsys.readouterr().out)
    assert isinstance(out, dict)
    return cast("dict[str, object]", out)


def test_status_prints_the_pr_as_one_json_object(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a", head_sha="c" * 40, author="human")
    assert vrg_forge_pr.main(_status()) == 0
    out = _json_out(capsys)
    assert out == {
        "number": 7,
        "url": f"{fake.origin}{OWNER}/{REPO}/pulls/7",
        "title": "t",
        "head": "feature/7-a",
        "head_sha": "c" * 40,
        "base": "develop",
        "state": "open",
        "merged": False,
        "merge_sha": None,
        "author": "human",
        "created_at": "2026-01-01T00:00:00Z",
        "same_repo": True,
        "body": "",
        "status": "open",
    }


@pytest.mark.parametrize(
    ("change", "status"),
    [
        (lambda f: f.merge_pull(7), "merged"),
        (lambda f: f.close_pull(7), "closed"),
    ],
)
def test_status_exits_zero_whatever_the_state(
    fake: ForgeFake,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[ForgeFake], None],
    status: str,
) -> None:
    fake.add_pull(7, head="feature/7-a")
    change(fake)
    assert vrg_forge_pr.main(_status()) == 0
    assert _json_out(capsys)["status"] == status


def test_status_of_an_unknown_pr_exits_one_naming_the_404(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    assert vrg_forge_pr.main(_status()) == 1
    assert "404" in capsys.readouterr().err


def test_status_is_a_read_only_get(fake: ForgeFake) -> None:
    fake.add_pull(7, head="feature/7-a")
    vrg_forge_pr.main(_status())
    assert [(m, p) for m, p, _a, _b in fake.requests] == [("GET", f"/api/v1/repos/{_SLUG}/pulls/7")]


def test_status_rejects_a_number_that_is_not_positive(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(["status", "--repo", _SLUG, "--number", "0"])
    assert exc.value.code == 2  # noqa: PLR2004
    assert "must be above zero" in capsys.readouterr().err
    assert fake.requests == []


@pytest.mark.parametrize("text", ["x", "1.5"])
def test_status_rejects_a_number_that_is_not_a_whole_number(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(["status", "--repo", _SLUG, "--number", text])
    assert exc.value.code == 2  # noqa: PLR2004
    assert "not a whole number" in capsys.readouterr().err


# -- await --------------------------------------------------------------------


def test_await_exits_zero_and_prints_the_json_once_merged(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a")
    fake.merge_pull(7, merge_sha="d" * 40)
    assert vrg_forge_pr.main(_await_argv()) == 0
    out = _json_out(capsys)
    assert (out["status"], out["merge_sha"]) == ("merged", "d" * 40)


def test_await_exits_three_when_closed_without_a_merge(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a")
    fake.close_pull(7)
    assert vrg_forge_pr.main(_await_argv()) == 3  # noqa: PLR2004
    assert _json_out(capsys)["status"] == "closed"


def test_await_waits_for_the_human_then_exits_zero(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a")
    # The human merges a little after the first read; the waits are real but short.
    merge = threading.Timer(0.05, fake.merge_pull, args=(7,))
    merge.start()
    try:
        code = vrg_forge_pr.main(_await_argv("--interval", "0.01", "--timeout", "30"))
    finally:
        merge.cancel()
    assert code == 0
    assert _json_out(capsys)["status"] == "merged"


def test_await_exits_six_at_the_deadline_with_the_pr_still_open(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.add_pull(7, head="feature/7-a")
    code = vrg_forge_pr.main(_await_argv("--timeout", "0.05", "--interval", "0.01"))
    assert code == 6  # noqa: PLR2004
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "pull request 7 is still open after 0.05s" in captured.err


def test_await_forge_error_exits_one(fake: ForgeFake, capsys: pytest.CaptureFixture[str]) -> None:
    fake.force("GET", f"/api/v1/repos/{_SLUG}/pulls/7", 500, {"message": "forge down"})
    assert vrg_forge_pr.main(_await_argv()) == 1
    assert "forge down" in capsys.readouterr().err


def test_await_missing_credential_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _no_token() -> ForgejoClient:
        raise ForgeCredentialError("the guest forge token /g/forge-token is mode 0644")

    monkeypatch.setattr(vrg_forge_pr, "forge_client", _no_token)
    assert vrg_forge_pr.main(_await_argv()) == 1
    assert "/g/forge-token" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--timeout", "--interval"])
@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("0", "must be a positive number"),
        ("-3", "must be a positive number"),
        ("nan", "must be a positive number"),
        ("inf", "must be a positive number"),
        ("soon", "not a number"),
    ],
)
def test_await_refuses_a_non_positive_or_non_numeric_wait(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str], flag: str, text: str, needle: str
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(_await_argv(flag, text))
    assert exc.value.code == 2  # noqa: PLR2004
    assert fake.requests == []
    assert needle in capsys.readouterr().err


def test_await_defaults_to_two_hours_and_thirty_seconds() -> None:
    args = vrg_forge_pr.parse_args(_await_argv())
    assert (args.timeout, args.interval) == (7200.0, 30.0)


def test_await_never_takes_an_auto_merge_flag(
    fake: ForgeFake, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(_await_argv("--auto-merge"))
    assert exc.value.code == 2  # noqa: PLR2004
    assert fake.requests == []


def test_create_still_takes_no_wait_options(fake: ForgeFake, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        vrg_forge_pr.main(_create(tmp_path, "--timeout", "5"))
    assert exc.value.code == 2  # noqa: PLR2004
