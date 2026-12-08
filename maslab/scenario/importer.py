"""Assemble loose files or a zip archive into a validated scenario package."""
from __future__ import annotations

import json
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from maslab.protocol.errors import RegistryError
from maslab.scenario.loader import load_template
from maslab.scenario.package import MAX_BYTES, MAX_FILES, catalog_key, safe_path
from maslab.world.gateway import SQLITE_DB_SUFFIXES
from maslab.world.store import safe_world_rel


def _finalize_staged_package(stage: Path, destination: Path) -> Path:
    _, _, manifest = load_template(stage)
    for item in manifest["outputs"]:
        (stage / item["path"]).mkdir(parents=True, exist_ok=True)
    target = destination / catalog_key(manifest)
    if target.exists():
        raise RegistryError("该场景版本已经存在；请提交新版本，不覆盖已有模板")
    stage.rename(target)
    return target


def _copy_bounded_regular_file(src: Path, dst: Path, *, remaining_bytes: int, label: str) -> int:
    src = Path(src)
    try:
        info = src.lstat()
    except OSError as exc:
        raise RegistryError(f"{label} 无法读取: {src}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RegistryError(f"{label} 必须是普通文件，不允许符号链接或特殊文件: {src}")
    if info.st_size > remaining_bytes:
        raise RegistryError("场景文件数量或总大小超过上限")
    dst.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with src.open("rb") as reader, dst.open("xb") as writer:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            written += len(block)
            if written > remaining_bytes:
                raise RegistryError("场景文件数量或总大小超过上限")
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
        raise RegistryError("场景清单文件不存在或无法读取") from exc
    if stat.S_ISLNK(manifest_info.st_mode) or not stat.S_ISREG(manifest_info.st_mode):
        raise RegistryError("场景清单必须是普通文件，不允许符号链接")
    if manifest_info.st_size > 1024 * 1024:
        raise RegistryError("场景清单不能超过 1 MiB")
    with manifest_file.open("rb") as reader:
        raw_manifest = reader.read(1024 * 1024 + 1)
    if len(raw_manifest) > 1024 * 1024:
        raise RegistryError("场景清单不能超过 1 MiB")
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise RegistryError("场景清单不是有效 UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise RegistryError("场景清单必须是 JSON 对象")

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
                raise RegistryError("场景文件数量或总大小超过上限")
            if rel_str in seen or rel_str.casefold() in folded:
                raise RegistryError("场景包存在重复或大小写冲突路径")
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
                    raise RegistryError("extra_files 不能覆盖 scenario.json")
                stage_file(Path(src), rel_posix, f"附加文件 ({rel_posix})")

        manifest_modified = False
        if db_path is not None:
            db_file = Path(db_path)
            try:
                db_info = db_file.lstat()
            except OSError as exc:
                raise RegistryError(f"数据库文件无法读取: {db_file}") from exc
            if stat.S_ISLNK(db_info.st_mode) or not stat.S_ISREG(db_info.st_mode):
                raise RegistryError(f"数据库文件必须是普通文件，不允许符号链接或特殊文件: {db_file}")
            safe_path(db_file.name)
            suffix = db_file.suffix.lower()
            if suffix not in (SQLITE_DB_SUFFIXES | {".sql"}):
                raise RegistryError(f"不支持的数据库文件扩展名: {db_file.name}")

            db_key = "seed_sql" if suffix == ".sql" else "db"
            other_key = "db" if db_key == "seed_sql" else "seed_sql"
            config = manifest.get("config")
            world = config.get("world") if isinstance(config, dict) else None
            world_db = world.get("database") if isinstance(world, dict) else None
            if not isinstance(world_db, dict):
                raise RegistryError("传入数据库文件时，scenario.json 必须声明 config.world.database")
            if other_key in world_db:
                raise RegistryError(
                    f"传入的数据库文件类型 ({suffix}) 与 scenario.json 中声明的 world.database.{other_key} 冲突"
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
                raise RegistryError(f"world.database.{db_key} 需要 {expected} 文件: {target_rel.as_posix()}")

            stage_file(db_file, target_rel.as_posix(), "数据库文件")

        if manifest_modified:
            out_manifest = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            if len(out_manifest) > 1024 * 1024:
                raise RegistryError("场景清单不能超过 1 MiB")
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
                raise RegistryError("ZIP 文件数量或展开大小超限")
            seen = set()
            folded = set()
            for info in infos:
                raw = info.filename.rstrip("/") if info.is_dir() else info.filename
                path = safe_path(raw)
                name = str(path)
                if name in seen or name.casefold() in folded:
                    raise RegistryError("ZIP 存在重复或大小写冲突路径")
                seen.add(name)
                folded.add(name.casefold())
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise RegistryError("ZIP 不能包含符号链接或特殊文件")
                if info.flag_bits & 1:
                    raise RegistryError("不接受加密 ZIP")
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
                            raise RegistryError("ZIP 实际文件大小超限")
                        dst.write(block)
                if count != info.file_size:
                    raise RegistryError("ZIP 实际文件大小不一致")
        return _finalize_staged_package(stage, destination)
