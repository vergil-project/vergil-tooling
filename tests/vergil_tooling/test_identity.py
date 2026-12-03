from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from vergil_tooling.lib.identity import (
    Identity,
    IdentityConfig,
    default_config_path,
    derive_identity_mode,
    load_config,
    resolve_identity,
    resolve_identity_by_name,
    resolve_model,
    resolve_session_recent_days,
    resolve_vergil_version,
    resolve_vm_tag,
    resolve_workspace,
)
from vergil_tooling.lib.trusted_authors import OrgConfig, TrustedAuthors


@pytest.fixture()
def config_file(tmp_path: Path) -> Path:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        auth_type = "app"
        app_id = 12345
        private_key_path = "~/.config/vergil/keys/vergil-agent.pem"
    """)
    )
    return p


def test_load_config(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert isinstance(cfg, IdentityConfig)
    assert "vergil" in cfg.identities


def _identities(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "identities.toml"
    p.write_text(textwrap.dedent(body))
    return p


def test_global_paths_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", "/home/example")
    cfg = load_config(
        _identities(
            tmp_path,
            """\
            shared_root = "~"
            projects_dir = "~/dev/projects"

            [identities.a]
            vm_instance = "a"
            """,
        )
    )

    assert cfg.shared_root == "/home/example"
    assert cfg.projects_dir == "/home/example/dev/projects"


def test_old_layout_still_loads(tmp_path: Path) -> None:
    cfg = load_config(
        _identities(
            tmp_path,
            """\
            [identities.a]
            vm_instance = "a"
            projects_dir = "/p"

            [identities.b]
            vm_instance = "b"
            projects_dir = "/p"
            """,
        )
    )

    assert cfg.projects_dir == "/p"
    assert cfg.shared_root is None


def test_disagreeing_projects_dir_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _identities(
        tmp_path,
        """\
        [identities.a]
        vm_instance = "a"
        projects_dir = "/p"

        [identities.b]
        vm_instance = "b"
        projects_dir = "/q"
        """,
    )

    with pytest.raises(SystemExit):
        load_config(path)

    err = capsys.readouterr().err
    assert "a='/p'" in err
    assert "b='/q'" in err
    assert "top-level projects_dir" in err


def test_per_identity_differing_from_top_level_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _identities(
        tmp_path,
        """\
        projects_dir = "/p"

        [identities.a]
        vm_instance = "a"
        projects_dir = "/q"

        [identities.b]
        vm_instance = "b"
        projects_dir = "/p"
        """,
    )

    with pytest.raises(SystemExit):
        load_config(path)

    err = capsys.readouterr().err
    assert "'a'" in err
    assert "'b'" not in err
    assert "top-level projects_dir" in err


def test_missing_projects_dir_loads_empty(tmp_path: Path) -> None:
    cfg = load_config(_identities(tmp_path, '[identities.a]\nvm_instance = "a"\n'))

    assert cfg.projects_dir == ""
    assert cfg.shared_root is None


def test_identity_fields(config_file: Path) -> None:
    cfg = load_config(config_file)
    ident = cfg.identities["vergil"]
    assert isinstance(ident, Identity)
    assert ident.vm_instance == "vergil-agent"
    assert ident.auth_type == "app"
    assert ident.app_id == "12345"
    assert ident.model == ""  # defaults to empty when unset


def test_identity_model_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        model = "opus"
    """)
    )
    ident = load_config(p).identities["vergil"]
    assert ident.model == "opus"


def test_derive_mode_user() -> None:
    assert derive_identity_mode("vergil-user") == "user"


def test_derive_mode_audit() -> None:
    assert derive_identity_mode("vergil-audit") == "audit"


def test_derive_mode_underivable() -> None:
    assert derive_identity_mode("mimir") == ""


def test_derive_mode_ambiguous() -> None:
    assert derive_identity_mode("user-audit") == ""


def test_load_config_derives_mode_from_name(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil-user]
        vm_instance = "vergil-user"

        [identities.vergil-audit]
        vm_instance = "vergil-audit"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["vergil-user"].mode == "user"
    assert cfg.identities["vergil-audit"].mode == "audit"


def test_load_config_mode_empty_when_underivable(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert cfg.identities["vergil"].mode == ""


def test_load_config_accepts_none_auth_type(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.anonymous]
        vm_instance = "anonymous"
        auth_type = "none"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["anonymous"].auth_type == "none"


def test_load_config_expands_tilde_in_projects_dir(tmp_path: Path) -> None:
    # A leading ~ must be expanded at load so every consumer (Lima mountPoint,
    # which rejects ~, and on-disk vergil.toml lookups) gets an absolute path.
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.anonymous]
        vm_instance = "anonymous"
        auth_type = "none"
        projects_dir = "~/dev/projects"
    """)
    )
    cfg = load_config(p)
    projects_dir = cfg.identities["anonymous"].projects_dir
    assert not projects_dir.startswith("~")
    assert projects_dir == str(Path.home() / "dev" / "projects")


def test_load_config_preserves_empty_projects_dir(tmp_path: Path) -> None:
    # Empty must stay empty — a downstream check treats "" as "not configured".
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.anonymous]
        vm_instance = "anonymous"
        auth_type = "none"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["anonymous"].projects_dir == ""


def test_load_config_leaves_absolute_projects_dir_unchanged(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.anonymous]
        vm_instance = "anonymous"
        auth_type = "none"
        projects_dir = "/Users/someone/dev/projects"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["anonymous"].projects_dir == "/Users/someone/dev/projects"


def test_load_config_rejects_unknown_auth_type(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.anonymous]
        vm_instance = "anonymous"
        auth_type = "non"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_load_config_carries_orgs(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [trusted_authors]
        human = ["example-human"]
        agents = ["example-agent"]

        [orgs.example-org]
        automation_app = "example-org-automation"

        [identities.vergil-user]
        vm_instance = "vergil-user"
    """)
    )
    cfg = load_config(p)
    assert cfg.trusted_authors == TrustedAuthors(
        human=("example-human",),
        agents=("example-agent",),
        orgs={"example-org": OrgConfig(automation_app="example-org-automation")},
    )
    assert set(cfg.identities) == {"vergil-user"}


def test_identity_config_rejects_trusted_authors_without_orgs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [trusted_authors]
        human = ["example-human"]
        agents = ["example-agent"]

        [identities.vergil-user]
        vm_instance = "vergil-user"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)
    assert "no [orgs.<org>] stanza" in capsys.readouterr().err


def test_identity_config_trusted_authors_absent_is_none(config_file: Path) -> None:
    assert load_config(config_file).trusted_authors is None


def test_identity_config_rejects_invalid_trusted_authors_stanza(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [trusted_authors]
        human = ["example-human"]
        agents = ["example-human"]

        [identities.vergil-user]
        vm_instance = "vergil-user"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)
    assert "both 'human' and 'agents'" in capsys.readouterr().err


def test_identity_config_rejects_non_table_trusted_authors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "identities.toml"
    p.write_text('trusted_authors = ["example-human"]\n')
    with pytest.raises(SystemExit):
        load_config(p)
    assert "[trusted_authors] must be a table" in capsys.readouterr().err


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        load_config(tmp_path / "nonexistent.toml")


def test_default_config_path() -> None:
    result = default_config_path()
    assert result.name == "identities.toml"
    assert result.parent.name == "vergil"


def test_resolve_identity_sole(config_file: Path) -> None:
    cfg = load_config(config_file)
    ident = resolve_identity(cfg)
    assert ident.vm_instance == "vergil-agent"


def test_resolve_identity_by_name(config_file: Path) -> None:
    cfg = load_config(config_file)
    ident = resolve_identity(cfg, "vergil")
    assert ident.vm_instance == "vergil-agent"


def test_resolve_identity_not_found(config_file: Path) -> None:
    cfg = load_config(config_file)
    with pytest.raises(SystemExit):
        resolve_identity(cfg, "nonexistent")


def test_resolve_identity_ambiguous(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    with pytest.raises(SystemExit):
        resolve_identity(cfg)


def test_resolve_workspace_relative() -> None:
    assert resolve_workspace("vergil-project/vergil-tooling", "/home/user/dev") == (
        "/home/user/dev/vergil-project/vergil-tooling"
    )


def test_resolve_workspace_absolute() -> None:
    assert resolve_workspace("/custom/path", "/home/user/dev") == "/custom/path"


def test_projects_dir_field(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        projects_dir = "/home/user/projects"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["vergil"].projects_dir == "/home/user/projects"


def test_projects_dir_defaults_empty(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert cfg.identities["vergil"].projects_dir == ""


def test_default_identity_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil"

        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    assert cfg.default_identity == "vergil"


def test_default_identity_resolves(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "mimir"

        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    ident = resolve_identity(cfg)
    assert ident.vm_instance == "mimir-agent"


def test_default_identity_overridden_by_explicit(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "mimir"

        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    ident = resolve_identity(cfg, "vergil")
    assert ident.vm_instance == "vergil-agent"


def test_default_identity_not_found(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "nonexistent"

        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    with pytest.raises(SystemExit):
        resolve_identity(cfg)


def test_resolve_identity_by_name_sole(config_file: Path) -> None:
    cfg = load_config(config_file)
    name, ident = resolve_identity_by_name(cfg)
    assert name == "vergil"
    assert ident.vm_instance == "vergil-agent"


def test_resolve_identity_by_name_explicit(config_file: Path) -> None:
    cfg = load_config(config_file)
    name, ident = resolve_identity_by_name(cfg, "vergil")
    assert name == "vergil"
    assert ident.vm_instance == "vergil-agent"


def test_resolve_identity_by_name_default(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "mimir"

        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    name, ident = resolve_identity_by_name(cfg)
    assert name == "mimir"
    assert ident.vm_instance == "mimir-agent"


def test_resolve_identity_by_name_not_found(config_file: Path) -> None:
    cfg = load_config(config_file)
    with pytest.raises(SystemExit):
        resolve_identity_by_name(cfg, "nonexistent")


def test_resolve_identity_by_name_bad_default(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "nonexistent"

        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    with pytest.raises(SystemExit):
        resolve_identity_by_name(cfg)


def test_resolve_identity_by_name_ambiguous(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"

        [identities.mimir]
        vm_instance = "mimir-agent"
    """)
    )
    cfg = load_config(p)
    with pytest.raises(SystemExit):
        resolve_identity_by_name(cfg)


def test_vergil_version_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        vergil = "v2.0"

        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    assert cfg.vergil == "v2.0"


def test_vergil_version_per_identity(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        vergil = "v2.0"

        [identities.vergil]
        vm_instance = "vergil-agent"
        vergil = "v2.2"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["vergil"].vergil == "v2.2"


def test_resolve_vergil_version_from_config() -> None:
    identity = Identity(vm_instance="test")
    config = IdentityConfig(identities={"test": identity}, vergil="v2.0")
    assert resolve_vergil_version(config, identity) == "v2.0"


def test_resolve_vergil_version_identity_overrides() -> None:
    identity = Identity(vm_instance="test", vergil="v2.2")
    config = IdentityConfig(identities={"test": identity}, vergil="v2.0")
    assert resolve_vergil_version(config, identity) == "v2.2"


def test_resolve_vergil_version_missing() -> None:
    identity = Identity(vm_instance="test")
    config = IdentityConfig(identities={"test": identity})
    with pytest.raises(SystemExit):
        resolve_vergil_version(config, identity)


def test_vergil_vm_parsed_config_level(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        vergil = "v2.0"
        vergil-vm = "v2.1"

        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    assert cfg.vergil_vm == "v2.1"


def test_vergil_vm_parsed_identity_level(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        vergil = "v2.0"

        [identities.vergil]
        vm_instance = "vergil-agent"
        vergil-vm = "v2.1"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["vergil"].vergil_vm == "v2.1"


def test_resolve_vm_tag_from_identity() -> None:
    identity = Identity(vm_instance="test", vergil_vm="v2.1")
    config = IdentityConfig(identities={"test": identity}, vergil="v2.0", vergil_vm="v1.9")
    assert resolve_vm_tag(config, identity) == "v2.1"


def test_resolve_vm_tag_from_config() -> None:
    identity = Identity(vm_instance="test")
    config = IdentityConfig(identities={"test": identity}, vergil="v2.0", vergil_vm="v2.1")
    assert resolve_vm_tag(config, identity) == "v2.1"


def test_resolve_vm_tag_falls_back_to_vergil() -> None:
    identity = Identity(vm_instance="test")
    config = IdentityConfig(identities={"test": identity}, vergil="v2.0")
    assert resolve_vm_tag(config, identity) == "v2.0"


def test_claude_token_path_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        claude_token_path = "~/.config/vergil/keys/claude-oauth-token"
    """)
    )
    cfg = load_config(p)
    expected = "~/.config/vergil/keys/claude-oauth-token"
    assert cfg.identities["vergil"].claude_token_path == expected


def test_claude_token_path_defaults_empty(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert cfg.identities["vergil"].claude_token_path == ""


def test_conan_audit_token_path_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        conan_audit_token_path = "~/.config/vergil/keys/conan-audit-token"
    """)
    )
    cfg = load_config(p)
    expected = "~/.config/vergil/keys/conan-audit-token"
    assert cfg.identities["vergil"].conan_audit_token_path == expected


def test_conan_audit_token_path_defaults_empty(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert cfg.identities["vergil"].conan_audit_token_path == ""


def test_resource_fields_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        cpus = 12
        memory = "32GiB"
        disk = "100GiB"
    """)
    )
    cfg = load_config(p)
    ident = cfg.identities["vergil"]
    assert ident.cpus == 12
    assert ident.memory == "32GiB"
    assert ident.disk == "100GiB"


def test_resource_fields_default_none(config_file: Path) -> None:
    cfg = load_config(config_file)
    ident = cfg.identities["vergil"]
    assert ident.cpus is None
    assert ident.memory is None
    assert ident.disk is None


def test_resource_validation_rejects_negative_cpus(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        cpus = -1
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_resource_validation_rejects_zero_cpus(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        cpus = 0
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_resource_validation_rejects_string_cpus(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        cpus = "four"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_resource_validation_rejects_bad_memory(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        memory = "32GB"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_resource_validation_rejects_bad_disk(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        disk = "lots"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


def test_resource_validation_accepts_valid_values(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        cpus = 12
        memory = "32GiB"
        disk = "100GiB"
    """)
    )
    cfg = load_config(p)
    assert cfg.identities["vergil"].cpus == 12


def test_resource_validation_error_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        memory = "32GB"
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)
    captured = capsys.readouterr()
    assert "vergil" in captured.err
    assert "memory" in captured.err
    assert "<number>GiB" in captured.err


def test_top_level_model_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        model = "opus"

        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    assert cfg.model == "opus"
    assert cfg.identities["vergil"].model == ""  # identity-level unset


def test_resolve_model_precedence() -> None:
    cfg = IdentityConfig(identities={}, model="config-model")
    with_model = Identity(vm_instance="x", model="ident-model")
    without_model = Identity(vm_instance="x")
    assert resolve_model(cfg, with_model, "cli-model") == "cli-model"  # CLI wins
    assert resolve_model(cfg, with_model) == "ident-model"  # then identity
    assert resolve_model(cfg, without_model) == "config-model"  # then config


def test_resolve_model_none_configured() -> None:
    cfg = IdentityConfig(identities={})
    assert resolve_model(cfg, Identity(vm_instance="x")) == ""


def test_session_recent_days_parsed(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        session_recent_days = 5
        [identities.vergil]
        vm_instance = "vergil-agent"
        session_recent_days = 2
    """)
    )
    cfg = load_config(p)
    assert cfg.session_recent_days == 5
    assert cfg.identities["vergil"].session_recent_days == 2


def test_session_recent_days_defaults_none_per_identity(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
    """)
    )
    cfg = load_config(p)
    assert cfg.session_recent_days == 7  # built-in config default
    assert cfg.identities["vergil"].session_recent_days is None


def test_resolve_session_recent_days_cascade() -> None:
    cfg = IdentityConfig(identities={}, session_recent_days=5)
    ident = Identity(vm_instance="x", session_recent_days=2)
    assert resolve_session_recent_days(cfg, ident) == 2  # identity override
    assert resolve_session_recent_days(cfg, Identity(vm_instance="x")) == 5  # config fallback


def test_resolve_session_recent_days_builtin_default() -> None:
    cfg = IdentityConfig(identities={})
    assert resolve_session_recent_days(cfg, Identity(vm_instance="x")) == 7


def test_session_recent_days_must_be_positive(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil]
        vm_instance = "vergil-agent"
        session_recent_days = 0
    """)
    )
    with pytest.raises(SystemExit):
        load_config(p)


# -- host-override cascade (issue #99) ----------------------------------------


def test_identity_parses_host_overrides(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        default_identity = "vergil-user"

        [identities.vergil-user]
        vm_instance = "vergil-user"

        [identities.vergil-user."logical-minds-foundry"."mq-cluster-tooling"]
        memory = "32GiB"
    """)
    )
    config = load_config(p)
    ident = config.identities["vergil-user"]
    assert ident.overrides[("logical-minds-foundry", "mq-cluster-tooling")] == {"memory": "32GiB"}


def test_identity_without_overrides_defaults_empty(tmp_path: Path) -> None:
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil-user]
        vm_instance = "vergil-user"
    """)
    )
    assert load_config(p).identities["vergil-user"].overrides == {}


def test_org_level_scalar_is_not_a_repo_override(tmp_path: Path) -> None:
    # An org table holding a scalar (the reserved org-level tier, not a repo subtable)
    # must NOT be collected as a (org, repo) override.
    p = tmp_path / "identities.toml"
    p.write_text(
        textwrap.dedent("""\
        [identities.vergil-user]
        vm_instance = "vergil-user"

        [identities.vergil-user."logical-minds-foundry"]
        memory = "16GiB"
    """)
    )
    assert load_config(p).identities["vergil-user"].overrides == {}
