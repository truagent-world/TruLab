"""Unified service-resource world package."""
from __future__ import annotations

from maslab.protocol.errors import WorldError
from maslab.world.concurrency import ConcurrencyTracker, extract_conflict_keys
from maslab.world.store import (
    INVARIANT_ID_RE,
    MAX_WORLD_JSON_BYTES,
    STRICT_ALLOWED_IMPORTS,
    WORLD_DIR,
    SqliteStore,
    TableInfo,
    authorize_actor,
    format_target_key,
    list_user_tables,
    load_world_json,
    make_write_sql_authorizer,
    readonly_sql_authorizer,
    scan_sql_statement,
)
from maslab.world.l1.database import GenericDbProvider, verify_l1_database_schema
from maslab.world.l1.documents import (
    DocumentProvider,
    DocumentStore,
    discover_convention_documents,
    validate_documents_config,
)
from maslab.world.l1.workspaces import (
    WorkspaceProvider,
    WorkspaceStore,
    projection_specs,
    stage_workspaces,
    validate_workspaces_config,
)
from maslab.world.l1.mounts import (
    ReadOnlyMcpMount,
    ReadOnlyWebMount,
    build_mount,
    validate_mounts_config,
    validate_url_target,
)
from maslab.world.l2.facades import DocsFacade, ReadContext, TxContext, WorkspacesFacade
from maslab.world.l2.handler import WorldHandler, action, guard, invariant, query
from maslab.world.l2.provider import CustomHandlerProvider
from maslab.world.l2.types import (
    Actor,
    OpResult,
    WorldProvider,
    fit_world_response,
)
from maslab.world.gateway import (
    ALLOWED_WORLD_KEYS,
    WorldGateway,
    stage_world,
    validate_world_config,
)
from maslab.world.tooling.introspect import inspect_database
from maslab.world.tooling.scaffold import build_context_block, generate_handler_scaffold
from maslab.world.tooling.validator import validate_handler_file

__all__ = [
    "WORLD_DIR",
    "MAX_WORLD_JSON_BYTES",
    "INVARIANT_ID_RE",
    "ALLOWED_WORLD_KEYS",
    "WorldError",
    "SqliteStore",
    "TableInfo",
    "authorize_actor",
    "format_target_key",
    "load_world_json",
    "scan_sql_statement",
    "readonly_sql_authorizer",
    "make_write_sql_authorizer",
    "list_user_tables",
    "inspect_database",
    "ConcurrencyTracker",
    "extract_conflict_keys",
    "OpResult",
    "WorldProvider",
    "CustomHandlerProvider",
    "fit_world_response",
    "Actor",
    "DocsFacade",
    "WorkspacesFacade",
    "ReadContext",
    "TxContext",
    "WorldHandler",
    "action",
    "guard",
    "invariant",
    "query",
    "GenericDbProvider",
    "verify_l1_database_schema",
    "DocumentStore",
    "DocumentProvider",
    "validate_documents_config",
    "discover_convention_documents",
    "WorkspaceStore",
    "WorkspaceProvider",
    "validate_workspaces_config",
    "stage_workspaces",
    "projection_specs",
    "ReadOnlyWebMount",
    "ReadOnlyMcpMount",
    "validate_mounts_config",
    "validate_url_target",
    "build_mount",
    "validate_world_config",
    "stage_world",
    "WorldGateway",
    "STRICT_ALLOWED_IMPORTS",
    "validate_handler_file",
    "build_context_block",
    "generate_handler_scaffold",
]
