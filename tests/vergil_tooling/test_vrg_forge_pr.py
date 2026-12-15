from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.vergil_tooling.forgejo_fake import OWNER, REPO, ForgeFake
from vergil_tooling.bin import vrg_forge_pr
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient

if TYPE_CHECKING:
    from collections.abc import Iterator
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
