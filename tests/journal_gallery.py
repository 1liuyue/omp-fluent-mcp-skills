"""Reproducible analytical picture proofs for offline review, no historical runs."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

from omp_platform.viz.execute import execute
from omp_platform.viz.offline import prepare
from omp_platform.viz.series import batch
from tests.test_journal_figure import case_pair, document, ref
from tests.test_v5_vizspec_and_paraview import complex_fixture, overlay


def tiles(*, hole=False):
    x, y = np.meshgrid(np.linspace(0, 2, 33), np.linspace(0, 1, 17))
    points = np.c_[x.ravel(), y.ravel()]
    faces = [
        [a, a + 1, a + 34, a + 33]
        for a in range(33 * 16)
        if a % 33 != 32 and not (hole and 10 <= a % 33 < 20 and 5 <= a // 33 < 11)
    ]
    u, v = points[faces].mean(1).T
    temperature = 300 + 80 * u * (0.2 + (v - 0.5) ** 2)
    return {
        "unit": "K",
        "points_m": points.tolist(),
        "faces": faces,
        "association": "cell",
        "continuous": True,
        "values": temperature.tolist(),
    }


def samples(root):
    case_pair(root, 3)
    for name in ("heated", "opening"):
        d = tiles(hole=name == "opening")
        yield (
            name,
            {
                "fields": {"A": {"plane": {"temperature": d}}},
                "vizspec": {
                    "macro": "contour_2d",
                    "sources": [ref(field="temperature", unit="K").model_dump()],
                },
                "publication": {"preset": "sci-single-col"},
            },
        )
    spec, read = complex_fixture()
    spec = spec.model_copy(
        update={
            "layout": spec.layout.model_copy(update={"gap_pt": 6.0, "margins_pt": 8.0, "height_pt": 416.0})
        }
    )
    fields = {}
    for panel in spec.panels:
        for r in panel.sources:
            for item in [r.lhs, r.rhs] if r.kind == "difference" else [r]:
                fields.setdefault(item.run_id, {}).setdefault(item.observation_id, {})[item.field_id] = read(
                    item
                ).model_dump()
    yield (
        "sections",
        {
            "fields": fields,
            "vizspec": spec.model_dump(),
            "publication": {"preset": "sci-double-col", "font_size_pt": 7},
        },
    )
    source = document(origin_m=[1.0, 1.0, 0.5], normal=[1.0, 1.0, 0.41])
    source["vizspec"] = {"macro": "vector_quiver", "sources": [ref(field="speed", unit="m/s").model_dump()]}
    source["publication"] = {"preset": "sci-single-col"}
    yield "arrows", source
    x = np.linspace(0.0, 1.0, 41)
    experiment = overlay()
    measured = np.array(experiment.x_values)
    difference = np.sin(measured * np.pi) - np.array(experiment.y_values)
    fields = {
        "A": {
            key: {"pressure": {"unit": "Pa", "points_m": t[:, None].tolist(), "values": y.tolist()}}
            for key, t, y in [("model", x, np.sin(x * np.pi)), ("error", measured, difference)]
        }
    }
    digest = hashlib.sha256(experiment.model_dump_json(exclude={"source_sha256"}).encode()).hexdigest()
    yield (
        "validation",
        {
            "fields": fields,
            "publication": {"preset": "sci-double-col"},
            "vizspec": {
                "macro": "validation_vs_experiment",
                "sources": [ref(obs=k).model_dump() for k in fields["A"]],
                "reference_overlays": [overlay(source_sha256=digest).model_dump()],
            },
        },
    )
    yield "native", document(origin_m=[1, 1, 0.5], normal=[1, 0.6, 0.2])


def run(root):
    root.mkdir(parents=True, exist_ok=False)
    for name, doc in samples(root):
        (root / (name + ".json")).write_text(json.dumps(doc), encoding="utf8")
        plan, inputs, style = prepare(doc, root)
        result = execute(
            plan,
            root,
            name,
            backend="paraview" if name == "native" else None,
            publication=style,
            inputs=inputs,
            document=doc,
        )
        print(name, result["outputs"], flush=True)
    jobs = []
    for index, t in enumerate((0.0, 0.1, 0.25, 0.4)):
        data = tiles()
        x, y = np.array(data["points_m"])[data["faces"]].mean(1).T
        data.update(
            values=(y < 0.5 + 0.2 * np.sin(np.pi * x + 8 * t)).astype(float).tolist(),
            unit="1",
            continuous=False,
        )
        jobs.append(
            {
                "figure_id": f"phase-{index}",
                "fields": {"A": {"plane": {"vof": data}}},
                "vizspec": {"macro": "contour_2d", "sources": [ref(field="vof", unit="1").model_dump()]},
                "time_s": t,
            }
        )
    doc = {"batch": jobs, "animation": True, "publication": {"preset": "sci-single-col"}}
    (root / "phase.json").write_text(json.dumps(doc), encoding="utf8")
    result, ok = batch(doc, root, root, check=False, backend=None)
    if not ok:
        raise ValueError([job.get("reason") for job in result["jobs"]])
    print(result["animation"])


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
