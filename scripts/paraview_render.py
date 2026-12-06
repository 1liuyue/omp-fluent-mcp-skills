"""Zero-license ParaView (pvpython) publication-grade offline 3D/2D post-processing for Fluent CFF (.cas.h5/.dat.h5).

Usage (run with ParaView's pvpython.exe):
    pvpython.exe scripts/paraview_render.py probe  --case stack.cas.h5
    pvpython.exe scripts/paraview_render.py render --case stack.cas.h5 --out projects/sandbox/runs/paraview-pub-<UTC>

Key practices applied:
- Read-only FluentCFFCaseReader (zero Ansys license).
- Local thin-slab Clip -> Tetrahedralize -> Slice to eliminate VTK polyhedral slice holes without full-mesh memory blowup.
- CellDatatoPointData + InterpolateScalarsBeforeMapping for smooth publication contours (AGENTS.md smoothing rule).
- Flat lighting (Ambient=1, Diffuse=0) on 2D slices for exact color-to-colorbar fidelity.
- Crisp black FeatureEdges boundary outlines + subtle contour isolines + adaptive orthographic framing.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import time

import paraview
import paraview.simple as pvs


def _pv_version() -> str:
    pm = paraview.servermanager.vtkSMProxyManager
    return f"{pm.GetVersionMajor()}.{pm.GetVersionMinor()}.{pm.GetVersionPatch()}"


def _file_meta(path: Path) -> dict:
    if not path.is_file():
        return {"path": str(path), "exists": False}
    st = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "bytes": st.st_size,
        "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _png_info(path: Path) -> dict:
    raw = path.read_bytes()
    width, height = struct.unpack(">II", raw[16:24])
    non_white = None
    try:
        from vtkmodules.vtkIOImage import vtkPNGReader
        from vtkmodules.util.numpy_support import vtk_to_numpy
        import numpy as np

        reader = vtkPNGReader()
        reader.SetFileName(str(path))
        reader.Update()
        img = reader.GetOutput()
        arr = vtk_to_numpy(img.GetPointData().GetScalars())
        if arr is not None and arr.size > 0 and arr.ndim == 2 and arr.shape[1] >= 3:
            non_white = round(float(np.any(arr[:, :3] < 250, axis=1).mean()), 4)
    except Exception:
        non_white = None
    return {
        "path": str(path),
        "bytes": len(raw),
        "width": int(width),
        "height": int(height),
        "non_white_fraction": non_white,
    }


def _open_cff(case_path: Path):
    if hasattr(pvs, "FluentCFFCaseReader"):
        reader = pvs.FluentCFFCaseReader(registrationName="fluent_cff", FileName=str(case_path))
    elif hasattr(pvs, "FLUENTCFFReader"):
        reader = pvs.FLUENTCFFReader(registrationName="fluent_cff", FileName=str(case_path))
    else:
        reader = pvs.OpenDataFile(str(case_path))
    reader.UpdatePipelineInformation()
    for prop in ("CellArrays", "CellArrayStatus"):
        if hasattr(reader, prop):
            arr_prop = getattr(reader, prop)
            if hasattr(arr_prop, "Available"):
                setattr(reader, prop, list(arr_prop.Available))
    reader.UpdatePipeline()
    return reader


def _collect_info(proxy) -> dict:
    info = proxy.GetDataInformation()
    bounds = list(info.GetBounds())
    cell_arrays = {}
    cd = info.GetCellDataInformation()
    for i in range(cd.GetNumberOfArrays()):
        arr = cd.GetArrayInformation(i)
        name = arr.GetName()
        ncomp = arr.GetNumberOfComponents()
        rng = [arr.GetComponentRange(c) for c in range(ncomp)]
        cell_arrays[name] = {"components": ncomp, "ranges": [[round(float(a), 6), round(float(b), 6)] for a, b in rng]}
    point_arrays = {}
    pd = info.GetPointDataInformation()
    for i in range(pd.GetNumberOfArrays()):
        arr = pd.GetArrayInformation(i)
        name = arr.GetName()
        ncomp = arr.GetNumberOfComponents()
        rng = [arr.GetComponentRange(c) for c in range(ncomp)]
        point_arrays[name] = {"components": ncomp, "ranges": [[round(float(a), 6), round(float(b), 6)] for a, b in rng]}
    blocks = []
    hier = info.GetHierarchy()
    if hier is not None:
        try:
            for node_id in hier.GetChildNodes(0, True):
                name = hier.GetNodeName(node_id)
                if name:
                    blocks.append(name)
        except Exception:
            pass
    return {
        "bounds": [round(float(x), 6) for x in bounds],
        "num_cells": int(info.GetNumberOfCells()),
        "num_points": int(info.GetNumberOfPoints()),
        "cell_arrays": cell_arrays,
        "point_arrays": point_arrays,
        "blocks": blocks,
    }


def _pick_array(arrays: dict, candidates: tuple[str, ...], components: int | None = None) -> str | None:
    lower_map = {k.lower(): k for k in arrays}
    for cand in candidates:
        if cand.lower() in lower_map:
            name = lower_map[cand.lower()]
            if components is None or arrays[name]["components"] == components:
                return name
    for k, meta in arrays.items():
        kl = k.lower()
        if any(c.lower() in kl for c in candidates):
            if components is None or meta["components"] == components:
                return k
    return None


def _watertight_slice(src, *, origin: list[float], normal: list[float], half_thickness: float = 0.8, clip_box: list[float] | None = None):
    """Extract a hole-free slice through polyhedral/mixed cells via thin-slab Clip -> Tetrahedralize -> Slice."""
    # Optional bounding box clip first (e.g., zoom onto inlet section)
    cur = src
    if clip_box is not None:
        cb = pvs.Clip(registrationName="roi_clip", Input=cur)
        cb.ClipType = "Box"
        cb.ClipType.Position = [clip_box[0], clip_box[2], clip_box[4]]
        cb.ClipType.Length = [clip_box[1] - clip_box[0], clip_box[3] - clip_box[2], clip_box[5] - clip_box[4]]
        cb.Invert = 1
        cb.UpdatePipeline()
        cur = cb

    # Keep only a thin slab straddling the slice plane so Tetrahedralize touches only ~1-3% of cells
    p_lo = [origin[i] - half_thickness * normal[i] for i in range(3)]
    p_hi = [origin[i] + half_thickness * normal[i] for i in range(3)]
    c1 = pvs.Clip(registrationName="slab_lo", Input=cur)
    c1.ClipType = "Plane"
    c1.ClipType.Origin = p_lo
    c1.ClipType.Normal = normal
    c1.Invert = 0
    c1.Crinkleclip = 1
    c1.UpdatePipeline()

    c2 = pvs.Clip(registrationName="slab_hi", Input=c1)
    c2.ClipType = "Plane"
    c2.ClipType.Origin = p_hi
    c2.ClipType.Normal = normal
    c2.Invert = 1
    c2.Crinkleclip = 1
    c2.UpdatePipeline()

    tet = pvs.Tetrahedralize(registrationName="slab_tet", Input=c2)
    tet.UpdatePipeline()

    sl = pvs.Slice(registrationName="watertight_slice", Input=tet)
    sl.SliceType = "Plane"
    sl.SliceType.Origin = origin
    sl.SliceType.Normal = normal
    sl.Triangulatetheslice = 1
    sl.UpdatePipeline()
    return sl


def _style_view(view, size: tuple[int, int], *, show_axes: bool = False):
    view.ViewSize = list(size)
    view.UseColorPaletteForBackground = 0
    view.Background = [1.0, 1.0, 1.0]
    view.OrientationAxesVisibility = 1 if show_axes else 0
    if show_axes and hasattr(view, "OrientationAxesLabelColor"):
        view.OrientationAxesLabelColor = [0.15, 0.15, 0.15]
    return view


def _style_2d_contour_display(disp):
    """Disable 3D shading distortion so 2D contour colors match the colorbar 1:1."""
    disp.Representation = "Surface"
    disp.InterpolateScalarsBeforeMapping = 1
    disp.Ambient = 1.0
    disp.Diffuse = 0.0
    disp.Specular = 0.0


def _nice_ticks(vmin: float, vmax: float, count: int = 6) -> list[float]:
    if not (vmax > vmin):
        return [vmin]
    step = (vmax - vmin) / max(count - 1, 1)
    return [round(vmin + i * step, 2) for i in range(count)]


def _style_colorbar(disp, view, title: str, *, vmin: float, vmax: float, preset: str = "Viridis (matplotlib)", horizontal: bool = False):
    disp.SetScalarBarVisibility(view, True)
    lut = disp.LookupTable
    if not lut.ApplyPreset(preset, True):
        lut.ApplyPreset("Turbo", True)
    lut.RescaleTransferFunction(vmin, vmax)
    sb = pvs.GetScalarBar(lut, view)
    sb.Title = title
    sb.ComponentTitle = ""
    sb.TitleColor = [0.08, 0.08, 0.08]
    sb.LabelColor = [0.08, 0.08, 0.08]
    sb.TitleFontFamily = "Arial"
    sb.LabelFontFamily = "Arial"
    sb.TitleBold = 1
    sb.TitleFontSize = 20
    sb.LabelFontSize = 17
    sb.AutomaticLabelFormat = 0
    sb.LabelFormat = "{:.1f}"
    sb.RangeLabelFormat = "{:.1f}"
    sb.UseCustomLabels = 1
    sb.CustomLabels = _nice_ticks(vmin, vmax, count=6)
    sb.DrawTickMarks = 1
    sb.DrawTickLabels = 1
    sb.AddRangeLabels = 0
    if horizontal:
        sb.Orientation = "Horizontal"
        sb.WindowLocation = "Any Location"
        sb.Position = [0.22, 0.05]
        sb.ScalarBarLength = 0.56
        sb.ScalarBarThickness = 20
    else:
        sb.Orientation = "Vertical"
        sb.WindowLocation = "Any Location"
        sb.Position = [0.83, 0.18]
        sb.ScalarBarLength = 0.64
        sb.ScalarBarThickness = 22
    return lut, sb


def _add_boundary_and_isolines(
    slice_proxy,
    view,
    scalar_name: str,
    vmin: float,
    vmax: float,
    *,
    shell_proxy=None,
    origin: list[float] | None = None,
    normal: list[float] | None = None,
    n_iso: int = 0,
):
    """Overlay crisp black outer wall contour (sliced from outer shell) and subtle dark isolines."""
    if shell_proxy is not None and origin is not None and normal is not None:
        wall_line = pvs.Slice(registrationName="outer_wall_line", Input=shell_proxy)
        wall_line.SliceType = "Plane"
        wall_line.SliceType.Origin = origin
        wall_line.SliceType.Normal = normal
        wall_line.UpdatePipeline()
        d_wl = pvs.Show(wall_line, view)
        d_wl.Representation = "Surface"
        d_wl.ColorArrayName = [None, ""]
        d_wl.AmbientColor = [0.08, 0.08, 0.08]
        d_wl.DiffuseColor = [0.08, 0.08, 0.08]
        d_wl.Ambient = 1.0
        d_wl.Diffuse = 0.0
        d_wl.LineWidth = 2.2

    if n_iso > 0 and vmax > vmin:
        iso = pvs.Contour(registrationName="slice_isolines", Input=slice_proxy)
        iso.ContourBy = ["POINTS", scalar_name]
        step = (vmax - vmin) / (n_iso + 1)
        iso.Isosurfaces = [round(vmin + step * (i + 1), 4) for i in range(n_iso)]
        iso.UpdatePipeline()
        d_iso = pvs.Show(iso, view)
        d_iso.Representation = "Surface"
        d_iso.ColorArrayName = [None, ""]
        d_iso.AmbientColor = [0.12, 0.12, 0.12]
        d_iso.DiffuseColor = [0.12, 0.12, 0.12]
        d_iso.Opacity = 0.40
        d_iso.Ambient = 1.0
        d_iso.Diffuse = 0.0
        d_iso.LineWidth = 1.0


def _add_title(view, text: str):
    t = pvs.Text(registrationName="fig_title")
    t.Text = text
    d = pvs.Show(t, view)
    d.WindowLocation = "Upper Center"
    d.FontFamily = "Arial"
    d.Bold = 1
    d.FontSize = 22
    d.Color = [0.08, 0.08, 0.08]
    return t


def cmd_probe(args) -> int:
    case_path = Path(args.case).expanduser().resolve()
    data_path = case_path.with_name(case_path.name.replace(".cas.h5", ".dat.h5"))
    t0 = time.time()
    reader = _open_cff(case_path)
    meta = _collect_info(reader)
    payload = {
        "status": "ok",
        "renderer": f"host-paraview ({_pv_version()})",
        "paraview_version": _pv_version(),
        "case": _file_meta(case_path),
        "data": _file_meta(data_path),
        "dataset": meta,
        "elapsed_s": round(time.time() - t0, 2),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_render(args) -> int:
    case_path = Path(args.case).expanduser().resolve()
    data_path = case_path.with_name(case_path.name.replace(".cas.h5", ".dat.h5"))
    out_dir = Path(args.out).expanduser().resolve()
    fig_dir = out_dir / "figures"
    raw_dir = out_dir / "raw"
    fig_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    pvs.paraview.simple._DisableFirstRenderCameraReset()
    reader = _open_cff(case_path)
    meta = _collect_info(reader)
    b = meta["bounds"]
    cx, cy, cz = 0.5 * (b[0] + b[1]), 0.5 * (b[2] + b[3]), 0.5 * (b[4] + b[5])
    dx, dy, dz = b[1] - b[0], b[3] - b[2], b[5] - b[4]

    c2p = pvs.CellDatatoPointData(registrationName="c2p", Input=reader)
    c2p.UpdatePipeline()
    pinfo = _collect_info(c2p)
    parrays = pinfo["point_arrays"]

    vel_vec = _pick_array(parrays, ("VELOCITY", "velocity"), components=3)
    vel_mag = _pick_array(parrays, ("VELOCITY_MAGNITUDE", "velocity-magnitude", "velocity_magnitude"), components=1)
    work_src = c2p

    if vel_vec is None and all(k in parrays for k in ("SV_U", "SV_V", "SV_W")):
        calc_vec = pvs.Calculator(registrationName="calc_velocity", Input=work_src)
        calc_vec.ResultArrayName = "velocity"
        calc_vec.Function = "iHat*SV_U + jHat*SV_V + kHat*SV_W"
        calc_vec.UpdatePipeline()
        work_src = calc_vec
        vel_vec = "velocity"

    if vel_mag is None and vel_vec is not None:
        calc_mag = pvs.Calculator(registrationName="calc_vmag", Input=work_src)
        calc_mag.ResultArrayName = "velocity_magnitude"
        calc_mag.Function = f"mag({vel_vec})"
        calc_mag.UpdatePipeline()
        work_src = calc_mag
        vel_mag = "velocity_magnitude"
        pinfo = _collect_info(work_src)
        parrays = pinfo["point_arrays"]

    scalar_name = args.field or vel_mag or next(iter(parrays), None)
    if not scalar_name:
        raise RuntimeError(f"No scalar field found in dataset: {list(parrays)}")
    s_range = parrays[scalar_name]["ranges"][0]
    pretty_title = "Velocity Magnitude (m/s)" if "velocity" in scalar_name.lower() else scalar_name
    full_shell = pvs.ExtractSurface(registrationName="full_outer_shell", Input=work_src)
    full_shell.UpdatePipeline()

    figures = {}

    # --- Figure 1: Hole-free Cross-Section ZX (y = 15.6 m) with outline + isolines ---
    y_sec = 15.6 if (b[2] < 15.6 < b[3]) else (b[2] + 0.25 * dy)
    sl_zx = _watertight_slice(work_src, origin=[cx, y_sec, cz], normal=[0.0, 1.0, 0.0], half_thickness=1.0)
    zx_info = _collect_info(sl_zx)
    sb2 = zx_info["bounds"]
    scx, scz = 0.5 * (sb2[0] + sb2[1]), 0.5 * (sb2[4] + sb2[5])
    srad = 0.5 * max(sb2[1] - sb2[0], sb2[5] - sb2[4], 1e-3)
    zx_rng = zx_info["point_arrays"].get(scalar_name, {}).get("ranges", [s_range])[0]

    size_zx = (1500, 1150)
    view1 = _style_view(pvs.CreateRenderView(), size_zx, show_axes=True)
    d_zx = pvs.Show(sl_zx, view1)
    _style_2d_contour_display(d_zx)
    pvs.ColorBy(d_zx, ("POINTS", scalar_name))
    _style_colorbar(d_zx, view1, pretty_title, vmin=zx_rng[0], vmax=zx_rng[1], preset=args.cmap, horizontal=False)
    _add_boundary_and_isolines(
        sl_zx,
        view1,
        scalar_name,
        zx_rng[0],
        zx_rng[1],
        shell_proxy=full_shell,
        origin=[cx, y_sec, cz],
        normal=[0.0, 1.0, 0.0],
        n_iso=args.isolines,
    )
    if not args.no_title:
        _add_title(view1, f"Cross-Section ZX (y = {y_sec:.1f} m) · {pretty_title}")

    # Shift focal point slightly right so circle is centered in the left 82% leaving room for vertical colorbar
    view1.CameraPosition = [scx + 0.18 * srad, y_sec - 4.0 * srad, scz]
    view1.CameraFocalPoint = [scx + 0.18 * srad, y_sec, scz]
    view1.CameraViewUp = [0.0, 0.0, 1.0]
    view1.CameraParallelProjection = 1
    view1.CameraParallelScale = 1.28 * srad
    p1 = fig_dir / "01_pv_cross_section_zx_hq.png"
    pvs.SaveScreenshot(str(p1), view1, ImageResolution=list(size_zx), TransparentBackground=1 if args.transparent else 0)
    figures["01_pv_cross_section_zx_hq"] = {
        "status": "ok",
        "type": f"Watertight Cross-Section ZX (y={y_sec:.2f} m)",
        "renderer": f"host-paraview ({_pv_version()})",
        "shading_mode": "smooth-point-interpolated (thin-slab Tetrahedralize + Slice, flat 2D lighting)",
        "field": scalar_name,
        "plane_y": y_sec,
        "range": zx_rng,
        **_png_info(p1),
    }
    pvs.Delete(view1)

    # --- Figure 2: Hole-free Axial YZ inlet-region contour (Y-up vertical stack orientation) ---
    x_mid = 0.0 if b[0] <= 0.0 <= b[1] else cx
    y_roi_lo = b[2] - 0.5
    y_roi_hi = min(b[3], b[2] + 45.0)
    roi_box = [b[0] - 1.0, b[1] + 1.0, y_roi_lo, y_roi_hi, b[4] - 1.0, b[5] + 1.0]
    sl_yz = _watertight_slice(work_src, origin=[x_mid, cy, cz], normal=[1.0, 0.0, 0.0], half_thickness=1.0, clip_box=roi_box)
    yz_info = _collect_info(sl_yz)
    yb = yz_info["bounds"]
    yc_y = 0.5 * (yb[2] + yb[3])
    yc_z = 0.5 * (yb[4] + yb[5])
    span_y = max(yb[3] - yb[2], 1e-3)
    span_z = max(yb[5] - yb[4], 1e-3)
    yz_rng = yz_info["point_arrays"].get(scalar_name, {}).get("ranges", [s_range])[0]

    # Clip outer shell to the same ROI box so wall outline never extends past the contour
    roi_shell_clip = pvs.Clip(registrationName="roi_shell_clip", Input=full_shell)
    roi_shell_clip.ClipType = "Box"
    roi_shell_clip.ClipType.Position = [roi_box[0], roi_box[2], roi_box[4]]
    roi_shell_clip.ClipType.Length = [roi_box[1] - roi_box[0], roi_box[3] - roi_box[2], roi_box[5] - roi_box[4]]
    roi_shell_clip.Invert = 1
    roi_shell_clip.UpdatePipeline()

    size_yz = (1150, 1750)
    aspect_yz = size_yz[0] / size_yz[1]
    view2 = _style_view(pvs.CreateRenderView(), size_yz, show_axes=True)
    d_yz = pvs.Show(sl_yz, view2)
    _style_2d_contour_display(d_yz)
    pvs.ColorBy(d_yz, ("POINTS", scalar_name))
    _style_colorbar(d_yz, view2, pretty_title, vmin=yz_rng[0], vmax=yz_rng[1], preset=args.cmap, horizontal=False)
    _add_boundary_and_isolines(
        sl_yz,
        view2,
        scalar_name,
        yz_rng[0],
        yz_rng[1],
        shell_proxy=roi_shell_clip,
        origin=[x_mid, cy, cz],
        normal=[1.0, 0.0, 0.0],
        n_iso=args.isolines,
    )
    if not args.no_title:
        _add_title(view2, f"Axial Centerplane YZ (x = {x_mid:.1f} m, y in [{yb[2]:.1f}, {yb[3]:.1f}] m)")

    # Y-up vertical framing, slightly shifted in Z so vertical colorbar on right stays clear
    scale_yz = max(span_y * 0.5, (span_z * 0.5) / aspect_yz) * 1.18
    view2.CameraPosition = [x_mid + 4.0 * span_z, yc_y, yc_z - 0.14 * scale_yz * aspect_yz]
    view2.CameraFocalPoint = [x_mid, yc_y, yc_z - 0.14 * scale_yz * aspect_yz]
    view2.CameraViewUp = [0.0, 1.0, 0.0]
    view2.CameraParallelProjection = 1
    view2.CameraParallelScale = scale_yz
    p2 = fig_dir / "02_pv_axial_inlet_hq.png"
    pvs.SaveScreenshot(str(p2), view2, ImageResolution=list(size_yz), TransparentBackground=1 if args.transparent else 0)
    figures["02_pv_axial_inlet_hq"] = {
        "status": "ok",
        "type": "Watertight Axial YZ Inlet Contour (Y-up)",
        "renderer": f"host-paraview ({_pv_version()})",
        "shading_mode": "smooth-point-interpolated (thin-slab Tetrahedralize + Slice, flat 2D lighting)",
        "field": scalar_name,
        "plane_x": x_mid,
        "y_roi": [yb[2], yb[3]],
        "range": yz_rng,
        **_png_info(p2),
    }
    pvs.Delete(view2)

    # --- Figure 3: 3D Streamlines + Translucent Inlet-to-Stack Wall Shell (Y-up vertical stack) ---
    if vel_vec is not None:
        roi_3d = pvs.Clip(registrationName="roi_3d", Input=work_src)
        roi_3d.ClipType = "Box"
        roi_3d.ClipType.Position = [b[0] - 1.0, b[2] - 1.0, b[4] - 1.0]
        roi_3d.ClipType.Length = [dx + 2.0, min(dy, 55.0) + 2.0, dz + 2.0]
        roi_3d.Invert = 1
        roi_3d.UpdatePipeline()

        shell = pvs.ExtractSurface(registrationName="outer_shell", Input=roi_3d)
        shell.UpdatePipeline()

        size_3d = (1450, 1550)
        view3 = _style_view(pvs.CreateRenderView(), size_3d, show_axes=True)
        d_shell = pvs.Show(shell, view3)
        d_shell.Representation = "Surface"
        d_shell.ColorArrayName = [None, ""]
        d_shell.DiffuseColor = [0.76, 0.80, 0.85]
        d_shell.Opacity = 0.22

        roi_tet = pvs.Tetrahedralize(registrationName="roi_3d_tet", Input=roi_3d)
        roi_tet.UpdatePipeline()

        st = pvs.StreamTracer(registrationName="streamlines", Input=roi_tet, SeedType="Point Cloud")
        st.Vectors = ["POINTS", vel_vec]
        st.InitialStepLength = 0.05
        st.MinimumStepLength = 0.01
        st.MaximumStepLength = 0.25
        st.MaximumStreamlineLength = 85.0
        st.IntegrationDirection = "BOTH"
        st.SeedType.Center = [scx, y_sec, scz]
        st.SeedType.Radius = 0.78 * srad
        st.SeedType.NumberOfPoints = 48
        st.UpdatePipeline()

        tube = pvs.Tube(registrationName="stream_tubes", Input=st)
        tube.Radius = max(0.022 * srad, 0.06)
        tube.NumberofSides = 10
        tube.UpdatePipeline()

        d_tube = pvs.Show(tube, view3)
        d_tube.Representation = "Surface"
        d_tube.InterpolateScalarsBeforeMapping = 1
        pvs.ColorBy(d_tube, ("POINTS", scalar_name))
        _style_colorbar(d_tube, view3, pretty_title, vmin=s_range[0], vmax=s_range[1], preset=args.cmap, horizontal=False)
        if not args.no_title:
            _add_title(view3, "3D Streamlines - Inlet-to-Stack Entry Flow (Y-up)")

        # Y-up vertical stack: inlet enters from left (-X), stack rises vertically along +Y
        fx, fy, fz = scx - 5.0, b[2] + 22.0, scz + 1.0
        view3.CameraPosition = [fx + 32.0, fy + 16.0, fz + 62.0]
        view3.CameraFocalPoint = [fx + 2.0, fy, fz]
        view3.CameraViewUp = [0.0, 1.0, 0.0]
        p3 = fig_dir / "03_pv_streamlines_3d_hq.png"
        pvs.SaveScreenshot(str(p3), view3, ImageResolution=list(size_3d), TransparentBackground=1 if args.transparent else 0)
        figures["03_pv_streamlines_3d_hq"] = {
            "status": "ok",
            "type": "3D StreamTracer + Translucent Wall Shell (Entry Region)",
            "renderer": f"host-paraview ({_pv_version()})",
            "shading_mode": "smooth-point-interpolated (CellDatatoPointData)",
            "vector_field": vel_vec,
            "color_field": scalar_name,
            "range": s_range,
            **_png_info(p3),
        }
        pvs.Delete(view3)

    manifest = {
        "status": "ok",
        "renderer": f"host-paraview ({_pv_version()})",
        "paraview_version": _pv_version(),
        "case": _file_meta(case_path),
        "data": _file_meta(data_path),
        "dataset_summary": {
            "bounds": meta["bounds"],
            "num_cells": meta["num_cells"],
            "num_points": meta["num_points"],
            "vector_field": vel_vec,
            "scalar_field": scalar_name,
            "scalar_range": s_range,
        },
        "figures": figures,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (raw_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ParaView offline publication-grade post-processing for Fluent CFF")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="Inspect blocks, bounds, and fields without an Ansys license")
    p_probe.add_argument("--case", required=True, help="Path to Fluent .cas.h5 file")

    p_render = sub.add_parser("render", help="Render publication-grade 2D/3D PNGs + manifest.json")
    p_render.add_argument("--case", required=True, help="Path to Fluent .cas.h5 file")
    p_render.add_argument("--out", required=True, help="Output run directory (under projects/<slug>/runs/)")
    p_render.add_argument("--field", default=None, help="Optional scalar field name override")
    p_render.add_argument("--cmap", default="Viridis (matplotlib)", help="ParaView preset name (default: Viridis (matplotlib); e.g., Turbo, Cool to Warm)")
    p_render.add_argument("--isolines", type=int, default=0, help="Optional iso-line count overlay (default 0: pure smooth contour)")
    p_render.add_argument("--no-title", action="store_true", help="Omit internal figure titles (recommended for journal manuscripts)")
    p_render.add_argument("--transparent", action="store_true", help="Export PNGs with transparent background for composite layouts")

    args = parser.parse_args(argv)
    if args.command == "probe":
        return cmd_probe(args)
    return cmd_render(args)


if __name__ == "__main__":
    raise SystemExit(main())
