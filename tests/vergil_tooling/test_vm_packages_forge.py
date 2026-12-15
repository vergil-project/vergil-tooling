"""The guest dev install from the forge: ``vm_packages.dev_install(..., from_forge=True)``."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from tests.vergil_tooling.forge_machine import GUEST_HEADER as _HEADER
from tests.vergil_tooling.forge_machine import GUEST_TOKEN, HUMAN_TOKEN, ORIGIN
from tests.vergil_tooling.tooling_install_stubs import run_lines, stub_bin, write_stub
from vergil_tooling.lib import vm_packages
from vergil_tooling.lib.atomic_write import atomic_write_cmd

if TYPE_CHECKING:
    from pathlib import Path

    from tests.vergil_tooling.tooling_install_stubs import Run

FORGE_URL = f"{ORIGIN}vergil-project/vergil-tooling.git"

# A uv stub that logs what git would be given: the forge header variables.
_UV_ENV = """#!/bin/bash
log() { (IFS=$'\\t'; printf '%s\\n' "$*") >> "$STUB_LOG"; }
log uv "$@"
log uv-git-env "COUNT=${GIT_CONFIG_COUNT-<unset>}" "KEY=${GIT_CONFIG_KEY_0-<unset>}" \
  "VALUE=${GIT_CONFIG_VALUE_0-<unset>}" "PROMPT=${GIT_TERMINAL_PROMPT-<unset>}"
exit 0
"""


def _guest_home(
    tmp_path: Path, *, token: str | None = GUEST_TOKEN, origin: str | None = ORIGIN
) -> None:
    config = tmp_path / "home" / ".config" / "vergil"
    config.mkdir(parents=True)
    if origin is not None:
        (config / "services-forge-origin").write_text(origin + "\n")
    if token is not None:
        (config / "forge-token").write_text(token + "\n")
    # The host's tokens must never be what the script reads.
    (config / "forge-human-token").write_text(HUMAN_TOKEN + "\n")


def _vm() -> MagicMock:
    t = MagicMock()
    t.run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
    return t


def _script(t: MagicMock) -> str:
    return str(t.run.call_args_list[0][0][2])


def test_forge_dev_install_installs_the_ref_from_the_forge_and_records_it() -> None:
    t = _vm()

    vm_packages.dev_install(t, "develop", from_forge=True)

    script = _script(t)
    assert "git+${vt_origin}vergil-project/vergil-tooling.git@develop" in script
    assert "github.com" not in script
    assert "--reinstall" in script
    assert "--no-config --python 3.15 --managed-python" in script
    assert t.pipe.call_args[0] == (
        atomic_write_cmd("~/.config/vergil/tooling-dev-ref", 0o644),
        "forge:develop\n",
    )


def test_the_script_holds_no_token_and_reads_the_guest_files_at_run_time() -> None:
    t = _vm()

    vm_packages.dev_install(t, "develop", from_forge=True)

    script = _script(t)
    assert GUEST_TOKEN not in script
    assert ".config/vergil/forge-token" in script
    assert ".config/vergil/services-forge-origin" in script
    assert "forge-human-token" not in script
    assert "forge_token_path" not in script


def test_a_forge_ref_may_be_a_release_tag_and_still_installs_from_the_forge() -> None:
    t = _vm()

    vm_packages.dev_install(t, "v2.1.9", from_forge=True)

    assert "git+${vt_origin}vergil-project/vergil-tooling.git@v2.1.9" in _script(t)


@pytest.mark.parametrize("ref", ["-x", "--upload-pack=x", "a b", "x:y", "", "a$b", "a;b", "a`b`"])
def test_a_forge_ref_that_is_not_a_ref_name_is_refused_before_anything_runs(ref: str) -> None:
    t = _vm()

    with pytest.raises(ValueError, match="ref"):
        vm_packages.dev_install(t, ref, from_forge=True)

    t.run.assert_not_called()
    t.pipe.assert_not_called()


def test_without_from_forge_the_source_is_github_and_a_release_ref_is_refused() -> None:
    t = _vm()

    vm_packages.dev_install(t, "develop")

    assert "github.com/vergil-project/vergil-tooling" in _script(t)
    with pytest.raises(ValueError, match="release"):
        vm_packages.dev_install(_vm(), "v2.1")


def _run(tmp_path: Path, script: str) -> Run:
    bin_dir = stub_bin(tmp_path)
    write_stub(bin_dir, "uv", _UV_ENV)
    return run_lines(script, tmp_path, path=[bin_dir])


def test_run_in_a_guest_the_install_sends_the_guest_token_to_git_and_the_forge_url_to_uv(
    tmp_path: Path,
) -> None:
    _guest_home(tmp_path)
    t = _vm()
    vm_packages.dev_install(t, "develop", from_forge=True)

    run = _run(tmp_path, _script(t))

    assert run.returncode == 0, run.stderr
    (install,) = [c for c in run.of("uv") if c[:2] == ["tool", "install"]]
    assert f"vergil-tooling @ git+{FORGE_URL}@develop" in install
    (env,) = run.of("uv-git-env")
    assert env == [
        "COUNT=1",
        f"KEY=http.{ORIGIN}.extraHeader",
        f"VALUE={_HEADER}",
        "PROMPT=0",
    ]


def test_run_in_a_guest_without_a_token_fails_naming_its_path_and_installs_nothing(
    tmp_path: Path,
) -> None:
    _guest_home(tmp_path, token=None)
    t = _vm()
    vm_packages.dev_install(t, "develop", from_forge=True)

    run = _run(tmp_path, _script(t))

    assert run.returncode == 1
    assert f"{tmp_path}/home/.config/vergil/forge-token" in run.stderr
    assert run.of("uv") == []
    assert HUMAN_TOKEN not in run.stderr


def test_run_in_a_guest_without_the_origin_file_fails_naming_its_path(tmp_path: Path) -> None:
    _guest_home(tmp_path, origin=None)
    t = _vm()
    vm_packages.dev_install(t, "develop", from_forge=True)

    run = _run(tmp_path, _script(t))

    assert run.returncode == 1
    assert f"{tmp_path}/home/.config/vergil/services-forge-origin" in run.stderr
    assert run.of("uv") == []


def test_run_in_a_guest_with_a_malformed_origin_file_fails(tmp_path: Path) -> None:
    _guest_home(tmp_path, origin="https://github.com/")
    t = _vm()
    vm_packages.dev_install(t, "develop", from_forge=True)

    run = _run(tmp_path, _script(t))

    assert run.returncode == 1
    assert "services-forge-origin" in run.stderr
    assert run.of("uv") == []
