"""Fixed pvpython entry point. Requires only ParaView and its Python standard library."""
import argparse
import json
import math


def render(job):
    required = {"schema_version", "input_path", "output_png", "field_name", "association",
                "title", "width_pt", "height_pt", "dpi", "resolution"}
    if (not required <= job.keys() or job.keys() - required - {"scalar_range", "direct_rgb"}
            or job["schema_version"] != "pvbatch/1"):
        raise ValueError("PV_INVALID_BATCH")
    import paraview.simple as pv

    source = pv.OpenDataFile(job["input_path"])
    source.UpdatePipeline()
    field, association = job["field_name"], job["association"]
    arrays = source.PointData if association == "POINTS" else source.CellData
    info = arrays.GetArray(field)
    if job.get("direct_rgb"):
        if info is None or info.GetNumberOfComponents() != 3 or association != "POINTS":
            raise ValueError("PV_RGB_REQUIRED")
        view = pv.CreateRenderView()
        view.ViewSize = job["resolution"]
        view.CameraParallelProjection = 1
        view.UseColorPaletteForBackground = 0
        view.Background = [1., 1., 1.]
        display = pv.Show(source, view)
        display.ColorArrayName = [association, field]
        display.MapScalars = 0
        display.Lighting = 0
        display.SetScalarBarVisibility(view, False)
        view.ResetCamera()
        pv.SaveScreenshot(job["output_png"], view, ImageResolution=job["resolution"])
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
    view.ViewSize = job["resolution"]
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
    view.ResetCamera()
    pv.SaveScreenshot(job["output_png"], view, ImageResolution=job["resolution"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--out")
    args = parser.parse_args()
    with open(args.job, encoding="utf-8") as stream:
        render(json.load(stream))
