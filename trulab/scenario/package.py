from __future__ import annotations

"""Scenario manifest and package checks. No loader or importer imports."""

import json
import os
import pwd
from pathlib import Path, PurePosixPath
import re
import stat

from trulab.protocol.agents import FORBIDDEN_NAMES
from trulab.protocol.errors import RegistryError
from trulab.protocol.task_templates import TEXT_LIMITS, expand_task, validate_template_definitions


MAX_FILES = 2000
MAX_BYTES = 2 * 1024**3
SCHEMA_VERSION = "3.0"
ALLOWED_CONFIG_KEYS = frozenset({
    "briefing",
    "agents",
    "channels",
    "default_channel",
    "adhoc_channels",
    "tasks",
    "task_templates",
    "task_machine",
    "events",
    "world",
})
_MANIFEST_KEYS = frozenset({
    "schema_version",
    "id",
    "version",
    "title",
    "description",
    "license",
    "config",
})
_LEGACY_TOP = frozenset({"public", "channels", "sources"})
_ALLOWED_TOP_DIRS = frozenset({"world", "events", "scripts", "reports", "tests", "examples", "cases"})
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
_ID_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})")


def under_operator_home(path: Path) -> bool:
    return path.is_relative_to(Path(pwd.getpwuid(os.getuid()).pw_dir).resolve())


def read_input_json(source: Path, label: str, *, private_outside_home=False):
    """Read a bounded JSON file, opening every path component without following links."""
    path = Path(source).absolute()
    if ".." in path.parts or not path.name:
        raise RegistryError(f"{label} must not contain path traversal")
    limit = 1024 * 1024
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    try:
        parent = os.open(path.anchor, flags)
        try:
            private_parent = False
            for part in path.parts[1:-1]:
                child = os.open(part, flags, dir_fd=parent)
                os.close(parent)
                parent = child
                info = os.fstat(parent)
                if info.st_uid == os.getuid() and not info.st_mode & 0o077:
                    private_parent = True
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise RegistryError(f"{label} must be a regular file of at most 1 MiB")
                if private_outside_home and not under_operator_home(path):
                    private_file = info.st_uid == os.getuid() and not info.st_mode & 0o077
                    if not (private_file or (private_parent and info.st_nlink == 1)):
                        raise RegistryError(f"{label} is outside the home directory; the original file must be readable only by the operator")
                raw = stream.read(limit + 1)
        finally:
            os.close(parent)
        if len(raw) > limit:
            raise RegistryError(f"{label} must not exceed 1 MiB")
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise RegistryError(f"Cannot read {label} or it is not valid UTF-8 JSON") from exc


def safe_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError("File path must be a relative POSIX path inside the package")
    parts = value.split("/")
    if any(p in ("", ".", "..") or (p.startswith(".") and p != ".keep") for p in parts):
        raise RegistryError("Absolute paths, hidden files, and path traversal are not allowed: " + value)
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError("Non-canonical package path: " + value)
    if path.name.lower() in FORBIDDEN_NAMES:
        raise RegistryError("Uploading credentials or runtime files is not allowed: " + value)
    return path


def _allowed_top_file(name: str) -> bool:
    if name in {"scenario.json", "README.md"}:
        return True
    return name == "LICENSE" or name.startswith("LICENSE.") or name.startswith("LICENSE-")


def _reject_legacy_top(name: str) -> None:
    if name in _LEGACY_TOP:
        raise RegistryError(
            "v3 no longer supports top-level public/, channels/, or sources/ directories; "
            "place public documents, private documents, and workspaces under world/"
        )


def load_manifest(template: Path) -> dict:
    path = template / "scenario.json"
    if not path.is_file():
        raise RegistryError("Scenario package root is missing scenario.json")
    if path.is_symlink():
        raise RegistryError("Scenario package must not contain symbolic links")
    if path.stat().st_size > 1024 * 1024:
        raise RegistryError("Scenario manifest must not exceed 1 MiB")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise RegistryError("Scenario manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise RegistryError("Scenario manifest must be a JSON object")
    if "outputs" in manifest:
        raise RegistryError("v3 no longer supports top-level outputs; place artifacts in documents or workspaces under world/")
    if set(manifest) - _MANIFEST_KEYS:
        raise RegistryError("Scenario manifest has unknown fields")
    version = manifest.get("schema_version")
    if version != SCHEMA_VERSION:
        raise RegistryError(
            'Scenario package schema_version must be "3.0" (v3). v2 ("2.0") is no longer supported; got %r' % (version,)
        )
    if not isinstance(manifest.get("id"), str) or not _ID_RE.fullmatch(manifest["id"]):
        raise RegistryError("Scenario id must be 1–40 lowercase letters, digits, underscores, or hyphens, starting with a letter")
    if not isinstance(manifest.get("version"), str) or not _VERSION_RE.fullmatch(manifest["version"]):
        raise RegistryError("version must be major.minor.patch with each part in 0–999")
    for key in ("title", "description", "license"):
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise RegistryError(f"{key} must be non-empty text")
    config = manifest.get("config")
    if not isinstance(config, dict):
        raise RegistryError("config must be an object")
    if "groups" in config:
        raise RegistryError(
            "v3 no longer supports config.groups (D3.1); Groups are derived automatically from agents[].groups and homogeneous pools with count > 1"
        )
    if "workflow" in config:
        raise RegistryError("v3 no longer supports config.workflow (D3.3); declare only task_machine")
    unknown = set(config) - ALLOWED_CONFIG_KEYS
    if unknown:
        raise RegistryError("config has unknown fields: " + ", ".join(sorted(unknown)))
    for key in ("agents", "channels", "tasks", "events"):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f"config.{key} must be a list")
    for key in ("world", "task_machine", "task_templates"):
        if key in config and not isinstance(config[key], dict):
            raise RegistryError(f"config.{key} must be an object")
    if "briefing" in config and not isinstance(config["briefing"], str):
        raise RegistryError("briefing must be a string")
    if "default_channel" in config and not isinstance(config["default_channel"], bool):
        raise RegistryError("default_channel must be a boolean")
    if "adhoc_channels" in config and not isinstance(config["adhoc_channels"], str):
        raise RegistryError("adhoc_channels must be a string")
    return manifest


def _check_top_level(template: Path, *, allow_cases_dir: bool = True) -> None:
    for entry in template.iterdir():
        if entry.name in {"__pycache__", ".DS_Store"} or entry.name.endswith(".pyc"):
            continue
        if entry.is_symlink():
            raise RegistryError("Scenario package must not contain symbolic links")
        _reject_legacy_top(entry.name)
        if entry.is_dir():
            if entry.name == "cases":
                if allow_cases_dir:
                    continue
                raise RegistryError("Nested cases/ inside a Case is not allowed.")
            if entry.name not in _ALLOWED_TOP_DIRS:
                raise RegistryError(
                    f"Scenario package does not allow top-level directory {entry.name}/; "
                    "allowed: world/, events/, cases/, and development directories scripts/, reports/, tests/"
                )
            continue
        if entry.is_file():
            if not _allowed_top_file(entry.name):
                raise RegistryError(
                    f"Scenario package does not allow top-level file {entry.name}; "
                    "allowed: scenario.json, README.md, and LICENSE*"
                )
            continue
        raise RegistryError("Scenario package must not contain special files")


def validate_package(template: Path, *, allow_cases_dir: bool = True) -> dict:
    """Validate one scenario package.

    ``allow_cases_dir=True`` is used for top-level scenarios: the ``cases/``
    directory belongs to the catalog layer, so it is skipped entirely during
    path, size, and count checks. ``allow_cases_dir=False`` is used for Cases,
    which are self-contained packages and must not own nested cases.
    """
    template = Path(template)
    if template.is_symlink():
        raise RegistryError("Scenario package must not contain symbolic links")
    if not template.is_dir():
        raise RegistryError("Scenario package must be a directory")
    manifest = load_manifest(template)
    _check_top_level(template, allow_cases_dir=allow_cases_dir)

    file_count = 0
    total = 0
    for path in template.rglob("*"):
        rel = path.relative_to(template)
        if allow_cases_dir and rel.parts and rel.parts[0] == "cases":
            continue
        if path.is_symlink():
            raise RegistryError("Scenario package must not contain symbolic links")
        if "__pycache__" in rel.parts or path.suffix == ".pyc" or path.name == ".DS_Store":
            continue
        safe_path(rel.as_posix())
        if not path.is_dir() and not path.is_file():
            raise RegistryError("Scenario package must not contain special files")
        if path.is_file() and rel.as_posix() != "scenario.json":
            file_count += 1
            total += path.stat().st_size
            if file_count > MAX_FILES or total > MAX_BYTES:
                raise RegistryError("Scenario file count or total size exceeds the limit")

    config = manifest["config"]
    templates = config.get("task_templates", {})
    validate_template_definitions(templates)
    agents = config.get("agents", [])
    if not agents:
        raise RegistryError("Scenario package requires at least one Agent")
    if len(config.get("channels", [])) > 64 or len(config.get("tasks", [])) > 256 or len(config.get("events", [])) > 256:
        raise RegistryError("Scenario exceeds v3 Channel/Task/Event count limits")
    names = []
    for agent in agents:
        if not isinstance(agent, dict):
            raise RegistryError("Invalid Agent fields")
        names.append(agent.get("name"))
        for group_name in agent.get("groups", []) if isinstance(agent.get("groups", []), list) else []:
            names.append(group_name)
    for channel in config.get("channels", []):
        if isinstance(channel, dict):
            names.append(channel.get("name"))
    if any(not isinstance(value, str) or not _NAME_RE.fullmatch(value) for value in names):
        raise RegistryError("Group/Agent/Channel names must be 1–32 letters, digits, underscores, or hyphens, starting with a letter")
    for agent in agents:
        role = agent.get("role", "")
        if isinstance(role, str) and len(role.encode()) > 4096:
            raise RegistryError("An Agent role description must not exceed 4 KiB")
    for declaration in config.get("tasks", []):
        task = expand_task(declaration, templates)
        for field, limit in TEXT_LIMITS.items():
            value = task.get(field)
            if isinstance(value, str) and len(value.encode()) > limit:
                raise RegistryError(f"Task {field} must not exceed {limit} bytes")
    return manifest


def catalog_key(manifest: dict) -> str:
    return manifest["id"] + "-v" + manifest["version"].replace(".", "_")
