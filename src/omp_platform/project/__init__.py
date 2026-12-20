"""Project directory lifecycle, geometry promotion, safe checkpoint cleanup, and ArtifactView."""
from .artifact_view import ArtifactView
from .cleanup import CleanupError, cleanup_run
from .manager import (
    ProjectError,
    init_project,
    init_project_run,
    promote_geometry,
    rebuild_runs_index,
    register_input_file,
    validate_project_slug,
    verify_inputs_integrity,
)

__all__ = [
    "ArtifactView",
    "CleanupError",
    "ProjectError",
    "cleanup_run",
    "init_project",
    "init_project_run",
    "promote_geometry",
    "rebuild_runs_index",
    "register_input_file",
    "validate_project_slug",
    "verify_inputs_integrity",
]
