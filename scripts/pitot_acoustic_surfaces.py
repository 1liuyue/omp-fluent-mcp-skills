"""Generate Fluent surface coordinates for the thesis ch.4 pitot and ultrasonic schemes.

Two jobs, both reproducible from a case you already have:

1. Derive the measurement geometry from the case itself
   plane y0, bore radius R, and the azimuth of the maximum axial-velocity point.
2. Turn that geometry into concrete surface coordinates
   equal-area pitot points on the main/secondary diameters, and 45-degree
   ultrasonic chord endpoints at Gauss-Jacobi offsets.

Usage
    # 1) geometry from an exported plane (CSV with x_m,y_m,z_m,...,uy_m_s)
    python scripts/pitot_acoustic_surfaces.py --from-plane y40_vertices.csv

    # 2) surfaces from a known geometry
    python scripts/pitot_acoustic_surfaces.py --plane-y 40 --radius 3.9 \
        --main-azimuth 228.944 --out surfaces.csv

    # 3) both at once: derive the azimuth, then emit the surfaces
    python scripts/pitot_acoustic_surfaces.py --from-plane y40_vertices.csv \
        --plane-y 40 --radius 3.9 --out surfaces.csv

The output CSV columns are kind,name,x0,y0,z0,x1,y1,z1,points,group,rho,length_m so
every row maps one-to-one onto a Fluent Point or Line/Rake dialog.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

# Gauss-Jacobi chord positions d/(D/2) and weights, thesis table 4-3.
GJ = {
    1: ([(0.0)], [1.570796]),
    2: ([0.5, -0.5], [0.906899, 0.906899]),
    4: ([0.309017, -0.309017, 0.809017, -0.809017],
        [0.597566, 0.597566, 0.369317, 0.369317]),
}

RAKE_POINTS = 201
INCLINATION_DEG = 45.0


def equal_area_radii(count: int) -> list[float]:
    """Normalised mid-band radii rho for `count` points across one diameter.

    The section is split into `count` equal-area bands; the point in the i-th
    band of a semi-diameter sits at rho = sqrt((2i-1)/count), i = 1..count/2.
    """
    return [math.sqrt((2 * i - 1) / count) for i in range(1, count // 2 + 1)]


def azimuth_of_max(vertices_csv: Path, *, radius: float | None = None) -> dict[str, object]:
    """Return the azimuth of the maximum axial velocity on an exported plane.

    Filter the exported nodes to the bore, use the peak node for the diameter,
    and separately report a robust top-percentile azimuth.  A solver contour
    identifies the region; this exported-node calculation supplies the numbers.
    """
    xs: list[float] = []
    zs: list[float] = []
    us: list[float] = []
    with vertices_csv.open(encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            xs.append(float(row["x_m"]))
            zs.append(float(row["z_m"]))
            us.append(float(row.get("uy_m_s") or row["y-velocity"]))
    if not us:
        raise SystemExit(f"{vertices_csv}: no rows")
    radius_measured = max(math.hypot(x, z) for x, z in zip(xs, zs))
    selected = [i for i in range(len(us)) if math.hypot(xs[i], zs[i]) <= (radius or radius_measured)]
    if not selected:
        raise SystemExit(f"{vertices_csv}: no nodes inside the bore radius")
    best = max(selected, key=lambda i: us[i])
    azimuth = math.degrees(math.atan2(zs[best], xs[best])) % 360.0
    ordered = sorted(selected, key=lambda i: us[i], reverse=True)
    count = max(1, math.ceil(len(ordered) * 0.01))
    hot = ordered[:count]
    mean_x = sum(math.cos(math.atan2(zs[i], xs[i])) for i in hot) / count
    mean_z = sum(math.sin(math.atan2(zs[i], xs[i])) for i in hot) / count
    robust_azimuth = math.degrees(math.atan2(mean_z, mean_x)) % 360.0
    return {
        "samples": len(us),
        "samples_inside_bore": len(selected),
        "bore_radius_from_max_radius_m": round(radius_measured, 6),
        "radius_filter_m": radius,
        "max_uy_m_s": round(us[best], 6),
        "max_at_m": [round(xs[best], 6), round(zs[best], 6)],
        "main_azimuth_deg": round(azimuth, 3),
        "top_1_percent_count": count,
        "top_1_percent_azimuth_deg": round(robust_azimuth, 3),
        "azimuth_definition": "atan2(z, x) in the measurement plane; secondary = main + 90 deg",
        "peak_location_definition": "maximum exported axial-velocity node; not a contour estimate",
    }


def pitot_points(radius: float, plane_y: float, azimuth_deg: float) -> list[dict]:
    """Two diameters through the maximum-velocity path, plus an 8-point cross."""
    rows: list[dict] = []
    main = math.radians(azimuth_deg)
    sec = math.radians((azimuth_deg + 90.0) % 360.0)

    def emit(prefix: str, angle: float, group: str, radii: list[float]) -> None:
        index = 0
        for side in (1.0, -1.0):
            for rho in radii:
                index += 1
                rows.append({
                    "kind": "point",
                    "name": f"{prefix}{index:02d}",
                    "azimuth_deg": f"{math.degrees(angle):.3f}",
                    "offset_m": "",
                    "chord_half_length_m": "",
                    "inclination_deg": "",
                    "x0": f"{side * rho * radius * math.cos(angle):.6f}",
                    "y0": f"{plane_y:.3f}",
                    "z0": f"{side * rho * radius * math.sin(angle):.6f}",
                    "x1": "", "y1": "", "z1": "", "points": "1",
                    "group": group, "rho": f"{rho:.4f}", "length_m": "",
                })

    emit("m", main, "main_path_%.1f" % azimuth_deg, equal_area_radii(8))
    emit("s", sec, "secondary_path_%.1f" % ((azimuth_deg + 90.0) % 360.0), equal_area_radii(8))
    emit("c", main, "cross8_main_4pts", equal_area_radii(4))
    emit("c", sec, "cross8_secondary_4pts", equal_area_radii(4))
    # the cross group shares one name prefix, so renumber it contiguously
    cross = [r for r in rows if r["group"].startswith("cross8")]
    for offset, row in enumerate(cross, start=1):
        row["name"] = f"c{offset:02d}"
    return rows


def chord(radius: float, plane_y: float, azimuth_deg: float, offset: float) -> tuple[list[float], list[float], float]:
    """One inclined chord at perpendicular offset `offset` from the bore axis."""
    half = math.sqrt(max(radius * radius - offset * offset, 0.0))
    tilt = math.tan(math.radians(INCLINATION_DEG))
    rise = half * tilt
    angle = math.radians(azimuth_deg)
    ux, uz = math.cos(angle), math.sin(angle)
    vx, vz = -math.sin(angle), math.cos(angle)
    p0 = [half * ux + offset * vx, plane_y - rise, half * uz + offset * vz]
    p1 = [-half * ux + offset * vx, plane_y + rise, -half * uz + offset * vz]
    length = 2.0 * math.sqrt(half * half + rise * rise)
    return p0, p1, length


def rakes(radius: float, plane_y: float, azimuth_deg: float) -> list[dict]:
    """Single-, dual- and quad-channel families at 0/90/180/270 plus the aligned family."""
    rows: list[dict] = []

    def add(name: str, angle: float, offset: float, group: str) -> None:
        p0, p1, length = chord(radius, plane_y, angle, offset)
        rows.append({
            "kind": "rake", "name": name,
            "azimuth_deg": f"{angle:.3f}",
            "offset_m": f"{offset:.6f}",
            "chord_half_length_m": f"{math.sqrt(max(radius * radius - offset * offset, 0.0)):.6f}",
            "inclination_deg": f"{INCLINATION_DEG:.3f}",
            "x0": f"{p0[0]:.6f}", "y0": f"{p0[1]:.3f}", "z0": f"{p0[2]:.6f}",
            "x1": f"{p1[0]:.6f}", "y1": f"{p1[1]:.3f}", "z1": f"{p1[2]:.6f}",
            "points": str(RAKE_POINTS), "group": group, "rho": "", "length_m": f"{length:.6f}",
        })

    dual_off = round(0.5 * radius, 6)
    gj4_inner = round(math.sin(math.radians(18.0)) * radius, 6)
    gj4_outer = round(math.sin(math.radians(54.0)) * radius, 6)
    for angle in (0, 90, 180, 270):
        add(f"u1_s_{angle:03d}", angle, 0.0, "U1 single")
        for tag, offset in (("a", dual_off), ("b", -dual_off)):
            add(f"u1_d_{angle:03d}_{tag}", angle, offset, "U1 dual")
    for angle in (0, 90):
        for index, offset in enumerate((gj4_inner, -gj4_inner, gj4_outer, -gj4_outer), start=1):
            add(f"u1_q_{angle:03d}_{index}", angle, offset, "U1 quad GJ")
    for angle, tag in ((azimuth_deg, "main"), (((azimuth_deg + 90.0) % 360.0), "secondary")):
        for index, offset in enumerate((gj4_inner, -gj4_inner, gj4_outer, -gj4_outer), start=1):
            add(f"u2_q_{tag}_{index}", angle, offset, "U2 quad GJ aligned")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-plane", type=Path,
                        help="exported plane CSV with x_m,z_m,uy_m_s to derive the main azimuth")
    parser.add_argument("--plane-y", type=float, default=40.0, help="measurement plane y (m)")
    parser.add_argument("--radius", type=float, default=3.9, help="bore radius R (m)")
    parser.add_argument("--main-azimuth", type=float, default=None,
                        help="main-path azimuth in degrees; omit to use --from-plane")
    parser.add_argument("--out", type=Path, help="write the surface CSV here")
    parser.add_argument("--metadata-out", type=Path, help="write geometry and surface definitions as JSON")
    parser.add_argument("--summary", action="store_true", help="print only the geometry and validation summary")
    parser.add_argument("--offset-45", type=float, default=0.0,
                        help="rotate the ultrasonic families away from 0/90/180/270 (degrees)")
    args = parser.parse_args(argv)

    geometry: dict[str, object] = {}
    if args.from_plane:
        geometry = azimuth_of_max(args.from_plane, radius=args.radius)
        if not args.summary:
            print(json.dumps(geometry, indent=2))
    azimuth = args.main_azimuth
    if azimuth is None:
        if "main_azimuth_deg" not in geometry:
            parser.error("give --main-azimuth or --from-plane")
        azimuth = float(geometry["main_azimuth_deg"])

    rows = pitot_points(args.radius, args.plane_y, azimuth)
    rows += rakes(args.radius, args.plane_y, azimuth + args.offset_45)
    metadata = {
        "plane_y_m": args.plane_y,
        "radius_m": args.radius,
        "main_azimuth_deg": azimuth,
        "secondary_azimuth_deg": (azimuth + 90.0) % 360.0,
        "inclination_deg": INCLINATION_DEG,
        "rake_points": RAKE_POINTS,
        "gauss_jacobi": {str(k): {"offset_over_radius": v[0], "weights": v[1]} for k, v in GJ.items()},
        "definitions": {
            "main_path": "diameter through the maximum axial-velocity point on the section",
            "secondary_path": "diameter perpendicular to the main path",
            "pitot": "point = +/- rho*R*(cos(phi), sin(phi)); rho = sqrt((2i-1)/m)",
            "rake": "half = sqrt(R^2 - offset^2); endpoints = (+/-half*u + offset*v, y +/- half*tan(inclination))",
            "report": "Vertex Average of Y Velocity; a uniformly sampled rake is a line-average estimate",
            "labels": "surface names are display labels; compare by coordinates and definition, not labels",
        },
        "geometry": geometry,
        "surfaces": rows,
    }
    if args.metadata_out:
        args.metadata_out.parent.mkdir(parents=True, exist_ok=True)
        args.metadata_out.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {len(rows)} surface definitions to {args.metadata_out}")
    if args.summary:
        print(json.dumps({
            "geometry": geometry,
            "plane_y_m": args.plane_y,
            "radius_m": args.radius,
            "main_azimuth_deg": azimuth,
            "secondary_azimuth_deg": (azimuth + 90.0) % 360.0,
            "surface_count": len(rows),
            "point_count": sum(row["kind"] == "point" for row in rows),
            "rake_count": sum(row["kind"] == "rake" for row in rows),
            "rake_points": RAKE_POINTS,
            "inclination_deg": INCLINATION_DEG,
        }, ensure_ascii=False, indent=2))
        return 0
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(f"wrote {len(rows)} surfaces to {args.out}")
    else:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
