"""Fixed pvpython entry point. Requires only ParaView and its Python standard library."""
import argparse
import json
import math
from pathlib import Path


def _save(pv, view, job):
    # Windows clamps oversized viewports. ParaView rounds non-integral tile counts down.
    # Render whole tiles and trim only the surplus border pixels, without resampling.
    w, h = job["resolution"]
    factor = math.ceil(max(w, h) / 960)
    viewport = [math.ceil(n / factor) for n in (w, h)]
    size = [n * factor for n in viewport]
    view.ViewSize = viewport
    view.ResetCamera()
    if job.get("frame"):
        x, y, scale = job["frame"]
        view.CameraParallelProjection = 1
        view.CameraFocalPoint = [x, y, 0.]
        view.CameraPosition = [x, y, 5 * scale]
        view.CameraViewUp = [0., 1., 0.]
        view.CameraParallelScale = scale
        pv.Render(view)
    path = job["output_png"]
    pv.SaveScreenshot(path, view, ImageResolution=size)
    if job.get("frame"):
        state = dict(center=list(view.CameraFocalPoint), parallel_scale=view.CameraParallelScale,
                     position=list(view.CameraPosition), up=list(view.CameraViewUp),
                     viewport=list(view.ViewSize), version=str(pv.GetParaViewVersion()))
        Path(path).with_name("camera.json").write_text(json.dumps(state), encoding="utf8")
    if size != [w, h]:
        from vtkmodules.vtkIOImage import vtkPNGReader, vtkPNGWriter
        from vtkmodules.vtkImagingCore import vtkExtractVOI

        reader = vtkPNGReader()
        reader.SetFileName(path)
        reader.Update()
        if reader.GetOutput().GetDimensions()[:2] != tuple(size):
            raise ValueError("PV_INVALID_RESOLUTION")
        x, y = (size[0]-w)//2, (size[1]-h)//2
        roi = vtkExtractVOI()
        roi.SetInputData(reader.GetOutput())
        roi.SetVOI(x, x+w-1, y, y+h-1, 0, 0)
        writer = vtkPNGWriter()
        writer.SetFileName(path)
        writer.SetInputConnection(roi.GetOutputPort())
        writer.Write()


def render(job):
    required = {"schema_version", "input_path", "output_png", "field_name", "association",
                "title", "width_pt", "height_pt", "dpi", "resolution"}
    if (not required <= job.keys() or job.keys() - required - {"scalar_range", "direct_rgb", "camera", "frame"}
            or job["schema_version"] != "pvbatch/1"):
        raise ValueError("PV_INVALID_BATCH")
    import paraview.simple as pv

    pv._DisableFirstRenderCameraReset()
    source = pv.OpenDataFile(job["input_path"])
    source.UpdatePipeline()
    field, association = job["field_name"], job["association"]
    arrays = source.PointData if association == "POINTS" else source.CellData
    info = arrays.GetArray(field)
    if job.get("direct_rgb"):
        if info is None or info.GetNumberOfComponents() != 3:
            raise ValueError("PV_RGB_REQUIRED")
        view = pv.CreateRenderView()
        view.CameraParallelProjection = 1
        view.OrientationAxesVisibility = 0
        view.UseColorPaletteForBackground = 0
        view.Background = [1., 1., 1.]
        display = pv.Show(source, view)
        display.ColorArrayName = [association, field]
        display.MapScalars = 0
        if "DisableLighting" in display.ListProperties():
            display.DisableLighting = 1
        else:
            display.Lighting = 0
        display.SetScalarBarVisibility(view, False)
        if job.get("camera"):
            el, az = map(math.radians, job["camera"])
            view.CameraFocalPoint = [0., 0., 0.]
            view.CameraPosition = [math.cos(az)*math.cos(el), math.sin(az)*math.cos(el), math.sin(el)]
            view.CameraViewUp = [-math.cos(az)*math.sin(el), -math.sin(az)*math.sin(el), math.cos(el)]
        _save(pv, view, job)
        return
    if info is None or info.GetNumberOfComponents() != 1:
        raise ValueError("PV_SCALAR_REQUIRED")
    low, high = info.GetRange(0)
    if not (math.isfinite(low) and math.isfinite(high) and low <= high):
        raise ValueError("PV_INVALID_RANGE")
    bounds = job.get("scalar_range")
    if bounds:
        if bounds[0] > low or bounds[1] < high:
            raise ValueError("VIZ_RANGE_CLIPPED")
        low, high = bounds
    if low == high:
        pad = abs(low)*.05 or 1.
        low, high = low-pad, high+pad

    view = pv.CreateRenderView()
    display = pv.Show(source, view)
    pv.ColorBy(display, (association, field))
    lut = pv.GetColorTransferFunction(field)
    lut.RGBPoints = [low, .267, .005, .329, (low+high)/2, .128, .567, .551, high, .993, .906, .144]
    lut.ColorSpace = "RGB"
    display.SetScalarBarVisibility(view, True)
    if job["title"]:
        text = pv.Text()
        text.Text = job["title"]
        pv.Show(text, view)
    _save(pv, view, job)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--out")
    args = parser.parse_args()
    with open(args.job, encoding="utf-8") as stream:
        render(json.load(stream))
