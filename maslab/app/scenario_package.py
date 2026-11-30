"""Declarative v2 scenario packages: validate/import data without executing scenario code."""
from __future__ import annotations

import json
import os
import pwd
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import zipfile

from maslab.protocol.errors import RegistryError
from maslab.protocol.task_templates import TEXT_LIMITS, expand_task, validate_template_definitions


MAX_FILES = 2000
MAX_BYTES = 2 * 1024**3
FORBIDDEN_NAMES = {".env", "credentials.json", "agent-keys.json", "state.json", "tools.sock"}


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


def safe_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or ":" in value or len(value) > 1024:
        raise RegistryError("文件路径必须是包内的相对 POSIX 路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") or (p.startswith(".") and p != ".keep") for p in parts):
        raise RegistryError("不允许绝对路径、隐藏文件或路径穿越: " + value)
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise RegistryError("不规范的包内路径: " + value)
    if path.name.lower() in FORBIDDEN_NAMES:
        raise RegistryError("不允许上传凭据或运行态文件: " + value)
    return path


def load_manifest(template: Path) -> dict:
    path = template / "scenario.json"
    if not path.is_file():
        raise RegistryError("场景包根目录缺少 scenario.json")
    if path.stat().st_size > 1024 * 1024:
        raise RegistryError("场景清单不能超过 1 MiB")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise RegistryError("场景清单不是有效 UTF-8 JSON") from exc
    allowed = {"schema_version", "id", "version", "title", "description", "license", "config", "outputs"}
    if not isinstance(manifest, dict) or set(manifest) - allowed:
        raise RegistryError("场景清单存在未知字段")
    if manifest.get("schema_version") != "2.0":
        raise RegistryError("仅支持场景包 schema_version 2.0")
    if not isinstance(manifest.get("id"), str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", manifest["id"]):
        raise RegistryError("场景 id 必须为 1–40 位小写字母、数字、下划线或短横线，以字母开头")
    if not isinstance(manifest.get("version"), str) or not re.fullmatch(r"(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})", manifest["version"]):
        raise RegistryError("version 必须为 major.minor.patch，每段 0–999")
    for key in ("title", "description", "license"):
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise RegistryError(f"{key} 必须是非空文本")
    if not isinstance(manifest.get("config"), dict):
        raise RegistryError("config 必须是对象")
    for key in ("agents", "groups", "channels", "tasks", "events"):
        if not isinstance(manifest["config"].get(key, []), list):
            raise RegistryError(f"config.{key} 必须是列表")
    for key in ("world", "task_machine", "task_templates"):
        if key in manifest["config"] and not isinstance(manifest["config"][key], dict):
            raise RegistryError(f"config.{key} 必须是对象")
    outputs = manifest.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        raise RegistryError("outputs 必须声明至少一个产物目录")
    return manifest


def validate_package(template: Path) -> dict:
    template = Path(template)
    if template.is_symlink():
        raise RegistryError("场景包不允许符号链接")
    manifest = load_manifest(template)

    file_count = 0
    total = 0
    for path in template.rglob("*"):
        if path.is_symlink():
            raise RegistryError("场景包不允许符号链接")
        rel = path.relative_to(template)
        if "__pycache__" in rel.parts or path.suffix == ".pyc" or path.name == ".DS_Store":
            continue
        safe_path(rel.as_posix())
        if not path.is_dir() and not path.is_file():
            raise RegistryError("场景包不允许特殊文件")
        if path.is_file() and rel.as_posix() != "scenario.json":
            file_count += 1
            total += path.stat().st_size
            if file_count > MAX_FILES or total > MAX_BYTES:
                raise RegistryError("场景文件数量或总大小超过上限")

    outputs_seen = set()
    channel_names = {c.get("name") for c in manifest["config"].get("channels", []) if isinstance(c, dict)}
    for item in manifest["outputs"]:
        if not isinstance(item, dict) or set(item) != {"path", "description"} or not isinstance(item["description"], str):
            raise RegistryError("outputs 项必须包含 path/description")
        name = str(safe_path(item["path"]))
        parts = PurePosixPath(name).parts
        if name in outputs_seen or parts[0] not in {"public", "channels"} or len(parts) < 2:
            raise RegistryError("产物目录必须在 public/ 或 channels/<name>/ 共享作用域内，且不得重复")
        if parts[0] == "channels" and (len(parts) < 3 or parts[1] not in channel_names):
            raise RegistryError("产物引用未知 Channel")
        outputs_seen.add(name)
        if (template / name).exists() and not (template / name).is_dir():
            raise RegistryError("产物路径不是目录")

    config = manifest["config"]
    templates = config.get("task_templates", {})
    validate_template_definitions(templates)
    if not config.get("agents"):
        raise RegistryError("场景包至少需要一个 Agent")
    if len(config.get("groups", [])) > 32 or len(config.get("channels", [])) > 64 or len(config.get("tasks", [])) > 256:
        raise RegistryError("场景超过 v2 Group/Channel/Task 数量限制")
    values = list(config.get("groups", [])) + [
        i.get("name") for k in ("agents", "channels") for i in config.get(k, []) if isinstance(i, dict)
    ]
    if any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", v) for v in values):
        raise RegistryError("Group/Agent/Channel 名称必须为 1–32 位字母、数字、下划线或短横线，以字母开头")
    for agent in config.get("agents", []):
        if isinstance(agent, dict) and isinstance(agent.get("role", ""), str) and len(agent.get("role", "").encode()) > 4096:
            raise RegistryError("单个 Agent 角色说明不能超过 4 KiB")
    for declaration in config.get("tasks", []):
        task = expand_task(declaration, templates)
        for field, limit in TEXT_LIMITS.items():
            value = task.get(field)
            if isinstance(value, str) and len(value.encode()) > limit:
                raise RegistryError(f"Task {field} 不能超过 {limit} 字节")
    return manifest


def catalog_key(manifest: dict) -> str:
    return manifest["id"] + "-v" + manifest["version"].replace(".", "_")


def import_zip(archive: Path, destination: Path) -> Path:
    from maslab.app.scenario import load_template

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
