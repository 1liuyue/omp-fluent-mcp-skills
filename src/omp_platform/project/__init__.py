"""Project directory lifecycle, geometry promotion, safe checkpoint cleanup, and ArtifactView."""
from .artifact_view import ArtifactView
from .cleanup import CleanupError, cleanup_run
from .manager import (
    ProjectError,
    check_project,
    compute_required_actions,
    init_project,
    init_project_run,
    prepare_continuation_run,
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
    "check_project",
    "cleanup_run",
    "compute_required_actions",
    "init_project",
    "init_project_run",
    "prepare_continuation_run",
    "promote_geometry",
    "rebuild_runs_index",
    "register_input_file",
    "validate_project_slug",
    "verify_inputs_integrity",
]
