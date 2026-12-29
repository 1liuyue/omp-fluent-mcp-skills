"""Fluent 24.2 runtime contracts. Importing these never starts Fluent."""
from .api_tree import (
    ApiNode, ApiTreeV2, introspect_api_tree_v2, load_api_tree_v2, save_api_tree_v2,
    validate_tier2_against_api_tree,
)
from .quirks import (
    Fluent242QuirkResolver, VersionQuirkPlugin, compute_host_fingerprint, detect_cross_sp_host_change,
)
from .tier2_apply import Tier2Backend, Tier2Error, apply_tier2_with_guards, verify_tier2_cold_reload
from .adapter import Fluent242Adapter
