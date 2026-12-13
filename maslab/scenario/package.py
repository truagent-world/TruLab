from __future__ import annotations

"""Scenario manifest and package checks. No loader or importer imports."""

import json
import os
import pwd
from pathlib import Path, PurePosixPath
import re
import stat

from maslab.protocol.agents import FORBIDDEN_NAMES
from maslab.protocol.errors import RegistryError
from maslab.protocol.task_templates import TEXT_LIMITS, expand_task, validate_template_definitions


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


def _allowed_top_file(name: str) -> bool:
    if name in {"scenario.json", "README.md"}:
        return True
    return name == "LICENSE" or name.startswith("LICENSE.") or name.startswith("LICENSE-")


def _reject_legacy_top(name: str) -> None:
    if name in _LEGACY_TOP:
        raise RegistryError(
            "v3 不再支持顶层 public/、channels/、sources/ 目录；"
            "请将公共文档、私有文档和工作区放在 world/ 下"
        )


def load_manifest(template: Path) -> dict:
    path = template / "scenario.json"
    if not path.is_file():
        raise RegistryError("场景包根目录缺少 scenario.json")
    if path.is_symlink():
        raise RegistryError("场景包不允许符号链接")
    if path.stat().st_size > 1024 * 1024:
        raise RegistryError("场景清单不能超过 1 MiB")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise RegistryError("场景清单不是有效 UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise RegistryError("场景清单必须是 JSON 对象")
    if "outputs" in manifest:
        raise RegistryError("v3 不再支持顶层 outputs；请将产物放入 world/ 下的文档或工作区")
    if set(manifest) - _MANIFEST_KEYS:
        raise RegistryError("场景清单存在未知字段")
    version = manifest.get("schema_version")
    if version != SCHEMA_VERSION:
        raise RegistryError(
            '场景包 schema_version 必须是 "3.0"（v3）。v2（"2.0"）已不再支持，收到 %r' % (version,)
        )
    if not isinstance(manifest.get("id"), str) or not _ID_RE.fullmatch(manifest["id"]):
        raise RegistryError("场景 id 必须为 1–40 位小写字母、数字、下划线或短横线，以字母开头")
    if not isinstance(manifest.get("version"), str) or not _VERSION_RE.fullmatch(manifest["version"]):
        raise RegistryError("version 必须为 major.minor.patch，每段 0–999")
    for key in ("title", "description", "license"):
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise RegistryError(f"{key} 必须是非空文本")
    config = manifest.get("config")
    if not isinstance(config, dict):
        raise RegistryError("config 必须是对象")
    if "groups" in config:
        raise RegistryError(
            "v3 不再支持 config.groups（D3.1）；Group 由 agents[].groups 与 count > 1 的同质池自动衍生"
        )
    if "workflow" in config:
        raise RegistryError("v3 不再支持 config.workflow（D3.3）；请只声明 task_machine")
    unknown = set(config) - ALLOWED_CONFIG_KEYS
    if unknown:
        raise RegistryError("config 存在未知字段: " + ", ".join(sorted(unknown)))
    for key in ("agents", "channels", "tasks", "events"):
        if not isinstance(config.get(key, []), list):
            raise RegistryError(f"config.{key} 必须是列表")
    for key in ("world", "task_machine", "task_templates"):
        if key in config and not isinstance(config[key], dict):
            raise RegistryError(f"config.{key} 必须是对象")
    if "briefing" in config and not isinstance(config["briefing"], str):
        raise RegistryError("briefing 必须是字符串")
    if "default_channel" in config and not isinstance(config["default_channel"], bool):
        raise RegistryError("default_channel 必须是布尔值")
    if "adhoc_channels" in config and not isinstance(config["adhoc_channels"], str):
        raise RegistryError("adhoc_channels 必须是字符串")
    return manifest


def _check_top_level(template: Path, *, allow_cases_dir: bool = True) -> None:
    for entry in template.iterdir():
        if entry.name in {"__pycache__", ".DS_Store"} or entry.name.endswith(".pyc"):
            continue
        if entry.is_symlink():
            raise RegistryError("场景包不允许符号链接")
        _reject_legacy_top(entry.name)
        if entry.is_dir():
            if entry.name == "cases":
                if allow_cases_dir:
                    continue
                raise RegistryError("Nested cases/ inside a Case is not allowed.")
            if entry.name not in _ALLOWED_TOP_DIRS:
                raise RegistryError(
                    f"场景包不允许顶层目录 {entry.name}/；"
                    "允许 world/、events/、cases/，以及开发用的 scripts/、reports/、tests/"
                )
            continue
        if entry.is_file():
            if not _allowed_top_file(entry.name):
                raise RegistryError(
                    f"场景包不允许顶层文件 {entry.name}；"
                    "允许 scenario.json、README.md 与 LICENSE*"
                )
            continue
        raise RegistryError("场景包不允许特殊文件")


def validate_package(template: Path, *, allow_cases_dir: bool = True) -> dict:
    """Validate one scenario package.

    ``allow_cases_dir=True`` is used for top-level scenarios: the ``cases/``
    directory belongs to the catalog layer, so it is skipped entirely during
    path, size, and count checks. ``allow_cases_dir=False`` is used for Cases,
    which are self-contained packages and must not own nested cases.
    """
    template = Path(template)
    if template.is_symlink():
        raise RegistryError("场景包不允许符号链接")
    if not template.is_dir():
        raise RegistryError("场景包必须是目录")
    manifest = load_manifest(template)
    _check_top_level(template, allow_cases_dir=allow_cases_dir)

    file_count = 0
    total = 0
    for path in template.rglob("*"):
        rel = path.relative_to(template)
        if allow_cases_dir and rel.parts and rel.parts[0] == "cases":
            continue
        if path.is_symlink():
            raise RegistryError("场景包不允许符号链接")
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

    config = manifest["config"]
    templates = config.get("task_templates", {})
    validate_template_definitions(templates)
    agents = config.get("agents", [])
    if not agents:
        raise RegistryError("场景包至少需要一个 Agent")
    if len(config.get("channels", [])) > 64 or len(config.get("tasks", [])) > 256 or len(config.get("events", [])) > 256:
        raise RegistryError("场景超过 v3 Channel/Task/Event 数量限制")
    names = []
    for agent in agents:
        if not isinstance(agent, dict):
            raise RegistryError("Agent 字段不合法")
        names.append(agent.get("name"))
        for group_name in agent.get("groups", []) if isinstance(agent.get("groups", []), list) else []:
            names.append(group_name)
    for channel in config.get("channels", []):
        if isinstance(channel, dict):
            names.append(channel.get("name"))
    if any(not isinstance(value, str) or not _NAME_RE.fullmatch(value) for value in names):
        raise RegistryError("Group/Agent/Channel 名称必须为 1–32 位字母、数字、下划线或短横线，以字母开头")
    for agent in agents:
        role = agent.get("role", "")
        if isinstance(role, str) and len(role.encode()) > 4096:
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
