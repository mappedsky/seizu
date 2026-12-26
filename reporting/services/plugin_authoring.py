"""Publish Agent Plugin packages, and edit one skill of a published one.

A package is the only place a skill is stored, so editing a skill means
rewriting its files and publishing the whole package as the next revision
(STO-022). Everything a caller did not ask to change -- supporting files,
``mcp.json``, unrelated front matter -- is carried over.
"""

import json
from typing import Any

import yaml

from reporting.schema.mcp_config import ToolParamDef
from reporting.schema.plugins import PluginFile, PluginListItem, PluginSkillItem, PluginValidationResponse
from reporting.services import plugin_packages, report_store
from reporting.services.report_store.base import PluginRevisionConflict


class PluginExists(ValueError):
    """A plugin with the requested ID is already installed."""


class InvalidPackage(ValueError):
    """A package that can't be published, with the diagnostics that say why."""

    def __init__(self, response: PluginValidationResponse) -> None:
        errors = [item.message for item in response.diagnostics if item.severity == "error"]
        super().__init__("; ".join(errors) or "Invalid plugin package")
        self.response = response


async def publish_package(
    files: list[PluginFile],
    user_id: str,
    comment: str | None = None,
    expected_revision: int | None = None,
) -> PluginListItem:
    """Publish ``files`` as a plugin's next revision, or its first.

    Publishing the current contents again is a no-op. Raises ``InvalidPackage``,
    or ``PluginRevisionConflict`` when ``expected_revision`` is not current;
    ``0`` means the plugin must not be installed.
    """
    parsed = plugin_packages.parse_package(files)
    if not parsed.valid:
        raise InvalidPackage(parsed.response())
    existing = await report_store.get_plugin(parsed.plugin_id)
    # Checked before the no-op short circuit so a stale base is always refused,
    # never quietly reported as success. The store re-checks it under the row
    # lock; this only spares the write when the answer is already known.
    if expected_revision is not None and expected_revision != (existing.current_revision if existing else 0):
        raise PluginRevisionConflict(parsed.plugin_id)
    if existing and existing.package_digest == parsed.package_digest:
        return existing
    diagnostics = list(parsed.diagnostics)
    declared_version = parsed.manifest.get("version")
    if existing is not None and declared_version and declared_version == existing.package_version:
        # Not an error: identity inside Seizu is the revision and the package
        # digest, both server-assigned. It matters once the package leaves --
        # an exported ZIP carries only the manifest version.
        diagnostics.append(
            plugin_packages.diagnostic(
                "warning",
                "unchanged_package_version",
                f"Package contents changed but version is still {declared_version!r}."
                " Seizu tracks this revision by its digest, but once this package is"
                " exported and installed elsewhere, tools outside Seizu have only the"
                " version to compare and cannot tell it apart from the previous one.",
                path="plugin.json",
            )
        )
    return await report_store.publish_plugin(
        plugin_id=parsed.plugin_id,
        manifest=parsed.manifest,
        files=parsed.files,
        skills=parsed.skills,
        diagnostics=[item.model_dump() for item in diagnostics],
        package_digest=parsed.package_digest,
        created_by=user_id,
        comment=comment,
        expected_revision=expected_revision,
    )


async def create_plugin(name: str, description: str, version: str, user_id: str) -> PluginListItem:
    """Publish an empty package. Raises ``ValueError`` when the name is unusable or taken."""
    plugin_id = plugin_packages.derive_seizu_id(name)
    if plugin_id is None:
        raise ValueError(
            "Package name does not derive a Seizu id. Use lower-case words separated by single "
            "hyphens, starting with a letter and at most 31 characters."
        )
    if await report_store.get_plugin(plugin_id):
        raise PluginExists(f"Plugin {plugin_id!r} already exists")
    manifest = {
        "$schema": plugin_packages.PLUGIN_SCHEMA,
        "name": name,
        "version": version,
        "description": description,
    }
    try:
        return await publish_package([_manifest_file(manifest)], user_id, "Created plugin", expected_revision=0)
    except PluginRevisionConflict as exc:
        raise PluginExists(f"Plugin {plugin_id!r} already exists") from exc


async def update_plugin(
    plugin_id: str,
    user_id: str,
    *,
    description: str | None = None,
    version: str | None = None,
    comment: str | None = None,
) -> PluginListItem:
    """Change the manifest's description or version. A field left ``None`` keeps its value."""
    plugin, files, manifest = await _load(plugin_id)
    if description is not None:
        manifest["description"] = description
    if version is not None:
        manifest["version"] = version
    files["plugin.json"] = _manifest_file(manifest)
    return await publish_package(list(files.values()), user_id, comment, plugin.current_revision)


async def get_skill(plugin_id: str, skill_id: str, revision: int | None = None) -> PluginSkillItem | None:
    """A skill as the current revision has it, or as ``revision`` declared it."""
    if revision is None:
        return await report_store.get_plugin_skill(plugin_id, skill_id)
    parsed = plugin_packages.parse_package(await report_store.read_plugin_files(plugin_id, revision))
    skill = next((item for item in parsed.skills if item.skill_id == skill_id), None)
    return skill.model_copy(update={"revision": revision}) if skill else None


async def save_skill(
    plugin_id: str,
    skill_id: str,
    user_id: str,
    *,
    create: bool,
    title: str | None = None,
    description: str | None = None,
    template: str | None = None,
    parameters: list[ToolParamDef] | None = None,
    triggers: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    comment: str | None = None,
) -> tuple[PluginSkillItem, list[str]]:
    """Create or change one skill and publish the package.

    A field left ``None`` keeps its current value. Returns the stored skill and
    any warnings about it. Raises ``ValueError`` when nothing was published.
    """
    plugin, files, manifest = await _load(plugin_id)
    current = await report_store.get_plugin_skill(plugin_id, skill_id)
    if create and current is not None:
        raise ValueError(f"Skill {skill_id!r} already exists in plugin {plugin_id!r}")
    if not create and current is None:
        raise ValueError(f"Plugin {plugin_id!r} has no skill {skill_id!r}")
    portable_name = current.portable_name if current else skill_id.replace("_", "-")
    path = f"{current.source_path if current else f'skills/{portable_name}'}/SKILL.md"

    front_matter: dict[str, Any] = {"name": portable_name}
    body = ""
    if path in files:
        existing_matter, existing_body, error = plugin_packages.skill_frontmatter(files[path].content, path)
        if error or existing_matter is None or existing_body is None:
            # Present but unreadable: it is someone's work, not a blank slate.
            raise ValueError(error or f"{path} can't be read")
        front_matter, body = existing_matter, existing_body
    if description is not None:
        front_matter["description"] = description
    if allowed_tools is not None:
        front_matter.pop("allowed-tools", None)
        if allowed_tools:
            front_matter["allowed-tools"] = " ".join(plugin_packages.allowed_tool_entries(allowed_tools))
    if template is not None:
        body = template
    header = yaml.safe_dump(front_matter, sort_keys=False, allow_unicode=True).strip()
    files[path] = PluginFile(path=path, content=f"---\n{header}\n---\n{body}".encode(), media_type="text/markdown")

    config = _skill_configs(manifest).setdefault(portable_name, {})
    if title is not None:
        config["title"] = title
    if triggers is not None:
        config["triggers"] = triggers
    if parameters is not None:
        config["parameters"] = [parameter.model_dump() for parameter in parameters]
    files["plugin.json"] = _manifest_file(manifest)

    parsed = plugin_packages.parse_package(list(files.values()))
    about_skill = [
        item.message
        for item in plugin_packages.applicable_diagnostics(parsed.diagnostics)
        if item.skill == portable_name or item.path == path
    ]
    # The parser drops a skill it can't use and keeps the package. Publishing
    # that would remove the skill the caller asked to change.
    if parsed.valid and not any(item.skill_id == skill_id for item in parsed.skills):
        raise ValueError("; ".join(about_skill) or f"Skill {skill_id!r} is not valid")
    await publish_package(parsed.files, user_id, comment, plugin.current_revision)
    stored = await report_store.get_plugin_skill(plugin_id, skill_id)
    if stored is None:
        raise ValueError(f"Skill {skill_id!r} was removed while it was being saved")
    return stored, about_skill


async def delete_skill(plugin_id: str, skill_id: str, user_id: str, comment: str | None = None) -> bool:
    """Publish the package without one skill and its files. False when it has no such skill."""
    skill = await report_store.get_plugin_skill(plugin_id, skill_id)
    if skill is None:
        return False
    plugin, files, manifest = await _load(plugin_id)
    _skill_configs(manifest).pop(skill.portable_name, None)
    files["plugin.json"] = _manifest_file(manifest)
    kept = [file for path, file in files.items() if not path.startswith(f"{skill.source_path}/")]
    await publish_package(kept, user_id, comment or f"Deleted skill {skill_id}", plugin.current_revision)
    return True


async def _load(plugin_id: str) -> tuple[PluginListItem, dict[str, PluginFile], dict[str, Any]]:
    plugin = await report_store.get_plugin(plugin_id)
    if plugin is None:
        raise ValueError(f"Plugin {plugin_id!r} not found")
    files = {file.path: file for file in await report_store.read_plugin_files(plugin_id, plugin.current_revision)}
    return plugin, files, json.loads(files["plugin.json"].content)


def _skill_configs(manifest: dict[str, Any]) -> dict[str, Any]:
    """The manifest's per-skill settings, to edit in place.

    The parser accepts a package whose ``extensions``, or Seizu's entry in it, is
    null or otherwise unusable, and reads it as absent. So does this.
    """
    node = manifest
    for key in ("extensions", plugin_packages.EXTENSION_NAMESPACE, "skills"):
        if not isinstance(node.get(key), dict):
            node[key] = {}
        node = node[key]
    return node


def _manifest_file(manifest: dict[str, Any]) -> PluginFile:
    return PluginFile(
        path="plugin.json",
        content=json.dumps(manifest, indent=2, ensure_ascii=False).encode(),
        media_type="application/json",
    )
