"""L1 world resources: database, documents, workspaces, and read-only mounts."""
from __future__ import annotations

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

__all__ = [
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
    "build_mount",
    "validate_mounts_config",
    "validate_url_target",
]
