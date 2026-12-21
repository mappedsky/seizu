import pathlib

import pytest

from cartography_sync.contract_check import module_registry_flags
from cartography_sync.registry import (
    ALWAYS_ENABLED_MODULES,
    MODULE_REGISTRY,
    build_module_argv,
    module_env,
    parse_enabled_modules,
    validate_module_params,
)

_ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("", []),
        ("aws,github", ["aws", "github"]),
        (" aws, github ,,aws ", ["aws", "github"]),
    ],
)
def test_parse_enabled_modules(raw, expected):
    assert parse_enabled_modules(raw) == expected


def test_cve_argv_contains_selected_modules_and_fixed_flags():
    # Exactly one sync stage per subprocess: create-indexes and analysis are
    # separate registry modules placed as their own stages, never repeated
    # per module.
    argv = build_module_argv("cve", {})
    assert argv == [
        "--selected-modules=cve",
        "--cve-enabled",
        "--cve-api-key-env-var=CARTOGRAPHY_NIST_NVD_TOKEN",
        "--nist-cve-url=https://services.nvd.nist.gov/rest/json/cves/2.0/",
    ]


def test_structural_stages_are_registered_and_always_enabled():
    assert ALWAYS_ENABLED_MODULES <= set(MODULE_REGISTRY)
    assert build_module_argv("create-indexes", {}) == ["--selected-modules=create-indexes"]
    assert build_module_argv("analysis", {}) == [
        "--selected-modules=analysis",
        "--analysis-job-directory=/etc/cartography/analysis",
    ]


def test_aws_defaults_apply_sync_all_profiles():
    argv = build_module_argv("aws", {})
    assert "--aws-sync-all-profiles" in argv
    assert "--permission-relationships-file=/etc/cartography/permission_relationships.yaml" in argv


def test_aws_boolean_false_omits_flag():
    argv = build_module_argv("aws", {"aws_sync_all_profiles": False})
    assert "--aws-sync-all-profiles" not in argv


def test_string_value_joins_flag_in_single_token():
    argv = build_module_argv("aws", {"aws_requested_syncs": "ec2,s3"})
    assert "--aws-requested-syncs=ec2,s3" in argv
    # The value never becomes its own argv token.
    assert "ec2,s3" not in argv


def test_credential_env_var_names_are_fixed_constants():
    argv = build_module_argv("crowdstrike", {})
    assert "--crowdstrike-client-id-env-var=CARTOGRAPHY_CROWDSTRIKE_CLIENT_ID" in argv
    assert "--crowdstrike-client-secret-env-var=CARTOGRAPHY_CROWDSTRIKE_CLIENT_SECRET" in argv


def test_repeatable_string_list_emits_one_flag_per_value():
    argv = build_module_argv("cve_metadata", {"cve_metadata_src": ["nvd", "epss"]})
    assert "--cve-metadata-src=nvd" in argv
    assert "--cve-metadata-src=epss" in argv
    assert validate_module_params("cve_metadata", {"cve_metadata_src": ["invalid"]})


def test_unknown_module_rejected():
    errors = validate_module_params("not-a-module", {})
    assert errors and "unknown cartography module" in errors[0]


def test_unknown_param_rejected():
    errors = validate_module_params("cve", {"neo4j_uri": "bolt://evil:7687"})
    assert errors and "does not allow param" in errors[0]


@pytest.mark.parametrize(
    "value",
    [
        "ec2 --bogus",  # space → separate-token attempt
        "ec2\n--bogus",  # newline
        "ec2;rm",  # shell metachar (belt and suspenders; there is no shell)
        'ec2"',  # quote
        "ec2$HOME",  # env expansion chars
        "",  # empty
        123,  # wrong type
        True,  # wrong type
    ],
)
def test_string_param_injection_values_rejected(value):
    errors = validate_module_params("aws", {"aws_requested_syncs": value})
    assert errors


def test_okta_org_id_pattern_enforced():
    assert validate_module_params("okta", {"okta_org_id": "acme.okta-1"}) == []
    assert validate_module_params("okta", {"okta_org_id": "acme org"})
    assert validate_module_params("okta", {"okta_org_id": "acme/../etc"})


def test_boolean_param_requires_bool():
    errors = validate_module_params("aws", {"aws_sync_all_profiles": "true"})
    assert errors and "must be a boolean" in errors[0]


def test_build_module_argv_raises_on_invalid_config():
    with pytest.raises(ValueError):
        build_module_argv("aws", {"aws_requested_syncs": "ec2 --bogus"})
    with pytest.raises(ValueError):
        build_module_argv("nope", {})


def test_registry_entries_are_well_formed():
    assert len(MODULE_REGISTRY) == 73
    for name, spec in MODULE_REGISTRY.items():
        assert spec.name == name
        assert spec.description
        assert all(token.startswith("--") for token in spec.fixed_argv)
        assert all(env.startswith("CARTOGRAPHY_") and env.upper() == env for env in spec.required_env)
        assert all(env.startswith("CARTOGRAPHY_") and env.upper() == env for env in spec.optional_env)
        flag_env = {env for flag in spec.flags for env in (*flag.requires_env, *flag.replaces_env)}
        assert all(env.startswith("CARTOGRAPHY_") and env.upper() == env for env in flag_env)
        declared_env = set(spec.required_env) | set(spec.optional_env) | flag_env
        mappings = dict(spec.env_mappings)
        assert set(mappings) <= declared_env
        assert all(source.startswith("CARTOGRAPHY_") for source in mappings)
        aliases = dict(spec.env_aliases)
        assert set(aliases) <= declared_env
        assert all(alias.startswith("CARTOGRAPHY_") for names in aliases.values() for alias in names)
        for token in (*spec.fixed_argv, *(token for flag in spec.flags for token in flag.with_argv)):
            assert token.startswith("--")
            flag, _, value = token.partition("=")
            if flag.endswith("-env-var"):
                assert value in declared_env
            if any(part in flag for part in ("-file", "-kubeconfig", "-source", "-directory")):
                assert value.startswith("/")
        for flag in spec.flags:
            assert flag.flag.startswith("--")
            assert flag.type in ("boolean", "number", "string", "enum", "string_list")
        # Every module builds a valid default argv.
        argv = build_module_argv(name, {})
        assert argv[0] == f"--selected-modules={name}"


def test_unsupported_flags_are_never_emitted():
    emitted = module_registry_flags()
    for name, spec in MODULE_REGISTRY.items():
        assert not set(spec.unsupported_flags) & emitted[name], name
    assert MODULE_REGISTRY["azure"].unsupported_flags == ("--azure-access-token-env-var",)
    assert set(MODULE_REGISTRY["microsoft"].unsupported_flags) == {
        "--microsoft-delegated-auth",
        "--microsoft-access-token-env-var",
    }


def test_okta_oauth_service_app_replaces_the_api_key():
    params = {"okta_org_id": "acme", "okta_client_id": "0oa1"}
    argv = build_module_argv("okta", params)
    assert "--okta-client-id=0oa1" in argv
    assert "--okta-private-key-env-var=CARTOGRAPHY_OKTA_PRIVATE_KEY" in argv
    # Cartography rejects the private key without a client ID, and a key and
    # an API key together, so neither appears in the other's run.
    assert not any(token.startswith("--okta-api-key-env-var") for token in argv)
    assert module_env("okta", params) == (("CARTOGRAPHY_OKTA_PRIVATE_KEY",), ())

    default_argv = build_module_argv("okta", {"okta_org_id": "acme"})
    assert "--okta-api-key-env-var=CARTOGRAPHY_OKTA_API_KEY" in default_argv
    assert not any(token.startswith("--okta-private-key-env-var") for token in default_argv)
    assert module_env("okta", {}) == (("CARTOGRAPHY_OKTA_API_KEY",), ())


def test_anthropic_federation_uses_the_fixed_token_path_instead_of_the_api_key():
    params = {
        "anthropic_federation_rule_id": "fdrl_1",
        "anthropic_organization_id": "org",
        "anthropic_service_account_id": "svac_1",
    }
    argv = build_module_argv("anthropic", params)
    assert "--anthropic-identity-token-file=/var/run/secrets/cartography/anthropic/token" in argv
    assert not any(token.startswith("--anthropic-apikey-env-var") for token in argv)
    assert module_env("anthropic", params) == ((), ())
    assert not any(token.startswith("--anthropic-identity-token-file") for token in build_module_argv("anthropic", {}))


def test_gke_clusters_repeat_one_flag_per_cluster():
    argv = build_module_argv(
        "kubernetes",
        {"gke_clusters": ["projects/p/locations/l/clusters/a", "projects/p/locations/l/clusters/b"]},
    )
    assert "--gke-cluster=projects/p/locations/l/clusters/a" in argv
    assert "--gke-cluster=projects/p/locations/l/clusters/b" in argv
    assert "--gke-endpoint=dns" in argv
    assert validate_module_params("kubernetes", {"gke_endpoint": "anywhere"})


@pytest.mark.parametrize(
    ("module", "param", "value"),
    [
        ("aws", "aws_tagging_api_cleanup_batch", 0),
        ("zoom", "zoom_lookback_days", 31),
        ("zoom", "zoom_lookback_days", 0),
        ("wiz", "wiz_lookback_days", 0),
        ("opsgenie", "opsgenie_request_timeout", 0),
    ],
)
def test_numeric_bounds_match_the_cli(module, param, value):
    assert validate_module_params(module, {param: value})


def _all_credential_env() -> set[str]:
    names: set[str] = set()
    for spec in MODULE_REGISTRY.values():
        names.update(spec.required_env, spec.optional_env)
        for flag in spec.flags:
            names.update(flag.requires_env)
    return names


def test_every_credential_reaches_the_sync_worker_and_env_example():
    compose = (_ROOT / "docker-compose.yml").read_text()
    worker = compose[compose.index("\n  seizu-cartography-worker:\n") :]
    env_example = (_ROOT / ".env.example").read_text()
    for name in sorted(_all_credential_env()):
        assert f"- {name}" in worker, name
        assert f"{name}=" in env_example, name


def test_every_fixed_report_directory_is_created():
    dockerfile = (_ROOT / "Dockerfile.cartography").read_text()
    setup = (_ROOT / ".config" / "setup.sh").read_text()
    for spec in MODULE_REGISTRY.values():
        for token in spec.fixed_argv:
            flag, _, path = token.partition("=")
            if flag.endswith("-source"):
                assert path in dockerfile, path
                assert path.replace("/etc/cartography/", "./.compose/cartography/") in setup, path
