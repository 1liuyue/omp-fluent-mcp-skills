"""Probe the live-session half of ansys-fluent-visualization on PyFluent core.

The MCP sandbox refuses third-party imports, so this runs as an owned PyFluent
session instead: the process then has ``session.settings`` (surface definitions),
``session.scheme`` (units) and PyVista in one place, which is exactly what the
offline path cannot provide.

    python scripts/viz_live_probe.py --case c.cas.h5 --data c.dat.h5 \
        --viz-path <unpacked-viz-source> --out projects/sandbox/runs/viz-live-<date>

Nothing is saved: the session owns the plane surface, the contour and the figure,
and exits without writing a case or data file.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from pathlib import Path

# viz builds a plain pv.Plotter, which has no window to capture unless PyVista
# is told to render off-screen. Set before pyvista is imported anywhere.
os.environ.setdefault("PYVISTA_OFF_SCREEN", "true")

ROOT = Path(__file__).resolve().parents[1]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory() -> dict:
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return {
        "ram_total_bytes": status.ullTotalPhys,
        "ram_available_bytes": status.ullAvailPhys,
        "commit_limit_bytes": status.ullTotalPageFile,
        "commit_available_bytes": status.ullAvailPageFile,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--viz-path", required=True, help="directory holding the unpacked viz source tree")
    parser.add_argument("--out", required=True)
    parser.add_argument("--min-commit-bytes", type=int, default=4 * 1024**3)
    parser.add_argument("--field", default="pressure")
    parser.add_argument("--plane-axis", default="zx", choices=["xy", "yz", "zx"])
    parser.add_argument("--plane-offset", type=float, default=None)
    args = parser.parse_args(argv)

    out = Path(args.out).expanduser().resolve()
    for name in ("logs", "raw", "figures"):
        (out / name).mkdir(parents=True, exist_ok=True)
    case = Path(args.case).expanduser().resolve()
    data = Path(args.data).expanduser().resolve()
    viz_path = Path(args.viz_path).expanduser().resolve()

    before = memory()
    if before["commit_available_bytes"] < args.min_commit_bytes:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reason": "commit headroom below the predeclared floor",
                    "commit_available_bytes": before["commit_available_bytes"],
                    "floor": args.min_commit_bytes,
                },
                indent=2,
            )
        )
        return 3

    sys.path.insert(0, str(ROOT / "scripts"))
    import pyfluent_legacy_shim

    shim = pyfluent_legacy_shim.install()

    import ansys.fluent.core as pyfluent

    receipt = {
        "probe": f"live viz on core {getattr(pyfluent, '__version__', 'unknown')}",
        "shim": shim,
        "memory_before": before,
        "status": "error",
    }
    session = None
    started = time.time()
    try:
        session = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v242,
            dimension=3,
            precision="double",
            processor_count=1,
            ui_mode="no_gui",
            cwd=str(out),
            start_transcript=True,
        )
        try:
            version = str(session.get_fluent_version())
        except Exception:  # version helpers differ across client releases
            version = "unknown"
        receipt["solver"] = {
            "version": version,
            "scheme_version": str(session.scheme.version),
            "has_settings": hasattr(session, "settings"),
        }
        session.settings.file.read_case(file_name=str(case))
        session.settings.file.read_data(file_name=str(data))

        surfaces_before = sorted(session.fields.field_data.surfaces())
        receipt["surfaces_before"] = surfaces_before

        offset = args.plane_offset
        if offset is None:
            receipt["wall_surface_meta"] = session.fields.field_data.surfaces().get("wall", {})
            offset = 85.0

        sys.path.insert(0, str(viz_path))
        import ansys.fluent.visualization as viz

        receipt["viz_version"] = getattr(viz, "__version__", "unknown")
        receipt["viz_file"] = getattr(viz, "__file__", None)

        viz.config.interactive = False

        if args.plane_axis == "xy":
            plane = viz.PlaneSurface.create_xy_plane(solver=session, z=offset)
        elif args.plane_axis == "yz":
            plane = viz.PlaneSurface.create_yz_plane(solver=session, x=offset)
        else:
            plane = viz.PlaneSurface.create_zx_plane(solver=session, y=offset)
        receipt["plane"] = {"axis": args.plane_axis, "offset": offset}

        plane_name = plane._name
        receipt["plane_name"] = plane_name

        contours = session.fields.field_data.scalar_fields()
        field = args.field if args.field in contours else sorted(contours)[0]
        contour = viz.Contour(field=field, surfaces=[plane_name], solver=session)
        try:
            # Same call the renderer makes: proves the Scheme units branch on a
            # live session, which the offline path cannot reach.
            receipt["field_unit"] = contour._obj._api_helper.get_field_unit(field)
        except Exception as exc:  # noqa: BLE001 - recorded, not hidden
            receipt["field_unit"] = f"{type(exc).__name__}: {exc}"

        # viz creates the surface on the server inside _pre_display and deletes it
        # in _post_display, so "the surface existed" is proven by the data that
        # comes back for it, not by a later listing.
        field_data = contour.get_field_data()
        summary = []
        for name, item in field_data.items():
            values = getattr(item, field, None)
            summary.append(
                {
                    "surface": name,
                    "vertices": int(getattr(item.vertices, "size", 0)),
                    "connectivity": int(getattr(item.connectivity, "size", 0)),
                    "value_count": 0 if values is None else int(values.size),
                    "min": None if values is None else float(values.min()),
                    "max": None if values is None else float(values.max()),
                }
            )
        receipt["extracted"] = summary
        receipt["surface_created_on_server"] = any(row["value_count"] for row in summary)
        if not receipt["surface_created_on_server"]:
            raise RuntimeError(f"no contour data came back for the plane surface: {summary}")

        window = viz.GraphicsWindow()
        window.add_graphics(contour, title=f"live contour · {field}")
        plotter = window.renderer
        plotter.view_isometric()
        plotter.reset_camera()
        png = out / "figures" / "live-plane-contour.png"
        plotter.screenshot(str(png))
        pdf = out / "figures" / "live-plane-contour.pdf"
        plotter.save_graphic(str(pdf))
        plotter.close()

        from PIL import Image

        image = Image.open(png).convert("RGB")
        import numpy as np

        pixels = np.asarray(image)
        receipt.update(
            {
                "status": "ok",
                "field": field,
                "surfaces_after": sorted(session.fields.field_data.surfaces()),
                "units_path": "graphics_windows_manager -> PostAPIHelper.get_field_unit -> session.scheme",
                "figure": {
                    "png": str(png),
                    "pdf": str(pdf),
                    "bytes": png.stat().st_size,
                    "width": image.width,
                    "height": image.height,
                    "non_white_fraction": float(np.any(pixels < 250, axis=2).mean()),
                },
            }
        )
    except Exception as exc:  # noqa: BLE001 - reported with traceback
        import traceback

        receipt["error"] = f"{type(exc).__name__}: {exc}"
        receipt["traceback"] = traceback.format_exc()
    finally:
        receipt["elapsed_s"] = round(time.time() - started, 1)
        receipt["memory_after"] = memory()
        if session is not None:
            try:
                session.exit()
                receipt["cleanup"] = "session.exit() returned"
            except Exception as exc:  # noqa: BLE001 - cleanup is evidence
                receipt["cleanup"] = f"failed: {type(exc).__name__}: {exc}"
        (out / "raw" / "live-probe.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        print(json.dumps(receipt, indent=2))
    return 0 if receipt["status"] == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
