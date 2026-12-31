"""Fixed, read-only MCP resources. Never resolve a user-supplied URI as a path."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from omp_platform.memory import MemoryError, MemoryStore
from .skills_ext import public_skill_files, resolve_default_skills_root

URIS = ("omp://server/manifest", "omp://schema/case-graph-v4",
        "omp://profile/host-242", "omp://memory/index")


def _digest(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(wire.encode()).hexdigest()


def _profile(server):
    from .handlers_frame import _host_tree
    from .profile import DEFAULT_PROFILE, profile_status

    result = dict(available=False, api_tree_v2=dict(available=False))
    try:
        lock = server._confine(DEFAULT_PROFILE)
        status = profile_status(lock)
        result.update(exists=status["exists"], valid=status["valid"])
        if status["valid"]:
            result.update(available=True, profile_id=status["profile_id"], generated_utc=status["generated_utc"])
            tree = _host_tree(server, status["host_fingerprint"], lock)
            if tree:
                result["api_tree_v2"] = dict(available=True, node_count=len(tree.nodes), service_pack=tree.service_pack)
    except (OSError, ValueError):
        pass
    return result


def read_resource(server, uri, skills_root=None):
    if uri == URIS[0]:
        tools = sorted(server.list_tools(), key=lambda item: item["name"])
        root = Path(skills_root) if skills_root is not None else resolve_default_skills_root()
        files = public_skill_files(root) if root and root.is_dir() else {}
        return dict(server="omp-fluent", tool_count=len(tools), tools=[t["name"] for t in tools],
                    tool_surface_sha256=_digest(tools),
                    capabilities=dict(resources=True, image_content=True, skills_extension=bool(files)),
                    skills_digest=_digest({k: hashlib.sha256(v).hexdigest() for k, v in files.items()}))
    if uri == URIS[1]:
        from omp_platform.ir import CaseGraphSpec
        return CaseGraphSpec.model_json_schema()
    if uri == URIS[2]:
        return _profile(server)
    if uri == URIS[3]:
        try:
            root = server._confine(server.memory_root, must_exist=True)
            cards = MemoryStore(root).build_l0_index()
            keys = ("id", "title", "kind", "layer", "stage")
            return dict(available=True, cards=[{k: card[k] for k in keys} for card in cards])
        except (OSError, ValueError, MemoryError):
            return dict(available=False, cards=[])
    raise ValueError("unknown_resource")
