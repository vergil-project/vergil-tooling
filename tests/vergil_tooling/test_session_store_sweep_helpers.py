from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import vergil_tooling.bin.vrg_vm_resolve_session as res
from vergil_tooling.lib import session_store as store

if TYPE_CHECKING:
    import pytest


def test_project_folder_name_encodes_the_workspace_path() -> None:
    assert (
        store.project_folder_name(Path("/Users/me/dev/org/.github")) == "-Users-me-dev-org--github"
    )


def test_open_session_ids_reads_this_boxs_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "100.json").write_text('{"pid":100,"sessionId":"open-one"}')
    (sessions / "200.json").write_text('{"pid":200,"sessionId":"dead-one"}')
    monkeypatch.setattr(res, "_is_live", lambda pid, _ps: pid == 100)
    assert store.open_session_ids(tmp_path) == {"open-one"}
    assert store.open_session_ids(tmp_path / "absent") == set()
