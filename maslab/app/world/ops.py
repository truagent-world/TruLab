"""Declarative no-code SQLite operations (``world.operations``) and validation."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any, Literal
from uuid import uuid4

from maslab.app.world.mounts import _validate_allowed_by
from maslab.app.world.provider import OpResult, fit_world_response
from maslab.app.world.store import (
    WORLD_DIR,
    SqliteStore,
    _seed_authorizer,
    authorize_actor,
    check_under,
    equals_clause,
    format_target_key,
    is_sqlite_auth_error,
    make_write_sql_authorizer,
    quote_ident,
    readonly_sql_authorizer,
    safe_world_rel,
    scan_sql_statement,
    sql_row_to_json,
)
from maslab.protocol.errors import RegistryError, WorldError
from maslab.protocol.tool_protocol import LIMIT as TOOL_MESSAGE_LIMIT


MAX_WORLD_JSON_BYTES = 1024 * 1024
MAX_READ_TARGET_KEYS = 100

OP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
GUARD_ALIAS_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
INVARIANT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
TEMPLATE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)\}")

BUILTIN_SQL_PARAMS = frozenset(
    {
        "_actor_name",
        "_actor_id",
        "_actor_groups_json",
        "_actor_is_system",
        "_now_iso",
        "_uuid",
        "_uuid12",
    }
)

_PARAM_TYPES = frozenset({"string", "int", "float", "bool", "json"})
_PARAM_SPEC_KEYS = frozenset(
    {
        "type",
        "required",
        "default",
        "description",
        "enum",
        "regex",
        "min",
        "max",
        "min_length",
        "max_length",
        "not_blank",
        "nullable",
    }
)
_COMMON_OP_KEYS = frozenset({"kind", "description", "allowed_by", "params", "target_keys"})
_READ_OP_KEYS = _COMMON_OP_KEYS | frozenset({"sql", "cardinality", "not_found_message", "max_rows", "target_key_template"})
_WRITE_OP_KEYS = _COMMON_OP_KEYS | frozenset(
    {
        "guards",
        "preconditions",
        "steps",
        "allowed_write_tables",
        "returns_sql",
        "returns_cardinality",
        "supports_dry_run",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_world_json(raw: Any, template: Path, *, label: str, expected_type: type) -> Any:
    """Load an inline JSON value or a bounded ``world/*.json`` reference inside ``template``."""
    if isinstance(raw, expected_type):
        return deepcopy(raw)
    if isinstance(raw, str):
        rel = safe_world_rel(raw, label)
        if rel.suffix.lower() != ".json":
            raise RegistryError(f"{label} 需要 .json 文件: {raw}")
        path = template / rel
        check_under(path, template / WORLD_DIR)
        if not path.exists():
            raise RegistryError(f"{label} 文件不存在: {raw}")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RegistryError(f"{label} 必须是普通文件: {raw}")
        with path.open("rb") as reader:
            data = reader.read(MAX_WORLD_JSON_BYTES + 1)
        if len(data) > MAX_WORLD_JSON_BYTES:
            raise RegistryError(f"{label} JSON 文件不能超过 1 MiB: {raw}")
        try:
            loaded = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise RegistryError(f"{label} 不是有效 UTF-8 JSON ({raw}): {exc}") from exc
        if not isinstance(loaded, expected_type):
            raise RegistryError(f"{label} 内容类型不合法: 期望 {expected_type.__name__}")
        return loaded
    raise RegistryError(f"{label} 必须是 {expected_type.__name__} 或 world/*.json 相对路径")


def _validate_op_allowed_by(
    raw: Any,
    *,
    groups: set[str] | None,
    agent_names: set[str] | None,
    label: str,
) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"{label} 必须是非空选择器列表")
    non_system = [item for item in raw if item != "system"]
    if non_system:
        _validate_allowed_by(non_system, groups=groups, agent_names=agent_names, label=label)
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise RegistryError(f"{label} 选择器格式不合法: {item!r}")
        if item not in out:
            out.append(item)
    return out


def _validate_template_str(raw: Any, *, label: str, allowed_names: set[str] | None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise RegistryError(f"{label} 必须是非空字符串模板")
    names = TEMPLATE_PLACEHOLDER_RE.findall(raw)
    stripped = TEMPLATE_PLACEHOLDER_RE.sub("", raw)
    if "{" in stripped or "}" in stripped:
        raise RegistryError(f"{label} 包含非法占位符语法: {raw!r}")
    if allowed_names is not None:
        for name in names:
            if name not in allowed_names:
                raise RegistryError(f"{label} 引用了未声明参数占位符: {name}")
    return raw


def _render_template(template_str: str, values: dict[str, Any]) -> str | None:
    missing = False

    def repl(match: re.Match[str]) -> str:
        nonlocal missing
        val = values.get(match.group(1))
        if val is None:
            missing = True
            return ""
        return str(val)

    rendered = TEMPLATE_PLACEHOLDER_RE.sub(repl, template_str)
    if missing or not rendered:
        return None
    return rendered


def _coerce_param_value(
    name: str,
    value: Any,
    spec: dict[str, Any],
    *,
    compiled_regex: re.Pattern[str] | None,
    error_cls: type[Exception],
) -> Any:
    ptype = spec["type"]
    required = spec.get("required", False)
    nullable = spec.get("nullable", False)

    if value is None:
        if nullable or not required:
            return None
        raise error_cls(f"参数 '{name}' 不能为空")

    if ptype == "string":
        if not isinstance(value, str):
            raise error_cls(f"参数 '{name}' 必须是字符串")
        if spec.get("not_blank") and not value.strip():
            raise error_cls(f"参数 '{name}' 不能为空白字符串")
        min_len = spec.get("min_length")
        if min_len is not None and len(value) < min_len:
            raise error_cls(f"参数 '{name}' 长度不能小于 {min_len}")
        max_len = spec.get("max_length")
        if max_len is not None and len(value) > max_len:
            raise error_cls(f"参数 '{name}' 长度不能超过 {max_len}")
        if compiled_regex is not None and compiled_regex.search(value) is None:
            raise error_cls(f"参数 '{name}' 格式不符合要求")
    elif ptype == "int":
        if type(value) is not int or not (-(2**63) <= value < 2**63):
            raise error_cls(f"参数 '{name}' 必须是 64 位整数")
        min_v = spec.get("min")
        if min_v is not None and value < min_v:
            raise error_cls(f"参数 '{name}' 不能小于 {min_v}")
        max_v = spec.get("max")
        if max_v is not None and value > max_v:
            raise error_cls(f"参数 '{name}' 不能大于 {max_v}")
    elif ptype == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise error_cls(f"参数 '{name}' 必须是有限数值")
        value = float(value)
        min_v = spec.get("min")
        if min_v is not None and value < min_v:
            raise error_cls(f"参数 '{name}' 不能小于 {min_v}")
        max_v = spec.get("max")
        if max_v is not None and value > max_v:
            raise error_cls(f"参数 '{name}' 不能大于 {max_v}")
    elif ptype == "bool":
        if not isinstance(value, bool):
            raise error_cls(f"参数 '{name}' 必须是布尔值")
    elif ptype == "json":
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise error_cls(f"参数 '{name}' 必须是可 JSON 序列化的值") from exc
    else:
        raise error_cls(f"参数 '{name}' 使用了不支持的类型: {ptype!r}")

    enum_vals = spec.get("enum")
    if enum_vals is not None and value not in enum_vals:
        raise error_cls(f"参数 '{name}' 必须是以下取值之一: {enum_vals}")
    return value


def _validate_param_spec(name: Any, raw: Any, *, label: str, forbid_dry_run: bool) -> dict[str, Any]:
    if not isinstance(name, str) or not IDENT_RE.fullmatch(name) or name.startswith("_"):
        raise RegistryError(f"{label} 参数名不合法（须为字母开头、非下划线前缀）: {name!r}")
    if forbid_dry_run and name == "dry_run":
        raise RegistryError(f"{label} 开启 supports_dry_run 时不能将参数命名为 dry_run")
    if not isinstance(raw, dict):
        raise RegistryError(f"{label}.{name} 必须是对象")
    unknown = set(raw) - _PARAM_SPEC_KEYS
    if unknown:
        raise RegistryError(f"{label}.{name} 包含未知字段: {sorted(unknown)}")

    ptype = raw.get("type", "string")
    if ptype not in _PARAM_TYPES:
        raise RegistryError(f"{label}.{name}.type 仅支持 {sorted(_PARAM_TYPES)}")

    spec: dict[str, Any] = {"type": ptype}
    for bool_key, default_val in (("required", False), ("nullable", False)):
        val = raw.get(bool_key, default_val)
        if not isinstance(val, bool):
            raise RegistryError(f"{label}.{name}.{bool_key} 必须是布尔值")
        spec[bool_key] = val

    if "description" in raw:
        if not isinstance(raw["description"], str):
            raise RegistryError(f"{label}.{name}.description 必须是字符串")
        spec["description"] = raw["description"]

    if "not_blank" in raw:
        if ptype != "string" or not isinstance(raw["not_blank"], bool):
            raise RegistryError(f"{label}.{name}.not_blank 仅可用于 string 类型且须为布尔值")
        spec["not_blank"] = raw["not_blank"]

    compiled_regex: re.Pattern[str] | None = None
    if "regex" in raw and raw["regex"] is not None:
        if ptype != "string" or not isinstance(raw["regex"], str):
            raise RegistryError(f"{label}.{name}.regex 仅可用于 string 类型且须为正则表达式字符串")
        try:
            compiled_regex = re.compile(raw["regex"])
        except re.error as exc:
            raise RegistryError(f"{label}.{name}.regex 正则非法: {exc}") from exc
        spec["regex"] = raw["regex"]

    for len_key in ("min_length", "max_length"):
        if len_key in raw and raw[len_key] is not None:
            lv = raw[len_key]
            if ptype != "string" or type(lv) is not int or lv < 0:
                raise RegistryError(f"{label}.{name}.{len_key} 仅可用于 string 类型且须为非负整数")
            spec[len_key] = lv
    if spec.get("min_length") is not None and spec.get("max_length") is not None:
        if spec["min_length"] > spec["max_length"]:
            raise RegistryError(f"{label}.{name}.min_length 不能大于 max_length")

    for num_key in ("min", "max"):
        if num_key in raw and raw[num_key] is not None:
            nv = raw[num_key]
            if ptype not in {"int", "float"} or isinstance(nv, bool) or not isinstance(nv, (int, float)) or not math.isfinite(float(nv)):
                raise RegistryError(f"{label}.{name}.{num_key} 仅可用于 int/float 数值范围约束")
            spec[num_key] = int(nv) if ptype == "int" and type(nv) is int else float(nv)
    if spec.get("min") is not None and spec.get("max") is not None and spec["min"] > spec["max"]:
        raise RegistryError(f"{label}.{name}.min 不能大于 max")

    if "enum" in raw and raw["enum"] is not None:
        ev = raw["enum"]
        if not isinstance(ev, list) or not ev:
            raise RegistryError(f"{label}.{name}.enum 必须是非空列表")
        normalized_enum = []
        enum_probe_spec = {k: v for k, v in spec.items()}
        for item in ev:
            if item is None:
                raise RegistryError(f"{label}.{name}.enum 不允许 null 元素（请用 nullable）")
            normalized_enum.append(
                _coerce_param_value(name, item, enum_probe_spec, compiled_regex=compiled_regex, error_cls=RegistryError)
            )
        spec["enum"] = normalized_enum

    if "default" in raw:
        default_val = raw["default"]
        if default_val is not None:
            default_val = _coerce_param_value(
                name, default_val, spec, compiled_regex=compiled_regex, error_cls=RegistryError
            )
        spec["default"] = default_val
    return spec


def validate_invariants_config(raw: Any, template: Path) -> list[dict[str, Any]]:
    """Validate inline or external ``world.database.invariants`` declarations."""
    if raw is None:
        return []
    loaded = load_world_json(raw, template, label="world.database.invariants", expected_type=list)
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(loaded):
        label = f"world.database.invariants[{idx}]"
        if not isinstance(item, dict) or set(item) - {"id", "assert_sql", "error_code", "message"}:
            raise RegistryError(f"{label} 字段不合法")
        inv_id = item.get("id")
        if not isinstance(inv_id, str) or not INVARIANT_ID_RE.fullmatch(inv_id) or inv_id in seen:
            raise RegistryError(f"{label}.id 不合法或重复: {inv_id!r}")
        seen.add(inv_id)
        cleaned_sql, used_params = scan_sql_statement(item.get("assert_sql"), label=f"{label}.assert_sql")
        if used_params:
            raise RegistryError(f"{label}.assert_sql 不能引用参数占位符: {sorted(used_params)}")
        err_code = item.get("error_code", "INVARIANT_VIOLATION")
        if not isinstance(err_code, str) or not err_code.strip():
            raise RegistryError(f"{label}.error_code 必须是非空字符串")
        msg = item.get("message")
        if not isinstance(msg, str) or not msg.strip():
            raise RegistryError(f"{label}.message 必须是非空字符串")
        normalized.append(
            {
                "id": inv_id,
                "assert_sql": cleaned_sql,
                "error_code": err_code.strip(),
                "message": msg.strip(),
            }
        )
    return normalized


def validate_operations_config(
    raw: Any,
    template: Path,
    *,
    groups: set[str] | None = None,
    agent_names: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Validate inline or external ``world.operations`` declarations."""
    if raw is None:
        return {}
    loaded = load_world_json(raw, template, label="world.operations", expected_type=dict)
    normalized: dict[str, dict[str, Any]] = {}

    for op_name, spec in loaded.items():
        if not isinstance(op_name, str) or not OP_NAME_RE.fullmatch(op_name) or op_name == "help":
            raise RegistryError(f"world.operations 操作名不合法: {op_name!r}")
        if not isinstance(spec, dict):
            raise RegistryError(f"world.operations.{op_name} 必须是对象")
        label = f"world.operations.{op_name}"
        kind = spec.get("kind")
        if kind not in {"read", "write"}:
            raise RegistryError(f"{label}.kind 仅支持 'read' 或 'write'")

        allowed_op_keys = _READ_OP_KEYS if kind == "read" else _WRITE_OP_KEYS
        unknown = set(spec) - allowed_op_keys
        if unknown:
            raise RegistryError(f"{label} 包含不支持字段: {sorted(unknown)}")

        description = spec.get("description", "")
        if not isinstance(description, str):
            raise RegistryError(f"{label}.description 必须是字符串")

        allowed_by = _validate_op_allowed_by(
            spec.get("allowed_by"),
            groups=groups,
            agent_names=agent_names,
            label=f"{label}.allowed_by",
        )

        supports_dry_run = False
        if kind == "write":
            raw_dry = spec.get("supports_dry_run", False)
            if not isinstance(raw_dry, bool):
                raise RegistryError(f"{label}.supports_dry_run 必须是布尔值")
            supports_dry_run = raw_dry

        raw_params = spec.get("params") or {}
        if not isinstance(raw_params, dict):
            raise RegistryError(f"{label}.params 必须是对象")
        norm_params: dict[str, dict[str, Any]] = {}
        for pname, pspec in raw_params.items():
            norm_params[pname] = _validate_param_spec(
                pname,
                pspec,
                label=f"{label}.params",
                forbid_dry_run=supports_dry_run,
            )

        param_names = set(norm_params)
        target_keys: list[str] = []
        raw_tks = spec.get("target_keys") or []
        if not isinstance(raw_tks, list):
            raise RegistryError(f"{label}.target_keys 必须是字符串列表")
        for idx, item in enumerate(raw_tks):
            target_keys.append(
                _validate_template_str(
                    item,
                    label=f"{label}.target_keys[{idx}]",
                    allowed_names=param_names,
                )
            )

        entry: dict[str, Any] = {
            "kind": kind,
            "description": description,
            "params": norm_params,
            "target_keys": target_keys,
        }
        if allowed_by is not None:
            entry["allowed_by"] = allowed_by

        if kind == "read":
            cleaned_sql, used = scan_sql_statement(spec.get("sql"), label=f"{label}.sql")
            unknown_binds = used - (param_names | BUILTIN_SQL_PARAMS)
            if unknown_binds:
                raise RegistryError(f"{label}.sql 引用了未声明参数: {sorted(unknown_binds)}")
            cardinality = spec.get("cardinality", "many")
            if cardinality not in {"many", "one", "optional_one"}:
                raise RegistryError(f"{label}.cardinality 仅支持 many / one / optional_one")
            max_rows = spec.get("max_rows", 200)
            if type(max_rows) is not int or not 1 <= max_rows <= 1000:
                raise RegistryError(f"{label}.max_rows 必须是 1..1000 的整数")
            entry["sql"] = cleaned_sql
            entry["cardinality"] = cardinality
            entry["max_rows"] = max_rows
            if "not_found_message" in spec and spec["not_found_message"] is not None:
                if not isinstance(spec["not_found_message"], str) or not spec["not_found_message"].strip():
                    raise RegistryError(f"{label}.not_found_message 必须是非空字符串")
                entry["not_found_message"] = spec["not_found_message"]
            if "target_key_template" in spec and spec["target_key_template"] is not None:
                entry["target_key_template"] = _validate_template_str(
                    spec["target_key_template"],
                    label=f"{label}.target_key_template",
                    allowed_names=None,
                )
            normalized[op_name] = entry
            continue

        # Write operation validation
        raw_guards = spec.get("guards") or []
        if not isinstance(raw_guards, list):
            raise RegistryError(f"{label}.guards 必须是列表")
        guard_aliases: set[str] = set()
        norm_guards: list[dict[str, Any]] = []
        for idx, guard in enumerate(raw_guards):
            glabel = f"{label}.guards[{idx}]"
            if not isinstance(guard, dict) or set(guard) - {"alias", "table", "key", "expected_rev", "target_key"}:
                raise RegistryError(f"{glabel} 字段不合法")
            alias = guard.get("alias")
            if not isinstance(alias, str) or not GUARD_ALIAS_RE.fullmatch(alias) or alias in guard_aliases:
                raise RegistryError(f"{glabel}.alias 不合法或重复: {alias!r}")
            guard_aliases.add(alias)
            table = guard.get("table")
            if not isinstance(table, str) or not table or "\x00" in table or table.casefold().startswith("sqlite_"):
                raise RegistryError(f"{glabel}.table 不合法: {table!r}")
            raw_key = guard.get("key")
            if not isinstance(raw_key, dict) or not raw_key:
                raise RegistryError(f"{glabel}.key 必须是非空主键映射对象")
            norm_key: dict[str, Any] = {}
            for col, expr in raw_key.items():
                if not isinstance(col, str) or not col or "\x00" in col:
                    raise RegistryError(f"{glabel}.key 列名不合法: {col!r}")
                if isinstance(expr, str) and expr.startswith(":"):
                    pname = expr[1:]
                    if pname not in param_names:
                        raise RegistryError(f"{glabel}.key.{col} 引用了未声明参数: {pname}")
                    norm_key[col] = expr
                elif expr is not None and isinstance(expr, (str, int, float, bool)):
                    norm_key[col] = expr
                else:
                    raise RegistryError(f"{glabel}.key.{col} 必须是 ':param' 或非空标量")
            g_entry: dict[str, Any] = {"alias": alias, "table": table, "key": norm_key}
            if "expected_rev" in guard and guard["expected_rev"] is not None:
                rev_expr = guard["expected_rev"]
                if not isinstance(rev_expr, str) or not rev_expr.startswith(":") or rev_expr[1:] not in param_names:
                    raise RegistryError(f"{glabel}.expected_rev 必须是引用已有参数的 ':param'")
                g_entry["expected_rev"] = rev_expr
            if "target_key" in guard and guard["target_key"] is not None:
                g_entry["target_key"] = _validate_template_str(
                    guard["target_key"],
                    label=f"{glabel}.target_key",
                    allowed_names=param_names,
                )
            norm_guards.append(g_entry)

        guard_bindings = {
            f"_guard_{a}_{suffix}"
            for a in guard_aliases
            for suffix in ("current_rev", "next_rev")
        }
        available_binds = param_names | BUILTIN_SQL_PARAMS | guard_bindings

        raw_pre = spec.get("preconditions") or []
        if not isinstance(raw_pre, list):
            raise RegistryError(f"{label}.preconditions 必须是列表")
        norm_pre: list[dict[str, Any]] = []
        for idx, pre in enumerate(raw_pre):
            plabel = f"{label}.preconditions[{idx}]"
            if not isinstance(pre, dict) or set(pre) - {"assert_sql", "error_code", "message"}:
                raise RegistryError(f"{plabel} 字段不合法")
            cleaned_sql, used = scan_sql_statement(pre.get("assert_sql"), label=f"{plabel}.assert_sql")
            unknown_binds = used - available_binds
            if unknown_binds:
                raise RegistryError(f"{plabel}.assert_sql 引用了未声明参数: {sorted(unknown_binds)}")
            err_code = pre.get("error_code", "PRECONDITION_FAILED")
            if not isinstance(err_code, str) or not err_code.strip():
                raise RegistryError(f"{plabel}.error_code 必须是非空字符串")
            msg = pre.get("message")
            if not isinstance(msg, str) or not msg.strip():
                raise RegistryError(f"{plabel}.message 必须是非空字符串")
            norm_pre.append({"assert_sql": cleaned_sql, "error_code": err_code.strip(), "message": msg.strip()})

        raw_steps = spec.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise RegistryError(f"{label}.steps 必须是非空步骤列表")
        norm_steps: list[dict[str, Any]] = []
        for idx, step in enumerate(raw_steps):
            slabel = f"{label}.steps[{idx}]"
            if not isinstance(step, dict) or set(step) - {
                "sql",
                "expect_rowcount",
                "min_rowcount",
                "max_rowcount",
                "error_code",
                "message",
            }:
                raise RegistryError(f"{slabel} 字段不合法")
            cleaned_sql, used = scan_sql_statement(step.get("sql"), label=f"{slabel}.sql")
            unknown_binds = used - available_binds
            if unknown_binds:
                raise RegistryError(f"{slabel}.sql 引用了未声明参数: {sorted(unknown_binds)}")
            s_entry: dict[str, Any] = {"sql": cleaned_sql}
            if "expect_rowcount" in step and step["expect_rowcount"] is not None:
                if "min_rowcount" in step or "max_rowcount" in step:
                    raise RegistryError(f"{slabel} 的 expect_rowcount 不能与 min/max_rowcount 共用")
                erc = step["expect_rowcount"]
                if type(erc) is not int or erc < 0:
                    raise RegistryError(f"{slabel}.expect_rowcount 必须是非负整数")
                s_entry["expect_rowcount"] = erc
            for rc_key in ("min_rowcount", "max_rowcount"):
                if rc_key in step and step[rc_key] is not None:
                    rc_val = step[rc_key]
                    if type(rc_val) is not int or rc_val < 0:
                        raise RegistryError(f"{slabel}.{rc_key} 必须是非负整数")
                    s_entry[rc_key] = rc_val
            if s_entry.get("min_rowcount") is not None and s_entry.get("max_rowcount") is not None:
                if s_entry["min_rowcount"] > s_entry["max_rowcount"]:
                    raise RegistryError(f"{slabel}.min_rowcount 不能大于 max_rowcount")
            if "error_code" in step and step["error_code"] is not None:
                if not isinstance(step["error_code"], str) or not step["error_code"].strip():
                    raise RegistryError(f"{slabel}.error_code 必须是非空字符串")
                s_entry["error_code"] = step["error_code"].strip()
            if "message" in step and step["message"] is not None:
                if not isinstance(step["message"], str) or not step["message"].strip():
                    raise RegistryError(f"{slabel}.message 必须是非空字符串")
                s_entry["message"] = step["message"].strip()
            norm_steps.append(s_entry)

        allowed_tables = spec.get("allowed_write_tables")
        norm_allowed_tables: list[str] | None = None
        if allowed_tables is not None:
            if not isinstance(allowed_tables, list) or not allowed_tables:
                raise RegistryError(f"{label}.allowed_write_tables 必须是非空表名列表")
            norm_allowed_tables = []
            for tname in allowed_tables:
                if not isinstance(tname, str) or not tname or "\x00" in tname or tname.casefold().startswith("sqlite_"):
                    raise RegistryError(f"{label}.allowed_write_tables 表名不合法: {tname!r}")
                if tname not in norm_allowed_tables:
                    norm_allowed_tables.append(tname)

        returns_cardinality = spec.get("returns_cardinality", "one")
        if returns_cardinality not in {"one", "optional_one", "many"}:
            raise RegistryError(f"{label}.returns_cardinality 仅支持 one / optional_one / many")
        entry.update(
            {
                "guards": norm_guards,
                "preconditions": norm_pre,
                "steps": norm_steps,
                "supports_dry_run": supports_dry_run,
            }
        )
        if norm_allowed_tables is not None:
            entry["allowed_write_tables"] = norm_allowed_tables
        if "returns_sql" in spec and spec["returns_sql"] is not None:
            ret_sql, used = scan_sql_statement(spec["returns_sql"], label=f"{label}.returns_sql")
            unknown_binds = used - available_binds
            if unknown_binds:
                raise RegistryError(f"{label}.returns_sql 引用了未声明参数: {sorted(unknown_binds)}")
            entry["returns_sql"] = ret_sql
            entry["returns_cardinality"] = returns_cardinality

        normalized[op_name] = entry
    return normalized


def _explain_check(
    conn: sqlite3.Connection,
    sql: str,
    *,
    authorizer,
    label: str,
) -> None:
    _, used = scan_sql_statement(sql, label=label)
    bindings = {name: None for name in used}
    conn.set_authorizer(authorizer)
    try:
        conn.execute(f"EXPLAIN {sql}", bindings).fetchall()
    except sqlite3.Error as exc:
        raise RegistryError(f"{label} SQL 静态检查失败: {exc}") from exc


def verify_declarative_sql_against_db(
    database: dict[str, Any],
    operations: dict[str, dict[str, Any]],
    template: Path,
) -> None:
    """Offline ``EXPLAIN`` check of all declared invariants & operation SQL against schema."""
    invariants = database.get("invariants") or []
    if not invariants and not operations:
        return

    if database.get("seed_sql"):
        seed_path = template / safe_world_rel(database["seed_sql"], "world.database.seed_sql")
        script = seed_path.read_text(encoding="utf-8")
        conn = sqlite3.connect(":memory:", isolation_level=None)
        try:
            conn.set_authorizer(_seed_authorizer)
            conn.executescript(script)
            if conn.in_transaction:
                raise RegistryError("world.database.seed_sql 存在未提交事务")
            _run_explain_suite(conn, invariants, operations)
        except sqlite3.Error as exc:
            raise RegistryError(f"无法使用 seed_sql 校验声明式操作: {exc}") from exc
        finally:
            conn.close()
    else:
        db_path = (template / safe_world_rel(database["db"], "world.database.db")).resolve()
        try:
            conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error as exc:
            raise RegistryError(f"无法以只读方式打开数据库进行校验: {exc}") from exc
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.execute("PRAGMA query_only = ON")
            _run_explain_suite(conn, invariants, operations)
        finally:
            conn.close()


def _run_explain_suite(
    conn: sqlite3.Connection,
    invariants: list[dict[str, Any]],
    operations: dict[str, dict[str, Any]],
) -> None:
    for inv in invariants:
        _explain_check(
            conn,
            inv["assert_sql"],
            authorizer=readonly_sql_authorizer,
            label=f"world.database.invariants.{inv['id']}",
        )
    for op_name, spec in operations.items():
        if spec["kind"] == "read":
            _explain_check(
                conn,
                spec["sql"],
                authorizer=readonly_sql_authorizer,
                label=f"world.operations.{op_name}.sql",
            )
            continue
        for idx, guard in enumerate(spec.get("guards") or []):
            table = guard["table"]
            cols = list(guard["key"].keys())
            sql = f"SELECT 1 FROM main.{quote_ident(table)} WHERE {equals_clause(cols)}"
            conn.set_authorizer(readonly_sql_authorizer)
            try:
                conn.execute(f"EXPLAIN {sql}", [None] * len(cols)).fetchall()
            except sqlite3.Error as exc:
                raise RegistryError(
                    f"world.operations.{op_name}.guards[{idx}] 表或主键列不存在 ({table}): {exc}"
                ) from exc
        for idx, pre in enumerate(spec.get("preconditions") or []):
            _explain_check(
                conn,
                pre["assert_sql"],
                authorizer=readonly_sql_authorizer,
                label=f"world.operations.{op_name}.preconditions[{idx}]",
            )
        write_auth = make_write_sql_authorizer(spec.get("allowed_write_tables"))
        for idx, step in enumerate(spec.get("steps") or []):
            _explain_check(
                conn,
                step["sql"],
                authorizer=write_auth,
                label=f"world.operations.{op_name}.steps[{idx}]",
            )
        if spec.get("returns_sql"):
            _explain_check(
                conn,
                spec["returns_sql"],
                authorizer=readonly_sql_authorizer,
                label=f"world.operations.{op_name}.returns_sql",
            )


class DeclarativeOpProvider:
    """Provider executing validated no-code ``world.operations`` against a ``SqliteStore``."""

    name: str = "ops"
    namespace: str | None = None
    concurrency: Literal["serialized", "concurrent"] = "serialized"
    read_only: bool = False

    def __init__(self, store: SqliteStore, operations: dict[str, dict[str, Any]]) -> None:
        self.store = store
        self.operations = deepcopy(operations)
        self._regex_cache: dict[tuple[str, str], re.Pattern[str]] = {}
        for op_name, spec in self.operations.items():
            for pname, pspec in (spec.get("params") or {}).items():
                if "regex" in pspec:
                    self._regex_cache[(op_name, pname)] = re.compile(pspec["regex"])

    @property
    def op_names(self) -> frozenset[str]:
        return frozenset(self.operations.keys())

    def initialize(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _visible_ops(self, actor: dict[str, Any] | None) -> list[str]:
        if actor is None:
            return sorted(
                name
                for name, spec in self.operations.items()
                if spec.get("allowed_by") != ["system"]
            )
        return sorted(
            name
            for name, spec in self.operations.items()
            if authorize_actor(spec.get("allowed_by"), actor, default_allow=True)
        )

    def prompt_summary(self, actor: dict[str, Any] | None = None) -> str:
        visible = self._visible_ops(actor)
        return "可用声明式操作: " + ", ".join(visible) if visible else ""

    def help(self, actor: dict[str, Any]) -> dict[str, Any] | None:
        visible = self._visible_ops(actor)
        if not visible:
            return None
        ops_info: dict[str, Any] = {}
        for op_name in visible:
            spec = self.operations[op_name]
            item: dict[str, Any] = {
                "kind": spec["kind"],
                "description": spec.get("description", ""),
                "params": deepcopy(spec.get("params") or {}),
            }
            if spec.get("supports_dry_run"):
                item["supports_dry_run"] = True
            ops_info[op_name] = item
        return fit_world_response({"type": "declarative", "ops": ops_info})

    def _validate_and_bind(
        self,
        op_name: str,
        spec: dict[str, Any],
        raw_params: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        param_specs = spec.get("params") or {}
        allowed_input = set(param_specs)
        if spec.get("supports_dry_run"):
            allowed_input.add("dry_run")
        unknown = set(raw_params) - allowed_input
        if unknown:
            raise WorldError("BAD_REQUEST", f"操作 {op_name} 存在未知参数: {sorted(unknown)}")

        dry_run = False
        if spec.get("supports_dry_run") and "dry_run" in raw_params:
            dr = raw_params["dry_run"]
            if not isinstance(dr, bool):
                raise WorldError("VALIDATION_ERROR", "dry_run 必须是布尔值")
            dry_run = dr

        validated_raw: dict[str, Any] = {}
        sql_bindings: dict[str, Any] = {}
        for pname, pspec in param_specs.items():
            if pname in raw_params:
                raw_val = raw_params[pname]
            elif "default" in pspec:
                raw_val = deepcopy(pspec["default"])
            elif pspec.get("required"):
                raise WorldError("VALIDATION_ERROR", f"操作 {op_name} 缺少必填参数 '{pname}'")
            else:
                raw_val = None
            compiled = self._regex_cache.get((op_name, pname))
            try:
                coerced = _coerce_param_value(
                    pname,
                    raw_val,
                    pspec,
                    compiled_regex=compiled,
                    error_cls=ValueError,
                )
            except ValueError as exc:
                raise WorldError("VALIDATION_ERROR", str(exc)) from exc
            validated_raw[pname] = coerced
            if pspec["type"] == "json" and coerced is not None:
                sql_bindings[pname] = json.dumps(coerced, ensure_ascii=False)
            else:
                sql_bindings[pname] = coerced
        return validated_raw, sql_bindings, dry_run

    @staticmethod
    def _builtin_bindings(actor: dict[str, Any]) -> dict[str, Any]:
        is_sys = bool(actor.get("is_system"))
        actor_name = str(actor.get("name") or ("system" if is_sys else "unknown"))
        uid = uuid4().hex
        return {
            "_actor_name": actor_name,
            "_actor_id": actor.get("agent_id"),
            "_actor_groups_json": json.dumps(list(actor.get("group_names") or []), ensure_ascii=False),
            "_actor_is_system": 1 if is_sys else 0,
            "_now_iso": _now_iso(),
            "_uuid": uid,
            "_uuid12": uid[:12],
        }

    def execute(
        self,
        actor: dict[str, Any],
        op: str,
        params: dict[str, Any],
        *,
        read_only_check: bool = False,
    ) -> OpResult:
        spec = self.operations.get(op)
        if spec is None:
            raise WorldError("UNKNOWN_OP", f"未知声明式操作: {op}")
        if not authorize_actor(spec.get("allowed_by"), actor, default_allow=True):
            raise WorldError("FORBIDDEN", f"当前角色无权调用 {op}")
        if read_only_check and spec["kind"] == "write":
            raise WorldError("FORBIDDEN", "只读世界检查不能执行写操作")

        validated_raw, sql_bindings, dry_run = self._validate_and_bind(op, spec, params)
        sql_bindings.update(self._builtin_bindings(actor))

        try:
            if spec["kind"] == "read":
                return self._exec_read(op, spec, validated_raw, sql_bindings)
            return self._exec_write(op, spec, validated_raw, sql_bindings, dry_run=dry_run)
        except sqlite3.IntegrityError as exc:
            raise WorldError("CONSTRAINT", f"数据库约束拒绝了操作 {op}: {exc}") from exc
        except sqlite3.Error as exc:
            if is_sqlite_auth_error(exc):
                raise WorldError("FORBIDDEN", f"操作 {op} 触发了未授权的 SQL 动作") from exc
            raise WorldError("DB_ERROR", f"数据库执行失败 ({op}): {exc}") from exc

    def _exec_read(
        self,
        op_name: str,
        spec: dict[str, Any],
        validated_raw: dict[str, Any],
        sql_bindings: dict[str, Any],
    ) -> OpResult:
        cardinality = spec["cardinality"]
        max_rows = spec["max_rows"]
        tk_template = spec.get("target_key_template")
        target_keys: list[str] = []

        for tmpl in spec.get("target_keys") or []:
            rendered = _render_template(tmpl, validated_raw)
            if rendered and rendered not in target_keys:
                target_keys.append(rendered)

        with self.store.read_tx() as conn:
            conn.set_authorizer(readonly_sql_authorizer)
            cur = conn.execute(spec["sql"], sql_bindings)
            if cardinality in {"one", "optional_one"}:
                row = cur.fetchone()
                if row is None:
                    if cardinality == "one":
                        raise WorldError("NOT_FOUND", spec.get("not_found_message") or f"{op_name} 未找到匹配记录")
                    data = {"row": None, "matched": False}
                else:
                    row_dict = sql_row_to_json(row)
                    if tk_template and len(target_keys) < MAX_READ_TARGET_KEYS:
                        rendered = _render_template(tk_template, {**validated_raw, **row_dict})
                        if rendered and rendered not in target_keys:
                            target_keys.append(rendered)
                    data = {"row": row_dict, "matched": True}
            else:
                rows: list[dict[str, Any]] = []
                size = 0
                truncated = False
                for record in cur:
                    if len(rows) >= max_rows:
                        truncated = True
                        break
                    row_dict = sql_row_to_json(record)
                    size += len(json.dumps(row_dict, ensure_ascii=False).encode("utf-8")) + 2
                    if size > TOOL_MESSAGE_LIMIT:
                        raise WorldError("RESULT_TOO_LARGE", "Narrow query filters or reduce max_rows")
                    rows.append(row_dict)
                    if tk_template and len(target_keys) < MAX_READ_TARGET_KEYS:
                        rendered = _render_template(tk_template, {**validated_raw, **row_dict})
                        if rendered and rendered not in target_keys:
                            target_keys.append(rendered)
                data = {"rows": rows, "count": len(rows), "matched": bool(rows), "truncated": truncated}

        return OpResult(data=fit_world_response(data), mutated=False, target_keys=target_keys)

    def _exec_write(
        self,
        op_name: str,
        spec: dict[str, Any],
        validated_raw: dict[str, Any],
        sql_bindings: dict[str, Any],
        *,
        dry_run: bool,
    ) -> OpResult:
        target_keys: list[str] = []
        guard_revs: dict[str, int] = {}
        allowed_write_tables = set(spec["allowed_write_tables"]) if spec.get("allowed_write_tables") else None
        write_auth = make_write_sql_authorizer(allowed_write_tables)

        with self.store.write_tx(dry_run=dry_run) as conn:
            for guard in spec.get("guards") or []:
                alias = guard["alias"]
                table = guard["table"]
                resolved_key = {
                    col: (validated_raw[expr[1:]] if isinstance(expr, str) and expr.startswith(":") else expr)
                    for col, expr in guard["key"].items()
                }
                rev_expr = guard.get("expected_rev")
                resolved_expected = validated_raw[rev_expr[1:]] if rev_expr else None
                resolved_tk = (
                    _render_template(guard["target_key"], validated_raw)
                    if guard.get("target_key")
                    else format_target_key(table, resolved_key)
                )
                row, next_rev = self.store.guard_write(
                    conn,
                    table,
                    resolved_key,
                    resolved_expected,
                    target_key=resolved_tk,
                )
                ver_col = self.store.concurrency_of(table).get("version_column")
                current_rev = int(row[ver_col]) if ver_col and row[ver_col] is not None else None
                sql_bindings[f"_guard_{alias}_current_rev"] = current_rev
                sql_bindings[f"_guard_{alias}_next_rev"] = next_rev
                if next_rev is not None:
                    guard_revs[alias] = next_rev
                if resolved_tk and resolved_tk not in target_keys:
                    target_keys.append(resolved_tk)

            preconditions = spec.get("preconditions") or []
            if preconditions:
                conn.set_authorizer(readonly_sql_authorizer)
                for pre in preconditions:
                    res_row = conn.execute(pre["assert_sql"], sql_bindings).fetchone()
                    if res_row is None or len(res_row) < 1 or not bool(res_row[0]):
                        raise WorldError(pre["error_code"], pre["message"])

            conn.set_authorizer(write_auth)
            before_changes = conn.total_changes
            for step in spec.get("steps") or []:
                cur = conn.execute(step["sql"], sql_bindings)
                rc = cur.rowcount
                expect = step.get("expect_rowcount")
                if expect is not None and rc != expect:
                    raise WorldError(
                        step.get("error_code") or "PRECONDITION_FAILED",
                        step.get("message") or f"{op_name} 步骤影响行数不匹配: 期望 {expect}，实际 {rc}",
                    )
                min_rc = step.get("min_rowcount")
                if min_rc is not None and rc < min_rc:
                    raise WorldError(
                        step.get("error_code") or "PRECONDITION_FAILED",
                        step.get("message") or f"{op_name} 步骤影响行数过少: 至少 {min_rc}，实际 {rc}",
                    )
                max_rc = step.get("max_rowcount")
                if max_rc is not None and rc > max_rc:
                    raise WorldError(
                        step.get("error_code") or "PRECONDITION_FAILED",
                        step.get("message") or f"{op_name} 步骤影响行数过多: 至多 {max_rc}，实际 {rc}",
                    )
            total_changed = conn.total_changes - before_changes

            if spec.get("returns_sql"):
                conn.set_authorizer(readonly_sql_authorizer)
                cur = conn.execute(spec["returns_sql"], sql_bindings)
                rcard = spec["returns_cardinality"]
                if rcard == "one":
                    rrow = cur.fetchone()
                    if rrow is None:
                        raise WorldError("NOT_FOUND", f"{op_name} 返回查询未命中结果")
                    data = sql_row_to_json(rrow)
                elif rcard == "optional_one":
                    rrow = cur.fetchone()
                    data = {"row": sql_row_to_json(rrow) if rrow else None, "matched": bool(rrow)}
                else:
                    rows = [sql_row_to_json(r) for r in cur.fetchmany(200)]
                    data = {"rows": rows, "count": len(rows)}
            else:
                data = {"ok": True, "changes": total_changed}

            if guard_revs and "revisions" not in data:
                data["revisions"] = guard_revs
            if dry_run:
                data["dry_run"] = True
                data["would_succeed"] = True
            fit_world_response(data)

        for tmpl in spec.get("target_keys") or []:
            rendered = _render_template(tmpl, validated_raw)
            if rendered and rendered not in target_keys:
                target_keys.append(rendered)

        return OpResult(data=data, mutated=(not dry_run), target_keys=target_keys)
