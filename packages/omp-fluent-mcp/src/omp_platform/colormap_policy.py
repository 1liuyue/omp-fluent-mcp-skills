"""Single source of truth for banned publication colormaps.

The offline MCP figure pipeline (``figure_pipeline``), the adversarial vision
critic, and the host-side renderers (``omp_platform.render._viz_common``) all import this
module, so a colour-policy change lands in exactly one place.

Standard library only: the vision critic must stay importable without
matplotlib so MCP figure audits remain zero-license and offline.
"""
from __future__ import annotations

from typing import Any

#: Families that are not perceptually uniform (or are Fluent's own rainbow map).
BANNED_CMAPS = frozenset(
    {
        "jet",
        "rainbow",
        "hsv",
        "gist_rainbow",
        "fluent",
        "fluent_rainbow",
        "turbo",
    }
)

#: Replacements used by the autofix: diverging for signed/zero-centred fields.
REPLACEMENT_SEQUENTIAL = "viridis"
REPLACEMENT_SIGNED = "RdBu_r"

_REJECT_MESSAGE = (
    "colormap {name!r} is banned for publication figures; "
    "rainbow/jet/turbo maps, including fluent and fluent_rainbow, are not allowed. "
    "Use viridis, cividis, plasma[0.05:0.84], or cmc.*"
)


def cmap_base_name(name: Any) -> str:
    """Return the colormap family, ignoring a ``[slice]`` and a reversed ``_r`` suffix."""
    if not isinstance(name, str):
        return ""
    base = name.strip().split("[", 1)[0].strip().lower()
    if base.endswith("_r") and len(base) > 2:
        base = base[:-2]
    return base


def is_banned(name: Any) -> bool:
    """True when ``name`` resolves to a banned colormap family."""
    base = cmap_base_name(name)
    return bool(base) and base in BANNED_CMAPS


def reject_banned_cmap(name: Any) -> None:
    """Raise ``ValueError`` for a banned colormap; the composer/worker hard gate."""
    if is_banned(name):
        raise ValueError(_REJECT_MESSAGE.format(name=name))


def replacement_for(owner: Any) -> str:
    """Replacement for a banned map: diverging when its owner is zero-centred."""
    if isinstance(owner, dict) and owner.get("center_zero"):
        return REPLACEMENT_SIGNED
    return REPLACEMENT_SEQUENTIAL


def sanitize_cmap_fields(
    node: Any,
    *,
    path: str = "",
    log: list[str] | None = None,
) -> Any:
    """Replace every banned ``cmap`` value inside a figure recipe, in place.

    Walks the whole document instead of named schema positions: the composer
    reads colormaps from layers, colorbars, 3D scenes and recipe style, and a
    sanitizer pinned to one of those keys silently does nothing on real recipes.
    """
    if log is None:
        log = []

    if isinstance(node, dict):
        for key, value in list(node.items()):
            child = f"{path}.{key}" if path else str(key)
            if key == "cmap" and is_banned(value):
                replacement = replacement_for(node)
                node["cmap"] = replacement
                log.append(f"{child}: replaced banned colormap {value!r} with {replacement!r}")
            else:
                sanitize_cmap_fields(value, path=child, log=log)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            sanitize_cmap_fields(value, path=f"{path}[{index}]", log=log)
    return node
