from __future__ import annotations

from pathlib import Path

import pytest

from vergil_tooling.lib import forge_access


def test_paths_are_under_the_vergil_config_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert forge_access.services_hosts_path() == tmp_path / ".config/vergil/services-hosts"
    assert (
        forge_access.services_forge_origin_path()
        == tmp_path / ".config/vergil/services-forge-origin"
    )


def test_origin_read(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("http://forge.home.arpa:3300/\n")
    assert forge_access.read_forge_origin(origin) == "http://forge.home.arpa:3300/"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "http://forge.home.arpa/\n",
        "http://forge.home.arpa:3300\n",
        "https://forge.home.arpa:3300/\n",
        "http://forge.home.arpa:3300/\nhttp://forge.home.arpa:3300/\n",
    ],
)
def test_origin_refused_naming_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    origin = tmp_path / "origin"
    origin.write_text(text)
    with pytest.raises(SystemExit) as exc:
        forge_access.read_forge_origin(origin)
    assert exc.value.code == 1
    assert str(origin) in capsys.readouterr().err


def test_unreadable_origin_refused_naming_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(SystemExit) as exc:
        forge_access.read_forge_origin(missing)
    assert exc.value.code == 1
    assert str(missing) in capsys.readouterr().err


def test_port_defaults_when_no_origin_is_recorded(tmp_path: Path) -> None:
    assert forge_access.forge_port(tmp_path / "absent") == 3300


def test_port_read_from_the_origin(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("http://forge.home.arpa:3443/\n")
    assert forge_access.forge_port(origin) == 3443


def test_port_of_a_malformed_origin_is_refused(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.write_text("nonsense\n")
    with pytest.raises(SystemExit):
        forge_access.forge_port(origin)


def test_in_guest_true_only_with_fingerprint_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "vm-spec.fingerprint"
    monkeypatch.setattr(forge_access, "GUEST_MARKER", marker)
    assert forge_access.in_guest() is False
    marker.write_text("abc\n")
    assert forge_access.in_guest() is True


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("http://forge.home.arpa:3300/vergil-project/x.git", "http://forge.home.arpa:3300/"),
        ("http://forge.home.arpa:3443/", "http://forge.home.arpa:3443/"),
        ("https://forge.home.arpa:3300/x.git", None),
        ("http://forge.home.arpa/x.git", None),
        ("https://github.com/o/r.git", None),
        ("", None),
    ],
)
def test_origin_of_a_url_is_its_forge_origin_or_none(url: str, origin: str | None) -> None:
    assert forge_access.origin_of(url) == origin


def test_guest_marker_is_the_file_vrg_vm_stamps() -> None:
    assert Path("/etc/vergil/vm-spec.fingerprint") == forge_access.GUEST_MARKER


def test_token_paths_are_under_the_vergil_config_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert forge_access.guest_token_path() == tmp_path / ".config/vergil/forge-token"
    assert forge_access.human_token_path() == tmp_path / ".config/vergil/forge-human-token"
