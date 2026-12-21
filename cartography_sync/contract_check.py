"""Contract check the registry against the installed Cartography CLI.

``python -m cartography_sync.contract_check`` (run inside the pinned sync
image, e.g. ``make cartography_contract_test``). The module registry is
reviewed against a specific cartography release; this check catches a pin
bump (Dependabot or manual) that renames or removes a flag the registry still
emits, before a scheduled sync fails at runtime. It then has the installed CLI
parse every module's default argv, with placeholder credentials and the sync
itself stubbed out, so a value or flag combination the CLI rejects fails here
too.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
from typing import cast

from cartography_sync.registry import MODULE_REGISTRY, build_module_argv, module_env

# Flags the activity itself emits around the registry argv.
_BASE_FLAGS = ("--selected-modules", "--neo4j-uri", "--neo4j-user", "--neo4j-password-env-var")
_EXPECTED_VERSION = "0.145.0"

_DISCOVERY_SCRIPT = r"""
import importlib.metadata
import json

import typer

from cartography.cli import ALWAYS_SHOW_PANELS, CLI, MODULE_PANELS
from cartography.sync import TOP_LEVEL_MODULES

app = CLI()._build_app(set(MODULE_PANELS.values()) | ALWAYS_SHOW_PANELS)
command = typer.main.get_command(app)
result = {"version": importlib.metadata.version("cartography"), "modules": {}}
for module in TOP_LEVEL_MODULES:
    panel = MODULE_PANELS.get(module)
    flags = []
    if panel is not None:
        for param in command.params:
            if getattr(param, "rich_help_panel", None) != panel:
                continue
            # Deprecated aliases duplicate a canonical option and must not be
            # emitted alongside it (Microsoft/Entra and legacy report sources).
            if (param.help or "").startswith("DEPRECATED:"):
                continue
            flags.extend(option for option in param.opts if option.startswith("--"))
    result["modules"][module] = sorted(flags)
print(json.dumps(result))
"""


_PARSE_SCRIPT = r"""
import json
import os
import sys

import cartography.cli
import cartography.sync

parsed = []
cartography.sync.run_with_config = lambda sync, config: parsed.append(config) or 0

failures = {}
for case in json.load(sys.stdin):
    saved = dict(os.environ)
    os.environ.update(case["env"])
    parsed.clear()
    try:
        code = cartography.cli.main(case["argv"])
    except SystemExit as exc:
        code = exc.code
    except Exception as exc:
        code = f"{type(exc).__name__}: {exc}"
    finally:
        os.environ.clear()
        os.environ.update(saved)
    if code not in (0, None) or not parsed:
        failures[case["module"]] = str(code)
print(json.dumps(failures))
"""


def registry_flags() -> set[str]:
    """Every flag the registry can emit, plus the activity's own."""
    flags = set(_BASE_FLAGS)
    for module_flags in module_registry_flags().values():
        flags.update(module_flags)
    return flags


def module_registry_flags() -> dict[str, set[str]]:
    """The flags each module can emit."""
    result: dict[str, set[str]] = {}
    for module, spec in MODULE_REGISTRY.items():
        flags = {flag.flag for flag in spec.flags}
        flags.update(token.split("=", 1)[0] for token in spec.fixed_argv)
        flags.update(token.split("=", 1)[0] for flag in spec.flags for token in flag.with_argv)
        result[module] = flags
    return result


def module_reviewed_flags() -> dict[str, set[str]]:
    """The flags each module emits or deliberately leaves unsupported."""
    result = module_registry_flags()
    for module, spec in MODULE_REGISTRY.items():
        result[module] |= set(spec.unsupported_flags)
    return result


def _cartography_interpreter(binary: str) -> str:
    """The Python interpreter of the installed CLI entrypoint."""
    binary_path = shutil.which(binary) or binary
    first_line = pathlib.Path(binary_path).read_text(encoding="utf-8").splitlines()[0]
    if not first_line.startswith("#!"):
        raise RuntimeError(f"cannot find the Python interpreter for {binary_path}")
    return first_line[2:]


def _run_script(interpreter: str, script: str, stdin: str = "") -> object:
    completed = subprocess.run(  # noqa: S603 — pinned interpreter and constant script
        [interpreter, "-c", script],
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
    )
    # The CLI logs to stdout too; the script's JSON result is its last line.
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _cartography_contract(interpreter: str) -> dict[str, object]:
    """Inspect the CLI's modules and options."""
    return cast(dict[str, object], _run_script(interpreter, _DISCOVERY_SCRIPT))


def parse_cases() -> list[dict[str, object]]:
    """Every module's default argv, with placeholders for each credential it declares."""
    cases: list[dict[str, object]] = []
    for module, spec in MODULE_REGISTRY.items():
        required, optional = module_env(module, {})
        mappings = dict(spec.env_mappings)
        cases.append(
            {
                "module": module,
                "argv": ["--neo4j-uri=bolt://localhost:7687", *build_module_argv(module, {})],
                "env": {mappings.get(name, name): "placeholder" for name in (*required, *optional)},
            }
        )
    return cases


def _parse_failures(interpreter: str) -> dict[str, str]:
    """Modules whose default argv the installed CLI rejects."""
    return cast(dict[str, str], _run_script(interpreter, _PARSE_SCRIPT, json.dumps(parse_cases())))


def main() -> int:
    interpreter = _cartography_interpreter(os.environ.get("CARTOGRAPHY_BIN", "cartography"))
    contract = _cartography_contract(interpreter)
    version = contract.get("version")
    if version != _EXPECTED_VERSION:
        print(f"FAIL: registry targets Cartography {_EXPECTED_VERSION}, installed version is {version}")
        return 1
    modules = cast(dict[str, list[str]], contract["modules"])
    upstream = {name: set(flags) for name, flags in modules.items()}
    registered = module_reviewed_flags()
    if set(upstream) != set(registered):
        print(
            "FAIL: module registry differs from the installed Cartography modules: "
            f"missing={sorted(set(upstream) - set(registered))}, "
            f"extra={sorted(set(registered) - set(upstream))}"
        )
        return 1
    mismatches = {
        module: {
            "missing": sorted(upstream[module] - registered[module]),
            "extra": sorted(registered[module] - upstream[module]),
        }
        for module in upstream
        if upstream[module] != registered[module]
    }
    if mismatches:
        print(f"FAIL: registry options differ from Cartography {_EXPECTED_VERSION}: {mismatches}")
        return 1
    failures = _parse_failures(interpreter)
    if failures:
        print(f"FAIL: Cartography {_EXPECTED_VERSION} rejects the registry's default argv: {failures}")
        return 1
    unsupported = sum(len(spec.unsupported_flags) for spec in MODULE_REGISTRY.values())
    print(
        f"OK: all {len(registered)} Cartography {version} modules and "
        f"{sum(len(flags) for flags in registered.values())} canonical module flags are reviewed "
        f"({unsupported} deliberately unsupported), and every module's default argv parses"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
