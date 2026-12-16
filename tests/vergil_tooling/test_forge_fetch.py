"""Reading vergil-vm's template and module archive from the forge (epic #2172, task 7)."""

from __future__ import annotations

import io
import tarfile
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from tests.vergil_tooling.forge_machine import HUMAN_TOKEN, Machine
from tests.vergil_tooling.forgejo_fake import ForgeFake
from vergil_tooling.lib import forge_access, forge_fetch, lima, vm_cloud
from vergil_tooling.lib.forge_fetch import ForgeFetchError
from vergil_tooling.lib.forgejo.client import ForgeCredentialError, ForgejoClient, ForgejoError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_RAW = "/api/v1/repos/vergil-project/vergil-vm/raw/templates/agent.yaml"
_TEMPLATE = b"cpus: 4\nmemory: 2GiB\n"


@pytest.fixture
def fake() -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        yield f


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake) -> Machine:
    machine = Machine(tmp_path, monkeypatch, guest=False)
    monkeypatch.setattr(forge_access, "read_forge_origin", lambda _path: fake.origin)
    return machine


def _archive(root: str = "vergil-vm") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b'variable "x" {}\n'
        info = tarfile.TarInfo(f"{root}/opentofu/modules/gcp/vm/main.tf")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# -- the client's raw read ---------------------------------------------------------------------


def test_request_bytes_returns_the_body_undecoded(fake: ForgeFake) -> None:
    fake.force("GET", "/api/v1/x", 200, b"\x00not json\xff")

    got = ForgejoClient(fake.origin, "tok").request_bytes("/x")  # noqa: S106

    assert got == b"\x00not json\xff"
    assert fake.requests[0][2] == "token tok"


def test_request_bytes_path_must_start_with_a_slash() -> None:
    with pytest.raises(ValueError, match="must start with"):
        ForgejoClient("http://h/", "t").request_bytes("x")  # noqa: S106


def test_request_bytes_raises_on_a_status_the_caller_did_not_accept(fake: ForgeFake) -> None:
    with pytest.raises(ForgejoError) as exc:
        ForgejoClient(fake.origin, "tok").request_bytes("/missing")  # noqa: S106

    assert exc.value.status == 404


# -- a file and an archive at a ref -------------------------------------------------------------


def test_fetch_file_reads_the_raw_file_at_the_ref_with_the_humans_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _host(tmp_path, monkeypatch, fake)
    fake.force("GET", _RAW, 200, _TEMPLATE)

    got = forge_fetch.fetch_file("vergil-project/vergil-vm", "templates/agent.yaml", "develop")

    assert got == _TEMPLATE
    ((method, path, auth, _),) = fake.requests
    assert (method, path) == ("GET", f"{_RAW}?ref=develop")
    assert auth == f"token {HUMAN_TOKEN}"
    assert not machine.read_agent_token()
    assert machine.guest_token_path not in machine.read


def test_a_ref_is_quoted_in_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)
    fake.force("GET", _RAW, 200, _TEMPLATE)

    forge_fetch.fetch_file("vergil-project/vergil-vm", "templates/agent.yaml", "feature/1-x")

    assert fake.requests[0][1] == f"{_RAW}?ref=feature%2F1-x"


def test_fetch_archive_reads_the_tarball_of_the_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)
    fake.force("GET", "/api/v1/repos/vergil-project/vergil-vm/archive/develop.tar.gz", 200, b"tgz")

    assert forge_fetch.fetch_archive("vergil-project/vergil-vm", "develop") == b"tgz"


@pytest.mark.parametrize("ref", ["-x", "--output=x", "a b", "x:y", "a..b", ""])
def test_a_ref_that_is_not_a_ref_name_is_refused_before_any_request(
    ref: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)

    with pytest.raises(ForgeFetchError, match="ref"):
        forge_fetch.fetch_file("vergil-project/vergil-vm", "templates/agent.yaml", ref)

    assert fake.requests == []


def test_a_forge_error_names_the_path_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)

    with pytest.raises(ForgeFetchError, match="404"):
        forge_fetch.fetch_file("vergil-project/vergil-vm", "templates/agent.yaml", "nope")


def test_a_missing_human_token_fails_naming_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = Machine(tmp_path, monkeypatch, guest=False, token=False)
    monkeypatch.setattr(forge_access, "read_forge_origin", lambda _path: fake.origin)

    with pytest.raises(ForgeCredentialError) as exc:
        forge_fetch.fetch_file("vergil-project/vergil-vm", "templates/agent.yaml", "develop")

    assert str(machine.human_token_path) in str(exc.value)
    assert not machine.read_agent_token()
    assert fake.requests == []


# -- the Lima template ---------------------------------------------------------------------------


def test_lima_template_from_the_forge_is_the_forge_file_at_the_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _host(tmp_path, monkeypatch, fake)
    fake.force("GET", _RAW, 200, _TEMPLATE)

    with patch("vergil_tooling.lib.lima.urllib.request.urlopen") as github:
        result = lima.fetch_template("v2.1", from_forge="develop")

    github.assert_not_called()
    assert result.read_text() == "cpus: 4\nmemory: 2GiB\n"
    assert result.suffix == ".yaml"
    result.unlink()
    assert fake.requests[0][1] == f"{_RAW}?ref=develop"
    assert not machine.read_agent_token()


def test_lima_template_from_the_forge_failure_exits_naming_the_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake: ForgeFake,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _host(tmp_path, monkeypatch, fake)

    with pytest.raises(SystemExit) as exc:
        lima.fetch_template("v2.1", from_forge="nope")

    assert exc.value.code == 1
    assert "templates/agent.yaml" in capsys.readouterr().err


def test_lima_template_from_the_forge_refuses_a_dash_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)

    with pytest.raises(SystemExit):
        lima.fetch_template("v2.1", from_forge="-x")

    assert fake.requests == []


def test_lima_template_without_from_forge_is_github_at_the_release_tag() -> None:
    with patch("vergil_tooling.lib.lima.urllib.request.urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value.read.return_value = b"x"
        lima.fetch_template("v2.0").unlink()

    assert urlopen.call_args[0][0] == (
        "https://raw.githubusercontent.com/vergil-project/vergil-vm/v2.0/templates/agent.yaml"
    )


# -- the cloud module archive -----------------------------------------------------------------


def test_modules_from_the_forge_come_from_the_forge_archive_at_the_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _host(tmp_path, monkeypatch, fake)
    fake.force(
        "GET", "/api/v1/repos/vergil-project/vergil-vm/archive/develop.tar.gz", 200, _archive()
    )

    with patch("vergil_tooling.lib.vm_cloud.urllib.request.urlopen") as github:
        root = vm_cloud.fetch_modules("v2.1", from_forge="develop")

    github.assert_not_called()
    assert (root / "gcp" / "vm" / "main.tf").is_file()
    assert root.parent.name == "opentofu"
    assert fake.requests[0][2] == f"token {HUMAN_TOKEN}"
    assert not machine.read_agent_token()


def test_modules_from_the_forge_without_the_modules_directory_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake: ForgeFake,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _host(tmp_path, monkeypatch, fake)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("vergil-vm/README.md")
        info.size = 0
        tar.addfile(info, io.BytesIO(b""))
    fake.force(
        "GET", "/api/v1/repos/vergil-project/vergil-vm/archive/develop.tar.gz", 200, buf.getvalue()
    )

    with pytest.raises(SystemExit) as exc:
        vm_cloud.fetch_modules("v2.1", from_forge="develop")

    assert exc.value.code == 1
    assert "opentofu/modules" in capsys.readouterr().err


def test_modules_from_the_forge_not_a_tarball_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    _host(tmp_path, monkeypatch, fake)
    fake.force("GET", "/api/v1/repos/vergil-project/vergil-vm/archive/develop.tar.gz", 200, b"no")

    with pytest.raises(SystemExit):
        vm_cloud.fetch_modules("v2.1", from_forge="develop")


def test_modules_without_from_forge_are_githubs_tag_archive() -> None:
    with patch("vergil_tooling.lib.vm_cloud.urllib.request.urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value.read.return_value = b"x"
        with pytest.raises(SystemExit):
            vm_cloud.fetch_modules("v2.1.50")

    assert urlopen.call_args[0][0] == (
        "https://github.com/vergil-project/vergil-vm/archive/refs/tags/v2.1.50.tar.gz"
    )
