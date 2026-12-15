"""Assemble loose files or a zip archive into a validated scenario package."""
from __future__ import annotations

import json
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from trulab.protocol.errors import RegistryError
from trulab.scenario.loader import load_template
from trulab.scenario.package import MAX_BYTES, MAX_FILES, catalog_key, load_manifest, safe_path
from trulab.world.gateway import SQLITE_DB_SUFFIXES
from trulab.world.store import safe_world_rel


def _finalize_staged_package(stage: Path, destination: Path) -> Path:
    _config, _fingerprint, manifest = load_template(stage)
    target = destination / catalog_key(manifest)
    if target.exists():
        raise RegistryError("This Scenario version already exists; submit a new version instead of overwriting the existing template")
    stage.rename(target)
    return target


def _copy_bounded_regular_file(src: Path, dst: Path, *, remaining_bytes: int, label: str) -> int:
    src = Path(src)
    try:
        info = src.lstat()
    except OSError as exc:
        raise RegistryError(f"Cannot read {label}: {src}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RegistryError(f"{label} must be a regular file; symbolic links and special files are not allowed: {src}")
    if info.st_size > remaining_bytes:
        raise RegistryError("Scenario file count or total size exceeds the limit")
    dst.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with src.open("rb") as reader, dst.open("xb") as writer:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            written += len(block)
            if written > remaining_bytes:
                raise RegistryError("Scenario file count or total size exceeds the limit")
            writer.write(block)
    return written


def import_files(
    manifest_path: Path,
    destination: Path,
    *,
    db_path: Path | None = None,
    extra_files: dict[str, Path] | None = None,
) -> Path:
    """Assemble loose ``scenario.json`` + optional database/extra files into a validated catalog package."""
    manifest_file = Path(manifest_path)
    try:
        manifest_info = manifest_file.lstat()
    except OSError as exc:
        raise RegistryError("Scenario manifest file does not exist or cannot be read") from exc
    if stat.S_ISLNK(manifest_info.st_mode) or not stat.S_ISREG(manifest_info.st_mode):
        raise RegistryError("Scenario manifest must be a regular file and must not be a symbolic link")
    if manifest_info.st_size > 1024 * 1024:
        raise RegistryError("Scenario manifest must not exceed 1 MiB")
    with manifest_file.open("rb") as reader:
        raw_manifest = reader.read(1024 * 1024 + 1)
    if len(raw_manifest) > 1024 * 1024:
        raise RegistryError("Scenario manifest must not exceed 1 MiB")
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise RegistryError("Scenario manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise RegistryError("Scenario manifest must be a JSON object")

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".scenario-upload-", dir=destination) as temp:
        stage = Path(temp) / "package"
        stage.mkdir(mode=0o700)
        seen: set[str] = set()
        folded: set[str] = set()
        file_count = 0
        total_bytes = 0

        def stage_file(src: Path, rel_str: str, label: str) -> None:
            nonlocal file_count, total_bytes
            if file_count + 1 > MAX_FILES:
                raise RegistryError("Scenario file count or total size exceeds the limit")
            if rel_str in seen or rel_str.casefold() in folded:
                raise RegistryError("Scenario package contains duplicate or case-conflicting paths")
            seen.add(rel_str)
            folded.add(rel_str.casefold())
            written = _copy_bounded_regular_file(
                src,
                stage / rel_str,
                remaining_bytes=MAX_BYTES - total_bytes,
                label=label,
            )
            file_count += 1
            total_bytes += written

        if extra_files:
            for raw_rel, src in extra_files.items():
                rel_posix = str(safe_path(raw_rel))
                if rel_posix == "scenario.json":
                    raise RegistryError("extra_files must not overwrite scenario.json")
                stage_file(Path(src), rel_posix, f"Extra file ({rel_posix})")

        manifest_modified = False
        if db_path is not None:
            db_file = Path(db_path)
            try:
                db_info = db_file.lstat()
            except OSError as exc:
                raise RegistryError(f"Cannot read database file: {db_file}") from exc
            if stat.S_ISLNK(db_info.st_mode) or not stat.S_ISREG(db_info.st_mode):
                raise RegistryError(f"Database file must be a regular file; symbolic links and special files are not allowed: {db_file}")
            safe_path(db_file.name)
            suffix = db_file.suffix.lower()
            if suffix not in (SQLITE_DB_SUFFIXES | {".sql"}):
                raise RegistryError(f"Unsupported database file extension: {db_file.name}")

            db_key = "seed_sql" if suffix == ".sql" else "db"
            other_key = "db" if db_key == "seed_sql" else "seed_sql"
            config = manifest.get("config")
            world = config.get("world") if isinstance(config, dict) else None
            world_db = world.get("database") if isinstance(world, dict) else None
            if not isinstance(world_db, dict):
                raise RegistryError("When a database file is supplied, scenario.json must declare config.world.database")
            if other_key in world_db:
                raise RegistryError(
                    f"Supplied database file type ({suffix}) conflicts with world.database.{other_key} declared in scenario.json"
                )

            declared = world_db.get(db_key)
            if declared is None:
                target_rel = PurePosixPath("world") / db_file.name
                world_db[db_key] = target_rel.as_posix()
                manifest_modified = True
            elif isinstance(declared, str) and "/" not in declared and "\\" not in declared:
                target_rel = PurePosixPath("world") / safe_path(declared)
                world_db[db_key] = target_rel.as_posix()
                manifest_modified = True
            else:
                target_rel = safe_world_rel(declared, f"world.database.{db_key}")

            expected_suffixes = {".sql"} if db_key == "seed_sql" else SQLITE_DB_SUFFIXES
            if target_rel.suffix.lower() not in expected_suffixes:
                expected = "/".join(sorted(expected_suffixes))
                raise RegistryError(f"world.database.{db_key} requires a {expected} file: {target_rel.as_posix()}")

            stage_file(db_file, target_rel.as_posix(), "Database file")

        if manifest_modified:
            out_manifest = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            if len(out_manifest) > 1024 * 1024:
                raise RegistryError("Scenario manifest must not exceed 1 MiB")
            (stage / "scenario.json").write_bytes(out_manifest)
        else:
            (stage / "scenario.json").write_bytes(raw_manifest)

        return _finalize_staged_package(stage, destination)


def import_zip(archive: Path, destination: Path) -> Path:
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".scenario-upload-", dir=destination) as temp:
        stage = Path(temp) / "package"
        stage.mkdir(mode=0o700)
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()
            if len(infos) > MAX_FILES + 100 or sum(i.file_size for i in infos) > MAX_BYTES + 1024 * 1024:
                raise RegistryError("ZIP file count or expanded size exceeds the limit")
            seen = set()
            folded = set()
            for info in infos:
                raw = info.filename.rstrip("/") if info.is_dir() else info.filename
                path = safe_path(raw)
                name = str(path)
                if name in seen or name.casefold() in folded:
                    raise RegistryError("ZIP contains duplicate or case-conflicting paths")
                seen.add(name)
                folded.add(name.casefold())
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise RegistryError("ZIP must not contain symbolic links or special files")
                if info.flag_bits & 1:
                    raise RegistryError("Encrypted ZIP archives are not accepted")
                target = stage / name
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                count = 0
                with z.open(info) as src, target.open("xb") as dst:
                    for block in iter(lambda: src.read(1024 * 1024), b""):
                        count += len(block)
                        if count > info.file_size:
                            raise RegistryError("Actual ZIP entry size exceeds the limit")
                        dst.write(block)
                if count != info.file_size:
                    raise RegistryError("Actual ZIP entry size does not match the declared size")
        return _finalize_staged_package(stage, destination)


def _import_directory(source: Path, destination: Path) -> Path:
    source = Path(source)
    if source.is_symlink() or not source.is_dir():
        raise RegistryError("Scenario source must be a real directory")
    if not (source / "scenario.json").is_file() or (source / "scenario.json").is_symlink():
        raise RegistryError("Scenario package root is missing scenario.json")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".scenario-upload-", dir=destination) as temp:
        stage = Path(temp) / "package"
        stage.mkdir(mode=0o700)
        file_count = 0
        total_bytes = 0
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise RegistryError("Scenario package must not contain symbolic links")
            rel = path.relative_to(source)
            if "__pycache__" in rel.parts or path.suffix == ".pyc" or path.name == ".DS_Store":
                continue
            rel_str = str(safe_path(rel.as_posix()))
            if path.is_dir():
                (stage / rel_str).mkdir(parents=True, exist_ok=True)
                continue
            if not path.is_file():
                raise RegistryError("Scenario package must not contain special files")
            if file_count + 1 > MAX_FILES:
                raise RegistryError("Scenario file count or total size exceeds the limit")
            written = _copy_bounded_regular_file(
                path,
                stage / rel_str,
                remaining_bytes=MAX_BYTES - total_bytes,
                label="Scenario file",
            )
            file_count += 1
            total_bytes += written
        return _finalize_staged_package(stage, destination)


def import_scenario(source: Path, destination: Path, *, db_path: Path | None = None) -> Path:
    """Import a v3 scenario directory, ZIP, or scenario.json (optional ``--db`` packaged under world/)."""
    source = Path(source)
    if source.is_symlink():
        raise RegistryError("Scenario package path must not be a symbolic link")
    if source.is_dir():
        if db_path is not None:
            raise RegistryError("Directory Scenario packages cannot be used together with a database file")
        return _import_directory(source, destination)
    if source.is_file() and source.suffix.lower() == ".json":
        return import_files(source, destination, db_path=db_path)
    if source.is_file() and source.suffix.lower() == ".zip":
        if db_path is not None:
            raise RegistryError("ZIP Scenario packages cannot be used together with a database file")
        return import_zip(source, destination)
    raise RegistryError("import_scenario accepts only a Scenario directory, a ZIP file, or scenario.json")


def list_scenarios(root: Path | None = None) -> list:
    """List validated v3 scenario packages directly under ``root``."""
    from trulab.paths import missing_scenarios_guidance, scenarios_root, validate_external_scenarios_dir

    root = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    if root.is_symlink() or not root.is_dir():
        raise RegistryError(missing_scenarios_guidance(root))
    found = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir() or not (child / "scenario.json").is_file():
            continue
        try:
            manifest = load_manifest(child)
        except RegistryError:
            continue
        found.append({
            "name": child.name,
            "id": manifest["id"],
            "version": manifest["version"],
            "title": manifest["title"],
            "path": str(child),
        })
    return found
