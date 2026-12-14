"""Write, version, register and summarize L4a artifacts through one seam."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .evidence_io import RunArtifactStore, prepare_l4a_result_version, write_derived_json
from .human_summary import write_human_summary
from .run_index import upsert_run_index


def write_l4a_artifact(run_dir: str | Path, filename: str, payload: dict[str, Any]) -> Path:
    """Persist one L4a artifact and refresh every human-facing projection."""
    prepare_l4a_result_version(run_dir, filename)
    path = write_derived_json(run_dir, filename, payload)
    store = RunArtifactStore(run_dir)
    entry = store.register_output(
        f"derived/{filename}",
        kind="report",
        producer="L4a",
        sources=["run.json"],
        step="validate_results",
    )
    outputs_path = store.path_for("outputs.json")
    outputs_doc = json.loads(outputs_path.read_text(encoding="utf-8")) if outputs_path.is_file() else {"contract_revision": 4, "outputs": [], "figures": []}
    existing = [item for item in outputs_doc.get("outputs") or [] if isinstance(item, dict) and item.get("path") != entry["path"]]
    outputs_doc["outputs"] = [*existing, entry]
    store.write_json("outputs.json", outputs_doc)
    write_human_summary(run_dir)
    upsert_run_index(store.run_dir.parent, store.run_dir)
    return path


__all__ = ["write_l4a_artifact"]
