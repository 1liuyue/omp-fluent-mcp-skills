"""Create the 1:50 scaled stack model through the optional FreeCAD MCP RPC.

Reads demo/inputs/stack_fluid_domain.STEP (read-only), imports it in FreeCAD,
applies a uniform Shape.scale(0.02), and exports STEP + FCStd under
demo/models/.  The source file is never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "demo" / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "demo" / "scripts"))

from freecad_mcp import execute_code, freecad_session  # noqa: E402

DEFAULT_CONFIG = ROOT / "demo" / "examples" / "stack_small_1to50.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_config(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("source_step", "model_step", "model_fcstd"):
        data[key] = str((ROOT / data[key]).resolve())
    return data


def build_model(config: dict, *, freecad_exe: str | None = None, port: int = 9875) -> dict:
    source = Path(config["source_step"])
    output_step = Path(config["model_step"])
    output_fcstd = Path(config["model_fcstd"])
    if not source.is_file():
        raise FileNotFoundError(f"source STEP not found: {source}")
    output_step.parent.mkdir(parents=True, exist_ok=True)
    output_fcstd.parent.mkdir(parents=True, exist_ok=True)
    scale = float(config["scale"])
    code = f'''
import FreeCAD, Part
source = {str(source).replace("\\\\", "/")!r}
out_step = {str(output_step).replace("\\\\", "/")!r}
out_fcstd = {str(output_fcstd).replace("\\\\", "/")!r}
scale = {scale!r}
doc = FreeCAD.newDocument("StackChimneySmall")
shape = Part.Shape()
shape.read(source)
scaled = shape.copy()
scaled.scale(scale)
obj = doc.addObject("Part::Feature", "ChimneyFluid")
obj.Shape = scaled
doc.recompute()
if obj.Shape.isNull() or not obj.Shape.isValid():
    raise RuntimeError("scaled shape is null or invalid")
obj.Shape.exportStep(out_step)
doc.saveAs(out_fcstd)
print("bbox_mm", obj.Shape.BoundBox.XMin, obj.Shape.BoundBox.XMax, obj.Shape.BoundBox.YMin, obj.Shape.BoundBox.YMax, obj.Shape.BoundBox.ZMin, obj.Shape.BoundBox.ZMax)
print("volume_m3", obj.Shape.Volume)
print("faces", len(obj.Shape.Faces))
FreeCAD.closeDocument(doc.Name)
'''
    with freecad_session(freecad_exe, port=port) as session:
        result = execute_code(session["port"], code, timeout=120)
    return {
        "status": "ok",
        "source": str(source),
        "source_sha256": sha256(source),
        "model_step": str(output_step),
        "model_step_sha256": sha256(output_step),
        "model_fcstd": str(output_fcstd),
        "model_fcstd_sha256": sha256(output_fcstd),
        "scale": scale,
        "output": result.get("output", ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--freecad-exe", default=None)
    parser.add_argument("--port", type=int, default=9875)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    summary = build_model(config, freecad_exe=args.freecad_exe, port=args.port)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
