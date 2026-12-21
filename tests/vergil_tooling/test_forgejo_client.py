from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.vergil_tooling.forgejo_fake import REPO, ForgeFake
from vergil_tooling.lib import forge_access
from vergil_tooling.lib.forgejo import client as client_mod
from vergil_tooling.lib.forgejo.client import (
    PAGE_LIMIT,
    ForgeCredentialError,
    ForgejoClient,
    ForgejoError,
    forge_client,
)

if TYPE_CHECKING:
    import os
    from collections.abc import Iterator

_BASE = f"/repos/org/{REPO}"
_HUMAN = "human-token-value"
_GUEST = "guest-token-value"
_AGENT = "agent-token-value"


def _client(fake: ForgeFake, token: str = "tok") -> ForgejoClient:  # noqa: S107
    return ForgejoClient(fake.origin, token)


def test_request_sends_the_token_and_decodes_json() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        got = _client(fake, "secret").request("GET", f"{_BASE}/issues/1")
    assert isinstance(got, dict)
    assert got["number"] == 1
    assert fake.requests[0][2] == "token secret"


def test_non_ok_status_raises_with_path() -> None:
    with ForgeFake() as fake:
        with pytest.raises(ForgejoError) as exc:
            _client(fake).request("GET", f"{_BASE}/issues/9")
        assert len(fake.requests) == 1  # no retry
    assert exc.value.status == 404
    assert exc.value.method == "GET"
    assert exc.value.path == f"{_BASE}/issues/9"
    assert exc.value.message == "issue does not exist"
    assert f"{_BASE}/issues/9" in str(exc.value)


def test_a_status_the_caller_accepts_is_not_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        got = _client(fake).request(
            "PATCH", f"{_BASE}/issues/1", json={"state": "closed"}, ok=(201,)
        )
    assert isinstance(got, dict)
    assert got["state"] == "closed"


def test_an_empty_body_is_none() -> None:
    with ForgeFake() as fake:
        fake.force("DELETE", "/api/v1/x", 204)
        assert _client(fake).request("DELETE", "/x", ok=(204,)) is None


def test_paged_get_reads_every_page_and_stops_on_the_total_count() -> None:
    with ForgeFake() as fake:
        for n in range(1, 121):
            fake.add_issue(n)
        rows = _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert isinstance(rows, list)
    assert [r["number"] for r in rows] == list(range(1, 121))
    assert [r[1].split("?")[1] for r in fake.requests] == [
        "state=all&page=1&limit=50",
        "state=all&page=2&limit=50",
        "state=all&page=3&limit=50",
    ]


def test_paged_get_of_a_server_capped_below_the_page_limit_is_read_in_full() -> None:
    with ForgeFake() as fake:
        fake.max_limit = 20
        for n in range(1, 76):
            fake.add_issue(n)
        rows = _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert isinstance(rows, list)
    assert [r["number"] for r in rows] == list(range(1, 76))
    assert len(fake.requests) == 4  # 20, 20, 20, 15: the count ends it, not a short page


def test_paged_get_without_a_total_header_stops_on_the_empty_page_not_a_short_one() -> None:
    with ForgeFake() as fake:
        fake.send_total = False
        for n in range(1, 121):
            fake.add_issue(n)
        rows = _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert isinstance(rows, list)
    assert len(rows) == 120  # noqa: PLR2004
    assert len(fake.requests) == 4  # 50, 50, 20, then the empty page ends it


def test_paged_get_whose_rows_fall_short_of_the_total_count_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.total_override = "130"
        for n in range(1, 121):
            fake.add_issue(n)
        message = "returned 120 rows but X-Total-Count says 130"
        with pytest.raises(ForgejoError, match=message) as exc:
            _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert exc.value.path == f"{_BASE}/issues?state=all"
    assert len(fake.requests) == 4


def test_paged_get_with_more_rows_than_the_total_count_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.total_override = "60"
        for n in range(1, 121):
            fake.add_issue(n)
        with pytest.raises(ForgejoError, match=r"returned 100 rows, more than .* says \(60\)"):
            _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert len(fake.requests) == 2


@pytest.mark.parametrize("value", ["many", "-1", "1.5", ""])
def test_paged_get_whose_total_count_is_not_a_count_is_an_error(value: str) -> None:
    with ForgeFake() as fake:
        fake.total_override = value
        fake.add_issue(1)
        with pytest.raises(ForgejoError, match="is not a count") as exc:
            _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert exc.value.path == f"{_BASE}/issues?state=all"


def test_paged_get_keeps_a_query_already_in_the_path() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert fake.requests[0][1].endswith("?state=all&page=1&limit=50")


def test_paged_get_of_an_empty_list_stops_on_the_empty_page() -> None:
    with ForgeFake() as fake:
        rows = _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert rows == []
    assert len(fake.requests) == 1


def test_paged_get_that_repeats_a_full_page_is_an_error_naming_the_path() -> None:
    with ForgeFake() as fake:
        fake.force("GET", f"/api/v1{_BASE}/issues", 200, [{"n": n} for n in range(PAGE_LIMIT)])
        with pytest.raises(ForgejoError, match="repeats page 1") as exc:
            _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert exc.value.path == f"{_BASE}/issues?state=all"
    assert len(fake.requests) == 2


def test_paged_get_past_the_page_cap_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod, "MAX_PAGES", 2)
    with ForgeFake() as fake:
        for n in range(1, 121):
            fake.add_issue(n)
        with pytest.raises(ForgejoError, match="ran past 2 pages") as exc:
            _client(fake).request("GET", f"{_BASE}/issues?state=all", paged=True)
    assert exc.value.path == f"{_BASE}/issues?state=all"
    assert len(fake.requests) == 2


def test_paged_read_that_is_not_a_list_is_an_error() -> None:
    with ForgeFake() as fake:
        fake.add_issue(1)
        with pytest.raises(ForgejoError, match="not return a list"):
            _client(fake).request("GET", f"{_BASE}/issues/1", paged=True)


def test_a_redirect_is_never_followed() -> None:
    with ForgeFake() as elsewhere, ForgeFake() as fake:
        fake.redirect_to = f"{elsewhere.origin}api/v1/x"
        fake.force("GET", "/api/v1/x", 302)
        with pytest.raises(ForgejoError) as exc:
            _client(fake).request("GET", "/x")
        assert len(fake.requests) == 1
        assert elsewhere.requests == []  # the token never went to the redirect's target
    assert exc.value.status == 302


def test_an_unreachable_forge_is_an_error_not_a_silent_failure() -> None:
    with ForgeFake() as fake:
        origin = fake.origin
    with pytest.raises(ForgejoError) as exc:
        ForgejoClient(origin, "tok").request("GET", "/x")
    assert exc.value.status == 0
    assert "request failed" in exc.value.message


def test_an_error_with_no_body_says_so() -> None:
    with ForgeFake() as fake:
        fake.force("GET", "/api/v1/y", 500, None)
        with pytest.raises(ForgejoError) as exc:
            _client(fake).request("GET", "/y")
    assert exc.value.message == "(no message)"


def test_an_error_body_that_is_not_json_is_shown_as_text() -> None:
    with ForgeFake() as fake:
        fake.force("GET", "/api/v1/y", 502, b"bad gateway")
        with pytest.raises(ForgejoError) as exc:
            _client(fake).request("GET", "/y")
    assert exc.value.message == "bad gateway"


def test_an_error_body_that_is_json_without_a_message_is_shown_whole() -> None:
    with ForgeFake() as fake:
        fake.force("GET", "/api/v1/x", 400, {"oops": 1})
        with pytest.raises(ForgejoError) as exc:
            _client(fake).request("GET", "/x")
    assert exc.value.message == '{"oops": 1}'


def test_an_ok_response_that_is_not_json_raises() -> None:
    with ForgeFake() as fake:
        fake.force("GET", "/api/v1/x", 200, b"not json{")
        with pytest.raises(ForgejoError, match="not JSON"):
            _client(fake).request("GET", "/x")


def test_path_must_start_with_a_slash() -> None:
    with pytest.raises(ValueError, match="must start with"):
        ForgejoClient("http://h/", "t").request("GET", "x")


def test_origin_must_be_http() -> None:
    with pytest.raises(ValueError, match="http"):
        ForgejoClient("ftp://h/", "t")


def test_repr_never_shows_the_token() -> None:
    assert "secret" not in repr(ForgejoClient("http://h/", "secret"))


# -- forge_client: the machine's one credential -----------------------------------------------


class _Machine:
    """A home with the files of a guest or a host, and a log of every file read."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake) -> None:
        self.home = tmp_path / "home"
        (self.home / ".config" / "vergil").mkdir(parents=True)
        self.marker = tmp_path / "vm-spec.fingerprint"
        self.read: list[Path] = []
        monkeypatch.setattr(Path, "home", lambda: self.home)
        monkeypatch.setattr(forge_access, "GUEST_MARKER", self.marker)
        monkeypatch.setattr(forge_access, "read_forge_origin", lambda _path: fake.origin)
        real_read, real_stat = Path.read_text, Path.stat

        def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
            self.read.append(path)
            return real_read(path, *args, **kwargs)

        def stat(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
            self.read.append(path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        monkeypatch.setattr(Path, "stat", stat)

    def config(self, name: str, text: str, mode: int = 0o600) -> Path:
        path = self.home / ".config" / "vergil" / name
        path.write_text(text)
        path.chmod(mode)
        return path

    def agent_identity_files(self) -> Path:
        """An agent identity's host token file, as ``identities.toml`` would point at."""
        path = self.home / "agent-user.token"
        path.write_text(_AGENT + "\n")
        path.chmod(0o600)
        return path


def _sent(fake: ForgeFake) -> str:
    return fake.requests[0][2]


@pytest.fixture()
def fake() -> Iterator[ForgeFake]:
    with ForgeFake() as f:
        f.add_issue(1)
        yield f


def test_client_in_guest_uses_guest_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    machine.marker.write_text("fp\n")
    machine.config("forge-token", _GUEST + "\n")
    machine.config("services-forge-origin", "http://forge.home.arpa:3300/\n")

    forge_client().request("GET", f"{_BASE}/issues/1")

    assert _sent(fake) == f"token {_GUEST}"


def test_client_on_host_uses_human_token_never_agent_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    machine.config("forge-human-token", _HUMAN + "\n")
    agent_file = machine.agent_identity_files()
    machine.config("identities.toml", f'[x]\nforge_token_path = "{agent_file}"\n')

    forge_client().request("GET", f"{_BASE}/issues/1")

    assert _sent(fake) == f"token {_HUMAN}"
    assert agent_file not in machine.read
    assert machine.home / ".config/vergil/identities.toml" not in machine.read
    assert machine.home / ".config/vergil/forge-token" not in machine.read


def test_client_in_guest_without_token_fails_never_uses_host_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    machine.marker.write_text("fp\n")
    human = machine.config("forge-human-token", _HUMAN + "\n")
    guest = machine.home / ".config/vergil/forge-token"

    with pytest.raises(ForgeCredentialError) as exc:
        forge_client()

    assert str(guest) in str(exc.value)
    assert human not in machine.read
    assert fake.requests == []


def test_client_on_host_without_token_fails_naming_the_human_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    machine.config("forge-token", _GUEST + "\n")  # a guest token on the host is never used

    with pytest.raises(ForgeCredentialError) as exc:
        forge_client()

    assert str(machine.home / ".config/vergil/forge-human-token") in str(exc.value)


def test_token_must_be_mode_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    path = machine.config("forge-human-token", _HUMAN + "\n", mode=0o644)

    with pytest.raises(ForgeCredentialError, match="0600") as exc:
        forge_client()

    assert str(path) in str(exc.value)


def test_empty_token_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ForgeFake
) -> None:
    machine = _Machine(tmp_path, monkeypatch, fake)
    path = machine.config("forge-human-token", "\n")

    with pytest.raises(ForgeCredentialError, match="holds no token") as exc:
        forge_client()

    assert str(path) in str(exc.value)
