"""Safely read operator inputs and unpack a v2 scenario into the catalog."""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import stat
import tempfile
import zipfile

from maslab.protocol.errors import RegistryError
from maslab.protocol.scenario_package import (
    FORBIDDEN_NAMES, MAX_BYTES, MAX_FILES, catalog_key, load_manifest, safe_path, validate_package,
)
# The legacy app.scenario_package module also exposes the template validators.
from maslab.protocol.scenario_schema import load_template
from maslab.protocol.task_templates import TEXT_LIMITS, expand_task, validate_template_definitions


def under_operator_home(path: Path) -> bool:
    return path.is_relative_to(Path(pwd.getpwuid(os.getuid()).pw_dir).resolve())


def read_input_json(source: Path, label: str, *, private_outside_home=False):
    """Read a bounded JSON file, opening every path component without following links."""
    path = Path(source).absolute()
    if ".." in path.parts or not path.name:
        raise RegistryError(f"{label} 不允许路径穿越")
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
                    raise RegistryError(f"{label} 必须是最多 1 MiB 的普通文件")
                if private_outside_home and not under_operator_home(path):
                    private_file = info.st_uid == os.getuid() and not info.st_mode & 0o077
                    if not (private_file or (private_parent and info.st_nlink == 1)):
                        raise RegistryError(f"{label} 位于家目录外时，原件须仅操作者可读")
                raw = stream.read(limit + 1)
        finally:
            os.close(parent)
        if len(raw) > limit:
            raise RegistryError(f"{label} 不能超过 1 MiB")
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise RegistryError(f"{label} 无法读取或不是有效 UTF-8 JSON") from exc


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
        _, _, manifest = load_template(stage)
        for item in manifest["outputs"]:
            (stage / item["path"]).mkdir(parents=True, exist_ok=True)
        target = destination / catalog_key(manifest)
        if target.exists():
            raise RegistryError("该场景版本已经存在；请提交新版本，不覆盖已有模板")
        stage.rename(target)
        return target
