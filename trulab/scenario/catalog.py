from __future__ import annotations

"""Scenario and Case catalog management.

A Scenario is a v3 package directly below ``scenarios/``. A Case is a
complete, self-contained v3 package at ``scenarios/<scenario>/cases/<case>/``
and never owns a nested ``cases/`` directory. This module only assembles,
copies, fingerprints, and validates packages; it never touches the execution
kernel (engine, runtime, raft, workflow, observability).
"""

from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile

from trulab.protocol.errors import RegistryError
from trulab.scenario.loader import load_template, parse_scenario_ref, scenario_path
from trulab.scenario.package import MAX_BYTES, MAX_FILES, load_manifest, safe_path


# Scenario and Case directory names are also valid ``manifest.id`` values.
SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")

_FINGERPRINT_VERSION = b"trulab-scenario-content-v1"
_CONTENT_IR_KEYS = (
    "briefing",
    "agents",
    "channels",
    "adhoc_channels",
    "task_machine",
    "task_templates",
    "tasks",
    "events",
    "world",
)
_CONTENT_DIRS = ("world", "events")
_IGNORED_NAMES = frozenset({"__pycache__", ".DS_Store"})


def _require_slug(name: str, label: str) -> str:
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        raise RegistryError(
            f"{label} name must be 1-40 lowercase letters, digits, underscores, or hyphens, "
            f"and start with a letter: {name!r}"
        )
    return name


def _warning(code: str, target: str, message: str) -> dict:
    return {"code": code, "target": target, "message": message}


def _is_skipped(rel: Path, *, skip_cases: bool) -> bool:
    if skip_cases and rel.parts and rel.parts[0] == "cases":
        return True
    if "__pycache__" in rel.parts:
        return True
    return rel.name in _IGNORED_NAMES or rel.suffix == ".pyc"


def _copy_tree(source: Path, dest: Path, *, skip_cases: bool) -> None:
    """Copy a package tree without following symlinks or copying ignored files."""
    for path in sorted(Path(source).rglob("*")):
        rel = path.relative_to(source)
        if _is_skipped(rel, skip_cases=skip_cases):
            continue
        if path.is_symlink():
            raise RegistryError("Scenario package must not contain symbolic links")
        target = Path(dest) / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not path.is_file():
            raise RegistryError("Scenario package must not contain special files")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            raise RegistryError(f"Target path already exists: {rel.as_posix()}")
        shutil.copy2(path, target)


def _unpack_zip(archive: Path, stage: Path, *, skip_cases: bool) -> None:
    try:
        package = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise RegistryError("Scenario package is not a valid ZIP file") from exc
    with package:
        infos = package.infolist()
        if len(infos) > MAX_FILES + 100 or sum(info.file_size for info in infos) > MAX_BYTES + 1024 * 1024:
            raise RegistryError("ZIP file count or expanded size exceeds the limit")
        seen: set[str] = set()
        for info in infos:
            raw = info.filename.rstrip("/") if info.is_dir() else info.filename
            raw_path = Path(raw)
            if skip_cases and raw_path.parts and raw_path.parts[0] == "cases":
                continue
            if any(part in _IGNORED_NAMES or part == "__pycache__" for part in raw_path.parts):
                continue
            if raw_path.suffix == ".pyc":
                continue
            rel = safe_path(raw)
            name = rel.as_posix()
            if name in seen:
                raise RegistryError("ZIP contains duplicate paths")
            seen.add(name)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise RegistryError("ZIP must not contain symbolic links or special files")
            if info.flag_bits & 1:
                raise RegistryError("Encrypted ZIP archives are not accepted")
            target = Path(stage) / rel
            try:
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                count = 0
                with package.open(info) as reader, target.open("xb") as writer:
                    for block in iter(lambda: reader.read(1024 * 1024), b""):
                        count += len(block)
                        if count > info.file_size:
                            raise RegistryError("Actual ZIP entry size exceeds the limit")
                        writer.write(block)
                if count != info.file_size:
                    raise RegistryError("Actual ZIP entry size does not match the declared size")
            except RegistryError:
                raise
            except FileExistsError as exc:
                raise RegistryError("ZIP contains duplicate paths") from exc
            except OSError as exc:
                raise RegistryError(f"Failed to extract ZIP entry: {name}") from exc


def _materialize(source: Path, stage: Path, *, skip_cases: bool) -> None:
    """Copy a directory or unpack a ZIP into ``stage``."""
    source = Path(source)
    if source.is_symlink():
        raise RegistryError("Scenario package path must not be a symbolic link")
    stage.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        _copy_tree(source, stage, skip_cases=skip_cases)
    elif source.is_file() and source.suffix.lower() == ".zip":
        _unpack_zip(source, stage, skip_cases=skip_cases)
    else:
        raise RegistryError("Scenario package must be a directory or ZIP file")
    if not (stage / "scenario.json").is_file():
        raise RegistryError("Scenario package root is missing scenario.json")


def _resolve_package(template_dir: Path, *, is_case: bool) -> tuple[dict, dict]:
    config, _fingerprint, manifest = load_template(template_dir, allow_cases_dir=not is_case)
    return config, manifest


def _canonical_content(config: dict) -> dict:
    ir = config.get("ir")
    if ir is None or not hasattr(ir, "to_dict"):
        raise RegistryError("Resolved Core IR is missing")
    data = ir.to_dict()
    content = {key: data[key] for key in _CONTENT_IR_KEYS if key in data}
    # Identifying metadata lives in the manifest and must not affect content.
    for key in ("id", "title", "description", "version"):
        content.pop(key, None)
    return content


def _content_files(template: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for dirname in _CONTENT_DIRS:
        base = template / dirname
        if base.is_symlink():
            raise RegistryError("Scenario package must not contain symbolic links")
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            rel = path.relative_to(template)
            if "__pycache__" in rel.parts or path.suffix == ".pyc" or path.name == ".DS_Store":
                continue
            if path.is_symlink():
                raise RegistryError("Scenario package must not contain symbolic links")
            if path.is_file():
                found.append((rel.as_posix(), path))
    return sorted(found)


def content_fingerprint(template_dir: Path, *, is_case: bool = False) -> str:
    """Return a deterministic SHA-256 over effective Scenario/Case content.

    The digest covers the normalized Core IR (briefing, agents, channels,
    adhoc_channels, task_machine, task_templates, tasks, events, world), plus
    the bytes and package-relative paths of every regular file under ``world/``
    and ``events/``. It deliberately ignores manifest ``id``, ``title``,
    ``description``, and ``version`` so renamed or re-versioned copies of the
    same experiment are detected as duplicates.
    """
    template = Path(template_dir)
    config, _manifest = _resolve_package(template, is_case=is_case)
    digest = sha256()
    digest.update(_FINGERPRINT_VERSION)
    digest.update(b"\0ir\0")
    digest.update(
        json.dumps(
            _canonical_content(config),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    digest.update(b"\0files\0")
    for rel_str, path in _content_files(template):
        digest.update(rel_str.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as reader:
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def _manifest_counts(manifest: dict) -> tuple[int, int, bool]:
    config = manifest.get("config")
    config = config if isinstance(config, dict) else {}
    agents = config.get("agents")
    tasks = config.get("tasks")
    world = config.get("world")
    return (
        len(agents) if isinstance(agents, list) else 0,
        len(tasks) if isinstance(tasks, list) else 0,
        bool(isinstance(world, dict) and world.get("handler")),
    )


def _scenario_entry(directory: Path, manifest: dict) -> dict:
    agents_count, tasks_count, has_handler = _manifest_counts(manifest)
    return {
        "name": directory.name,
        "id": manifest["id"],
        "title": manifest["title"],
        "description": manifest["description"],
        "version": manifest["version"],
        "agents_count": agents_count,
        "tasks_count": tasks_count,
        "has_handler": has_handler,
    }


def _case_entry(scenario_name: str, directory: Path, manifest: dict) -> dict:
    agents_count, tasks_count, has_handler = _manifest_counts(manifest)
    return {
        "name": directory.name,
        "parent": scenario_name,
        "ref": f"{scenario_name}/{directory.name}",
        "id": manifest["id"],
        "title": manifest["title"],
        "description": manifest["description"],
        "version": manifest["version"],
        "agents_count": agents_count,
        "tasks_count": tasks_count,
        "has_handler": has_handler,
    }


def _scan_cases(scenario: Path) -> list[dict]:
    cases_dir = scenario / "cases"
    if cases_dir.is_symlink() or not cases_dir.is_dir():
        return []
    found = []
    for child in sorted(cases_dir.iterdir(), key=lambda item: item.name):
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        if not (child / "scenario.json").is_file():
            continue
        try:
            manifest = load_manifest(child)
        except RegistryError:
            continue
        found.append(_case_entry(scenario.name, child, manifest))
    return found


def list_catalog(root: Path | None = None) -> list[dict]:
    """List valid Scenarios (sorted by directory name) and their Cases."""
    from trulab.paths import missing_scenarios_guidance, scenarios_root, validate_external_scenarios_dir

    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    if root.is_symlink() or not root.is_dir():
        raise RegistryError(missing_scenarios_guidance(root))
    catalog = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        if not (child / "scenario.json").is_file():
            continue
        try:
            manifest = load_manifest(child)
        except RegistryError:
            continue
        entry = _scenario_entry(child, manifest)
        entry["cases"] = _scan_cases(child)
        catalog.append(entry)
    return catalog


def list_cases(scenario_name: str, root: Path | None = None) -> list[dict]:
    """List valid Cases under one parent Scenario (sorted by directory name)."""
    _require_slug(scenario_name, "Scenario")
    return _scan_cases(scenario_path(scenario_name, root))


def clone_to_workdir(ref: str, dest: Path, root: Path | None = None) -> Path:
    """Copy ``<scenario>`` or ``<scenario>/<case>`` into ``dest`` for editing.

    Parent Scenarios are cloned without their ``cases/`` subtree so the clone
    is a standalone Scenario package; Cases are already self-contained.
    """
    _scenario_name, _case_name = parse_scenario_ref(ref)
    source = scenario_path(ref, root)
    dest = Path(dest)
    if dest.is_symlink():
        raise RegistryError("Destination path must not be a symbolic link")
    if dest.exists():
        if not dest.is_dir():
            raise RegistryError(f"Destination '{dest}' is not a directory.")
        if any(dest.iterdir()):
            raise RegistryError(f"Destination '{dest}' is not empty.")
    source_resolved = source.resolve()
    dest_resolved = dest.resolve()
    if dest_resolved == source_resolved or dest_resolved.is_relative_to(source_resolved):
        raise RegistryError("Cannot clone a Scenario into its own directory")
    dest.mkdir(parents=True, exist_ok=True)
    _copy_tree(source, dest, skip_cases=True)
    return dest


def _set_manifest_id(stage: Path, name: str) -> None:
    path = stage / "scenario.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise RegistryError("Scenario manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise RegistryError("Scenario manifest must be a JSON object")
    manifest["id"] = name
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _scenario_duplicates(root: Path, name: str, editing_name: str | None, fingerprint: str) -> list[dict]:
    skip = {name}
    if editing_name is not None:
        skip.add(editing_name)
    warnings = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name in skip or child.name.startswith("."):
            continue
        if child.is_symlink() or not child.is_dir() or not (child / "scenario.json").is_file():
            continue
        try:
            other = content_fingerprint(child)
        except Exception:
            # Duplicate detection is a soft check: an unreadable neighbour must
            # never block saving valid content.
            continue
        if other == fingerprint:
            warnings.append(_warning(
                "DUPLICATE_SCENARIO_CONTENT",
                child.name,
                f"Scenario '{name}' has the same effective content as '{child.name}'.",
            ))
    return warnings


def _editing_case(editing_ref: str | None, scenario_name: str) -> str | None:
    if editing_ref is None:
        return None
    scenario, case_name = parse_scenario_ref(editing_ref)
    if case_name is None:
        raise RegistryError("editing_ref must be <scenario>/<case>")
    return case_name if scenario == scenario_name else None


def _case_duplicates(
    parent: Path,
    scenario_name: str,
    case_name: str,
    editing_case: str | None,
    fingerprint: str,
) -> list[dict]:
    cases_dir = parent / "cases"
    if cases_dir.is_symlink() or not cases_dir.is_dir():
        return []
    skip = {case_name}
    if editing_case is not None:
        skip.add(editing_case)
    warnings = []
    for child in sorted(cases_dir.iterdir(), key=lambda item: item.name):
        if child.name in skip or child.name.startswith("."):
            continue
        if child.is_symlink() or not child.is_dir() or not (child / "scenario.json").is_file():
            continue
        try:
            other = content_fingerprint(child, is_case=True)
        except Exception:
            continue
        if other == fingerprint:
            warnings.append(_warning(
                "DUPLICATE_CASE_CONTENT",
                child.name,
                f"Case '{scenario_name}/{case_name}' has the same effective content as "
                f"'{scenario_name}/{child.name}'.",
            ))
    return warnings


def _atomic_replace_package(stage: Path, dest: Path, *, preserve_cases: bool) -> None:
    """Swap ``stage`` into ``dest`` without exposing a partially written package."""
    root = dest.parent
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{dest.name}.stage-", dir=root))
    backup = None
    cases_moved = False
    try:
        _copy_tree(stage, work, skip_cases=False)
        if dest.exists() or dest.is_symlink():
            if dest.is_symlink() or not dest.is_dir():
                raise RegistryError(f"Scenario target '{dest}' is not a directory.")
            backup = Path(tempfile.mkdtemp(prefix=f".{dest.name}.old-", dir=root))
            backup.rmdir()
            dest.rename(backup)
            if preserve_cases:
                old_cases = backup / "cases"
                if old_cases.is_symlink():
                    raise RegistryError("Scenario package must not contain symbolic links")
                if old_cases.is_dir():
                    new_cases = work / "cases"
                    if new_cases.exists():
                        raise RegistryError("Destination Scenario already contains a cases/ directory")
                    old_cases.rename(new_cases)
                    cases_moved = True
        work.rename(dest)
        work = None
    except BaseException:
        if cases_moved and backup is not None:
            try:
                if not (backup / "cases").exists():
                    (work / "cases").rename(backup / "cases")
            except OSError:
                pass
        if backup is not None and not dest.exists():
            try:
                backup.rename(dest)
            except OSError:
                pass
        raise
    finally:
        if work is not None and work.exists():
            shutil.rmtree(work, ignore_errors=True)
    if backup is not None and backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


def save_scenario(
    source: Path,
    name: str,
    *,
    root: Path | None = None,
    overwrite: bool = False,
    editing_name: str | None = None,
) -> dict:
    """Save a Scenario directory or ZIP as ``<root>/<name>``.

    Duplicate content is reported in ``warnings``; it never blocks the save
    because researchers retain full freedom to keep parallel experiments.
    """
    from trulab.paths import scenarios_root, validate_external_scenarios_dir

    _require_slug(name, "Scenario")
    if editing_name is not None:
        _require_slug(editing_name, "Scenario")
    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    root.mkdir(parents=True, exist_ok=True)
    dest = root / name
    if (dest.exists() or dest.is_symlink()) and not (overwrite or editing_name == name):
        raise RegistryError(f"Scenario '{name}' already exists.")
    with tempfile.TemporaryDirectory(prefix="trulab-scenario-save-") as temp:
        stage = Path(temp) / "package"
        _materialize(Path(source), stage, skip_cases=True)
        _set_manifest_id(stage, name)
        fingerprint = content_fingerprint(stage)
        warnings = _scenario_duplicates(root, name, editing_name, fingerprint)
        _atomic_replace_package(stage, dest, preserve_cases=True)
    return {
        "kind": "scenario",
        "name": name,
        "ref": name,
        "path": str(dest),
        "content_fingerprint": fingerprint,
        "warnings": warnings,
    }


def save_case(
    source: Path,
    scenario_name: str,
    case_name: str,
    *,
    root: Path | None = None,
    overwrite: bool = False,
    editing_ref: str | None = None,
) -> dict:
    """Save a Case directory or ZIP under ``<scenario>/cases/<case_name>``."""
    from trulab.paths import scenarios_root, validate_external_scenarios_dir

    _require_slug(scenario_name, "Scenario")
    _require_slug(case_name, "Case")
    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    parent = scenario_path(scenario_name, root)
    ref = f"{scenario_name}/{case_name}"
    cases_dir = parent / "cases"
    if cases_dir.is_symlink():
        raise RegistryError("Case directory must not be a symbolic link")
    dest = cases_dir / case_name
    if (dest.exists() or dest.is_symlink()) and not (overwrite or editing_ref == ref):
        raise RegistryError(f"Case '{ref}' already exists.")
    editing_case = _editing_case(editing_ref, scenario_name)
    with tempfile.TemporaryDirectory(prefix="trulab-case-save-") as temp:
        stage = Path(temp) / "package"
        _materialize(Path(source), stage, skip_cases=False)
        fingerprint = content_fingerprint(stage, is_case=True)
        warnings = []
        try:
            parent_fingerprint = content_fingerprint(parent)
        except Exception:
            parent_fingerprint = None
        if parent_fingerprint == fingerprint:
            warnings.append(_warning(
                "DUPLICATE_PARENT_CONTENT",
                scenario_name,
                f"Case '{ref}' has the same effective content as its parent scenario '{scenario_name}'.",
            ))
        warnings.extend(_case_duplicates(parent, scenario_name, case_name, editing_case, fingerprint))
        cases_dir.mkdir(parents=True, exist_ok=True)
        _atomic_replace_package(stage, dest, preserve_cases=False)
    return {
        "kind": "case",
        "scenario": scenario_name,
        "name": case_name,
        "ref": ref,
        "path": str(dest),
        "content_fingerprint": fingerprint,
        "warnings": warnings,
    }


def delete_case(
    scenario_name: str,
    case_name: str,
    *,
    root: Path | None = None,
) -> Path:
    """Safely delete one Case directory, then drop ``cases/`` when it is empty."""
    from trulab.paths import scenarios_root, validate_external_scenarios_dir

    _require_slug(scenario_name, "Scenario")
    _require_slug(case_name, "Case")
    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    parent = scenario_path(scenario_name, root)
    cases_dir = parent / "cases"
    if cases_dir.is_symlink():
        raise RegistryError("Case directory must not be a symbolic link")
    target = cases_dir / case_name
    ref = f"{scenario_name}/{case_name}"
    if not target.exists() and not target.is_symlink():
        raise RegistryError(f"Case '{ref}' not found.")
    if target.is_symlink():
        raise RegistryError("Scenario path must not be a symbolic link")
    if not target.is_dir():
        raise RegistryError(f"Case '{ref}' is not a directory.")
    if not target.resolve().is_relative_to(cases_dir.resolve()):
        raise RegistryError("Case must be located in the parent Scenario's cases/ directory")
    shutil.rmtree(target)
    try:
        cases_dir.rmdir()
    except OSError:
        pass
    return target
