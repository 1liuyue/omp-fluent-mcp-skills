"""Pitot traverse sampling geometry and the Measurement Fig. 12 scheme set.

Shared by ``cff_slice_batch`` (error table) and ``suite_runner`` (fig05 layout panels) so
one scheme table and one equal-area formula govern both the measured error and the drawn
sampling points.
"""
from __future__ import annotations

import math

# (title, key, ((angle_deg, n_rings, full_diameter), ...), is_cross)
PITOT_SCHEMES: tuple[tuple[str, str, tuple[tuple[float, int, bool], ...], bool], ...] = (
    ("0° single-radius (4-pt)", "r0", ((0.0, 4, False),), False),
    ("90° single-radius (4-pt)", "r90", ((90.0, 4, False),), False),
    ("180° single-radius (4-pt)", "r180", ((180.0, 4, False),), False),
    ("270° single-radius (4-pt)", "r270", ((270.0, 4, False),), False),
    ("Primary 0°–180° (8-pt)", "p0", ((0.0, 4, True),), False),
    ("Secondary 90°–270° (8-pt)", "p90", ((90.0, 4, True),), False),
    ("8-pt cross (0°/90°)", "c8", ((0.0, 2, True), (90.0, 2, True)), True),
    ("16-pt cross (0°/90°)", "c16", ((0.0, 4, True), (90.0, 4, True)), True),
)


def equal_area_points_2d(
    cx: float,
    cy: float,
    r: float,
    angle_deg: float,
    n_rings: int = 4,
    *,
    full_diameter: bool = True,
) -> list[list[float]]:
    """Place one equal-area sample per radius along a diameter through (cx, cy)."""
    ang = math.radians(angle_deg)
    dx, dy = math.cos(ang), math.sin(ang)
    radii = [r * math.sqrt((2 * k - 1) / (2 * n_rings)) for k in range(1, n_rings + 1)]
    pts: list[list[float]] = []
    if full_diameter:
        for rv in reversed(radii):
            pts.append([round(cx - rv * dx, 4), round(cy - rv * dy, 4)])
    for rv in radii:
        pts.append([round(cx + rv * dx, 4), round(cy + rv * dy, 4)])
    return pts


def sample_points_for_scheme(
    cx: float,
    cy: float,
    radius: float,
    scheme: tuple[tuple[float, int, bool], ...],
) -> list[list[float]]:
    """Concatenate the sampling points of every diameter declared by one scheme."""
    pts: list[list[float]] = []
    for angle_deg, n_rings, full_diameter in scheme:
        pts.extend(
            equal_area_points_2d(
                cx, cy, radius, angle_deg, n_rings=n_rings, full_diameter=full_diameter
            )
        )
    return pts
