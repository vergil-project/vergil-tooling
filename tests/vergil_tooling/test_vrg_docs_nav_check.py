"""The vrg-docs-nav-check command in gate mode (epic .github#1668, Task 4).

Findings print ``WARNING:`` lines and exit 0 in a report-only org, and
``ERROR:`` lines and exit 1 in an enforcing one. An internal error exits 2 in
either mode.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from vergil_tooling.bin.vrg_docs_nav_check import main
from vergil_tooling.bin.vrg_validate import ValidationError
from vergil_tooling.lib import doc_sites
from vergil_tooling.lib.docs_nav import FetchError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_FIXTURE = Path(__file__).resolve().parent / "data" / "docs_nav" / "member"
_START = "https://vergil-project.github.io/vergil-tooling/dev/"
_LMF_NOPE = "https://logical-minds-foundry.github.io/nope/"


def _site_with_orphan(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    shutil.copytree(_FIXTURE, site)
    shutil.copyfile(site / "logbook" / "day.html", site / "logbook" / "stray.html")
    return site


def _enforcing(org: str) -> Any:  # noqa: ANN401
    """Patch *org* in the lists to enforcing, whatever the inventory says."""
    return _with_mode(org, enforcing=True)


def _report_only(org: str) -> Any:  # noqa: ANN401
    """Patch *org* in the lists to report-only, whatever the inventory says."""
    return _with_mode(org, enforcing=False)


def _with_mode(org: str, *, enforcing: bool) -> Any:  # noqa: ANN401
    return patch.dict(
        doc_sites.ORGS,
        {org: dataclasses.replace(doc_sites.ORGS[org], enforcing=enforcing)},
    )


def test_gate_unknown_org_reports_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    rc = main(["--site-dir", str(site), "--org", "nope", "--repo", "vergil-tooling"])

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err
    assert "org nope is not in the lists" in captured.out


def test_gate_enforcing_org_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    site = _site_with_orphan(tmp_path)

    with _enforcing("vergil-project"):
        rc = main(["--site-dir", str(site), "--org", "vergil-project", "--repo", "vergil-tooling"])

    assert rc == 1
    captured = capsys.readouterr()
    assert "ERROR: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "WARNING:" not in captured.err


def test_report_only_flag_overrides_enforcing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with _enforcing("vergil-project"):
        rc = main(
            [
                "--site-dir",
                str(site),
                "--org",
                "vergil-project",
                "--repo",
                "vergil-tooling",
                "--report-only",
            ]
        )

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err


def test_internal_error_exits_2_in_report_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with patch("vergil_tooling.lib.docs_nav.check_site", side_effect=RuntimeError("boom")):
        rc = main(
            ["--site-dir", str(site), "--org", "nope", "--repo", "vergil-tooling", "--report-only"]
        )

    assert rc == 2
    err = capsys.readouterr().err
    assert "internal error" in err
    assert "boom" in err


def test_internal_error_exits_2_when_enforcing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        _enforcing("vergil-project"),
        patch("vergil_tooling.lib.docs_nav.check_site", side_effect=RuntimeError("boom")),
    ):
        rc = main(["--site-dir", str(site), "--org", "vergil-project", "--repo", "vergil-tooling"])

    assert rc == 2
    assert "internal error" in capsys.readouterr().err


def test_missing_site_dir_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--site-dir", str(tmp_path / "absent"), "--org", "nope", "--repo", "vergil-tooling"])

    assert rc == 2
    assert "absent" in capsys.readouterr().err


def test_org_and_repo_default_from_origin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        _report_only("vergil-project"),
        patch("vergil_tooling.lib.git.repo_root", return_value=tmp_path),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("vergil-project", "vergil-tooling"),
        ),
    ):
        rc = main(["--site-dir", str(site)])

    assert rc == 0
    captured = capsys.readouterr()
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "not in the lists" not in captured.out


def test_checkout_without_origin_is_report_only_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    site = _site_with_orphan(tmp_path)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=tmp_path),
        patch("vergil_tooling.lib.doc_sites.repo_origin", return_value=None),
    ):
        rc = main(["--site-dir", str(site)])

    assert rc == 0
    captured = capsys.readouterr()
    assert (
        "NOTICE: docs-nav: the checkout's org and repo could not be identified "
        "(no GitHub or forge origin); findings are report-only"
    ) in captured.out
    assert "WARNING: docs-nav: orphan: logbook/stray.html: " in captured.err
    assert "ERROR:" not in captured.err


# -- the audit, coverage and merge modes (epic .github#1668, Task 5) -----------


_CONFIG_TOML = """\
[project]
repository-type = "library"
versioning-scheme = "semver"
branching-model = "library-release"
release-model = "tagged-release"
primary-language = "python"

[dependencies]
vergil = "v2.0"

[ci]
versions = ["3.14"]
"""


def _new_checkout(root: Path) -> Path:
    """A git checkout at ``root/checkout`` with a minimal ``vergil.toml``, as the
    audit's checks need one."""
    repo = root / "checkout"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    (repo / "vergil.toml").write_text(_CONFIG_TOML, encoding="utf-8")
    return repo


def _checkout(root: Path) -> Path:
    """A checkout with a docs site, whose strict build the tests fake."""
    repo = _new_checkout(root)
    (repo / "docs" / "site").mkdir(parents=True)
    (repo / "docs" / "site" / "mkdocs.yml").write_text("site_name: x\n", encoding="utf-8")
    return repo


@pytest.fixture(autouse=True)
def _no_network() -> Iterator[None]:
    """Every published fetch fails unless a test serves its own pages."""
    with patch("vergil_tooling.lib.docs_nav.http_fetch", _fetcher({})):
        yield


def _fetcher(served: dict[str, str]) -> Callable[[str], tuple[str, str]]:
    def fetch(url: str) -> tuple[str, str]:
        if url not in served:
            raise FetchError("HTTP 404")
        return url, served[url]

    return fetch


def _published_member(start: str) -> dict[str, str]:
    """The member fixture served as a published site under *start*, with its sitemap."""
    pages = {
        page.relative_to(_FIXTURE).as_posix(): page.read_text(encoding="utf-8")
        for page in _FIXTURE.rglob("*.html")
    }
    served = {start + key: html for key, html in pages.items()}
    served[start] = pages["index.html"]
    locs = "".join(
        f"<url><loc>{start + key.removesuffix('index.html')}</loc></url>" for key in pages
    )
    served[start + "sitemap.xml"] = f"<urlset>{locs}</urlset>"
    return served


def _readme_with_unpublished_link(repo: Path) -> None:
    (repo / "README.md").write_text(f"# R\n\n<{_LMF_NOPE}>\n", encoding="utf-8")


def test_audit_without_vergil_toml_is_one_unjudged_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A checkout with no vergil.toml is not judged: its config cannot be read, so
    the audit builds nothing, fetches nothing and runs no links pass."""
    repo = _new_checkout(tmp_path)
    (repo / "vergil.toml").unlink()
    (repo / "docs" / "site").mkdir(parents=True)
    (repo / "docs" / "site" / "mkdocs.yml").write_text("site_name: x\n", encoding="utf-8")
    _readme_with_unpublished_link(repo)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("logical-minds-foundry", "mq-x"),
        ),
        patch("vergil_tooling.bin.vrg_docs_nav_check.build_site") as build,
        patch("vergil_tooling.lib.docs_nav.audit_published_site") as published,
    ):
        rc = main(["--audit", "--json"])

    assert rc == 1
    build.assert_not_called()
    published.assert_not_called()
    report = json.loads(capsys.readouterr().out)
    [finding] = report["findings"]
    assert (finding["source"], finding["rule"], finding["path"]) == (
        "build",
        "unjudged",
        "vergil.toml",
    )
    assert "vergil.toml is missing" in finding["message"]


def test_audit_reports_docs_link_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A logical-minds-foundry checkout with no docs site: its unpublished link is a
    links finding and the audit exits 1, the audit judging every org as enforcing."""
    repo = _new_checkout(tmp_path)
    _readme_with_unpublished_link(repo)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("logical-minds-foundry", "mq-x"),
        ),
    ):
        rc = main(["--audit"])

    assert rc == 1
    out = capsys.readouterr().out
    assert f"docs-nav: links: docs-link: README.md:3: {_LMF_NOPE} links to nope" in out


def test_audit_json_labels_each_finding_by_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _new_checkout(tmp_path)
    _readme_with_unpublished_link(repo)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("logical-minds-foundry", "mq-x"),
        ),
    ):
        rc = main(["--audit", "--json"])

    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "audit"
    assert report["org"] == "logical-minds-foundry"
    assert report["repo"] == "mq-x"
    [finding] = report["findings"]
    assert (finding["source"], finding["rule"], finding["path"]) == (
        "links",
        "docs-link",
        "README.md:3",
    )


def test_audit_build_failure_is_finding_and_links_still_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _checkout(tmp_path)
    _readme_with_unpublished_link(repo)
    failed = ValidationError("strict mkdocs build of docs/site/mkdocs.yml exited 1")

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("logical-minds-foundry", "mq-x"),
        ),
        patch("vergil_tooling.bin.vrg_docs_nav_check.build_site", side_effect=failed),
        patch("vergil_tooling.lib.docs_nav.http_fetch", _fetcher({})),
    ):
        rc = main(["--audit"])

    assert rc == 1
    out = capsys.readouterr().out
    assert "docs-nav: build: unjudged: docs/site/mkdocs.yml: the strict build failed" in out
    assert "docs-nav: links: docs-link: README.md:3:" in out


def test_audit_judges_build_and_published_sites(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _checkout(tmp_path / "root")
    built = tmp_path / "built" / "site"
    shutil.copytree(_FIXTURE, built)
    shutil.copyfile(built / "logbook" / "day.html", built / "logbook" / "stray.html")

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("vergil-project", "vergil-tooling"),
        ),
        patch("vergil_tooling.bin.vrg_docs_nav_check.build_site", return_value=built),
        patch("vergil_tooling.lib.docs_nav.http_fetch", _fetcher(_published_member(_START))),
    ):
        rc = main(["--audit"])

    assert rc == 1
    out = capsys.readouterr().out
    assert "docs-nav: build: orphan: logbook/stray.html:" in out
    assert "docs-nav: published:" not in out


def test_audit_clean_checkout_exits_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _checkout(tmp_path / "root")
    built = tmp_path / "built" / "site"
    shutil.copytree(_FIXTURE, built)

    with (
        patch("vergil_tooling.lib.git.repo_root", return_value=repo),
        patch(
            "vergil_tooling.lib.doc_sites.repo_origin",
            return_value=("vergil-project", "vergil-tooling"),
        ),
        patch("vergil_tooling.bin.vrg_docs_nav_check.build_site", return_value=built),
        patch("vergil_tooling.lib.docs_nav.http_fetch", _fetcher(_published_member(_START))),
    ):
        rc = main(["--audit"])

    assert rc == 0
    assert "docs-nav: no findings" in capsys.readouterr().out


def test_coverage_reports_unlisted_repo_and_site(
    capsys: pytest.CaptureFixture[str],
) -> None:
    inventory = (["docs", "new-repo"], ["new-repo"])

    with patch("vergil_tooling.lib.docs_nav.org_inventory", return_value=inventory):
        rc = main(["--coverage", "logical-minds-foundry"])

    assert rc == 1
    out = capsys.readouterr().out
    assert "docs-nav: coverage: coverage: new-repo: repository new-repo" in out
    assert "docs-nav: coverage: coverage: new-repo: new-repo has docs/site/mkdocs.yml" in out


def test_coverage_of_listed_org_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    listed = doc_sites.ORGS["logical-minds-foundry"].repos
    inventory = ([r.name for r in listed], [r.name for r in listed if r.docs_site])

    with patch("vergil_tooling.lib.docs_nav.org_inventory", return_value=inventory):
        rc = main(["--coverage", "logical-minds-foundry"])

    assert rc == 0
    assert "docs-nav: no findings" in capsys.readouterr().out


def test_coverage_json_labels_the_source(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("vergil_tooling.lib.docs_nav.org_inventory", return_value=(["new"], [])):
        rc = main(["--coverage", "logical-minds-foundry", "--json"])

    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "coverage"
    assert report["org"] == "logical-minds-foundry"
    assert report["findings"][0]["source"] == "coverage"


def _report(path: Path, findings: list[dict[str, str]], **identity: str | None) -> Path:
    """Write a report; *identity* sets its ``org`` and ``repo`` keys when given."""
    document = {"mode": "audit", **identity, "findings": findings}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_merge_keeps_every_site_and_coverage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build = _report(
        tmp_path / "one.json",
        [{"source": "build", "rule": "orphan", "path": "a.html", "message": "m1"}],
        org="vergil-project",
        repo="vergil-tooling",
    )
    links = _report(
        tmp_path / "two.json",
        [
            {"source": "links", "rule": "docs-link", "path": "README.md:3", "message": "m2"},
            {"source": "published", "rule": "tab-cap", "path": "index.html", "message": "m3"},
        ],
        org="vergil-project",
        repo="vergil-tooling",
    )
    coverage = _report(
        tmp_path / "three.json",
        [{"source": "coverage", "rule": "coverage", "path": "new", "message": "m4"}],
        org="logical-minds-foundry",
        repo=None,
    )

    rc = main(["--merge", str(build), str(links), str(coverage)])

    assert rc == 1
    out = capsys.readouterr().out
    assert "docs-nav: vergil-project/vergil-tooling: build: orphan: a.html: m1" in out
    assert "docs-nav: vergil-project/vergil-tooling: links: docs-link: README.md:3: m2" in out
    assert "docs-nav: vergil-project/vergil-tooling: published: tab-cap: index.html: m3" in out
    assert "docs-nav: logical-minds-foundry: coverage: coverage: new: m4" in out


@pytest.mark.parametrize(
    ("identity", "label"),
    [
        ({"org": "vergil-project", "repo": "vergil-tooling"}, "vergil-project/vergil-tooling"),
        ({"org": "logical-minds-foundry", "repo": None}, "logical-minds-foundry"),
        ({"org": None, "repo": "vergil-tooling"}, "PATH"),
        ({"org": None, "repo": None}, "PATH"),
        ({}, "PATH"),
    ],
)
def test_merge_label_forms(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    identity: dict[str, str | None],
    label: str,
) -> None:
    report = _report(
        tmp_path / "one.json",
        [{"source": "build", "rule": "orphan", "path": "a.html", "message": "m"}],
        **identity,
    )
    expected = str(report) if label == "PATH" else label

    assert main(["--merge", str(report)]) == 1
    assert f"docs-nav: {expected}: build: orphan: a.html: m" in capsys.readouterr().out


def test_merge_json_names_the_repo_of_each_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build = _report(
        tmp_path / "one.json",
        [{"source": "build", "rule": "orphan", "path": "a.html", "message": "m1"}],
        org="vergil-project",
        repo="vergil-tooling",
    )
    coverage = _report(
        tmp_path / "two.json",
        [{"source": "coverage", "rule": "coverage", "path": "new", "message": "m2"}],
        org="logical-minds-foundry",
        repo=None,
    )

    rc = main(["--merge", str(build), str(coverage), "--json"])

    assert rc == 1
    document = json.loads(capsys.readouterr().out)
    assert document == {
        "mode": "merge",
        "findings": [
            {
                "repo": "vergil-project/vergil-tooling",
                "source": "build",
                "rule": "orphan",
                "path": "a.html",
                "message": "m1",
            },
            {
                "repo": "logical-minds-foundry",
                "source": "coverage",
                "rule": "coverage",
                "path": "new",
                "message": "m2",
            },
        ],
    }


def test_merge_json_of_clean_reports_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = _report(tmp_path / "clean.json", [])

    assert main(["--merge", str(clean), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "merge", "findings": []}


def test_merge_of_clean_reports_exits_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = _report(tmp_path / "clean.json", [])

    assert main(["--merge", str(clean)]) == 0
    assert "docs-nav: no findings" in capsys.readouterr().out


def test_merge_missing_input_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--merge", str(tmp_path / "absent.json")])

    assert rc == 2
    assert "internal error" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[1]",
        '{"findings": [1]}',
        '{"findings": [{"source": "nope", "rule": "orphan", "path": "a", "message": "m"}]}',
        '{"findings": [{"source": "build", "rule": "nope", "path": "a", "message": "m"}]}',
        '{"org": 1, "repo": "r", "findings": []}',
        '{"org": "o", "repo": ["r"], "findings": []}',
        '{"org": true, "findings": []}',
        '{"org": "", "repo": "r", "findings": []}',
        '{"org": "o", "repo": "", "findings": []}',
    ],
)
def test_merge_unreadable_input_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(text, encoding="utf-8")

    assert main(["--merge", str(bad)]) == 2
    assert "internal error" in capsys.readouterr().err


def test_mode_flags_that_do_not_apply_are_refused(tmp_path: Path) -> None:
    refused_argv = [
        ["--site-dir", str(tmp_path), "--json"],
        ["--audit", "--report-only"],
        ["--coverage", "logical-minds-foundry", "--org", "vergil-project"],
    ]
    for argv in refused_argv:
        with pytest.raises(SystemExit) as refused:
            main(argv)
        assert refused.value.code == 2
