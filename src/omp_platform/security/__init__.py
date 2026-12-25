"""Path confinement, subprocess environment sanitization, AST validation, and OOB approval auth."""
from .oob_auth import OobAuthError, compute_approval_hmac, verify_oob_approval
from .paths import (
    PathSecurityError,
    atomic_copy_file,
    atomic_write_json,
    atomic_write_text,
    resolve_confined_path,
    stage_verified_input,
)
from .subprocess_runner import AstSecurityError, build_minimal_env, validate_ast_snippet, validate_cad_script

__all__ = [
    "AstSecurityError",
    "OobAuthError",
    "PathSecurityError",
    "atomic_copy_file",
    "atomic_write_json",
    "atomic_write_text",
    "build_minimal_env",
    "compute_approval_hmac",
    "resolve_confined_path",
    "stage_verified_input",
    "validate_ast_snippet",
    "validate_cad_script",
    "verify_oob_approval",
]
