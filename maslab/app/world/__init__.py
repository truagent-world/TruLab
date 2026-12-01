"""Unified service-resource world subpackage."""
from __future__ import annotations

from maslab.app.world.concurrency import ConcurrencyTracker, extract_conflict_keys
from maslab.app.world.gateway import (
    ALLOWED_WORLD_KEYS,
    WorldGateway,
    stage_world,
    validate_world_config,
)
from maslab.app.world.generic_db import GenericDbProvider
from maslab.app.world.mounts import (
    ReadOnlyMcpMount,
    ReadOnlyWebMount,
    build_mount,
    validate_mounts_config,
    validate_url_target,
)
from maslab.app.world.ops import (
    DeclarativeOpProvider,
    validate_invariants_config,
    validate_operations_config,
    verify_declarative_sql_against_db,
)
from maslab.app.world.provider import (
    CustomHandlerProvider,
    OpResult,
    WorldProvider,
    fit_world_response,
    normalize_handler_result,
)
from maslab.app.world.store import (
    WORLD_DIR,
    SqliteStore,
    TableInfo,
    authorize_actor,
    format_target_key,
    make_write_sql_authorizer,
    readonly_sql_authorizer,
    scan_sql_statement,
)
from maslab.protocol.errors import WorldError

__all__ = [
    "WORLD_DIR",
    "ALLOWED_WORLD_KEYS",
    "WorldError",
    "SqliteStore",
    "TableInfo",
    "authorize_actor",
    "format_target_key",
    "scan_sql_statement",
    "readonly_sql_authorizer",
    "make_write_sql_authorizer",
    "ConcurrencyTracker",
    "extract_conflict_keys",
    "OpResult",
    "WorldProvider",
    "CustomHandlerProvider",
    "fit_world_response",
    "normalize_handler_result",
    "GenericDbProvider",
    "DeclarativeOpProvider",
    "validate_invariants_config",
    "validate_operations_config",
    "verify_declarative_sql_against_db",
    "ReadOnlyWebMount",
    "ReadOnlyMcpMount",
    "validate_mounts_config",
    "validate_url_target",
    "build_mount",
    "validate_world_config",
    "stage_world",
    "WorldGateway",
]
