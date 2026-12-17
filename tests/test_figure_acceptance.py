"""Tests for the recorded figure-acceptance gate (scripts/figure_acceptance.py)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.render import figure_acceptance as fa  # noqa: E402

STANDARDS = ROOT / ".omp" / "skills" / "journal-figure" / "references" / "journal-standards.md"


def _recipe(fig_id: str, archetype: str, panels: int) -> dict:
    return {"fig_id": fig_id, "archetype": archetype, "panels": [{"kind": "visual"} for _ in range(panels)]}


def _entry(archetype: str, panels: int, *, method: str = "operator-visual", items=None) -> dict:
    return {
        "archetype": archetype,
        "inspection_method": method,
        "panels_reviewed": panels,
        "items": items if items is not None else {i: True for i in fa.required_items(archetype)},
        "notes": "",
    }


class TestFigureAcceptance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name) / "suite"
        (self.run_dir / "figures").mkdir(parents=True)
        (self.run_dir / "qa").mkdir()
        self.recipes = {
            "fig01_mesh": _recipe("fig01_mesh", "hero_callout", 3),
            "fig05_pitot": _recipe("fig05_pitot", "scheme_matrix", 8),
        }
        for recipe in self.recipes.values():
            (self.run_dir / "figures" / f"recipe_{recipe['fig_id']}.json").write_text(
                json.dumps(recipe), encoding="utf-8"
            )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, figures: dict) -> None:
        (self.run_dir / "qa" / "acceptance.json").write_text(
            json.dumps({"figures": figures}), encoding="utf-8"
        )

    def test_complete_checklist_is_ready(self) -> None:
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 3),
                "fig05_pitot": _entry("scheme_matrix", 8),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertTrue(result["submission_ready"], result["problems"])
        self.assertEqual(result["problems"], [])

    def test_missing_checklist_file_is_not_ready(self) -> None:
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertIn("acceptance.json", result["problems"][0])

    def test_free_form_inspection_method_is_rejected(self) -> None:
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 3, method="i-looked"),
                "fig05_pitot": _entry("scheme_matrix", 8),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertTrue(any("inspection_method must be one of" in problem for problem in result["problems"]))

    def test_receipt_only_method_is_rejected(self) -> None:
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 3, method="receipt-only"),
                "fig05_pitot": _entry("scheme_matrix", 8),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertTrue(any("receipt-only" in p for p in result["problems"]))

    def test_unchecked_item_is_rejected(self) -> None:
        items = {i: True for i in fa.required_items("hero_callout")}
        items["dimensions_and_flow_arrows"] = False
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 3, items=items),
                "fig05_pitot": _entry("scheme_matrix", 8),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertTrue(any("dimensions_and_flow_arrows" in p for p in result["problems"]))

    def test_panel_count_must_match_recipe(self) -> None:
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 2),
                "fig05_pitot": _entry("scheme_matrix", 8),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertTrue(any("panels_reviewed" in p for p in result["problems"]))

    def test_unknown_figure_entry_is_rejected(self) -> None:
        self._write(
            {
                "fig01_mesh": _entry("hero_callout", 3),
                "fig05_pitot": _entry("scheme_matrix", 8),
                "fig99_ghost": _entry("hero_callout", 1),
            }
        )
        result = fa.evaluate(self.run_dir)
        self.assertFalse(result["submission_ready"])
        self.assertTrue(any("fig99_ghost" in p for p in result["problems"]))

    def test_template_marks_every_item_unpassed(self) -> None:
        path = fa.write_template(self.run_dir)
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(doc["figures"]), set(self.recipes))
        self.assertTrue(all(v is False for f in doc["figures"].values() for v in f["items"].values()))
        self.assertFalse(fa.evaluate(self.run_dir)["submission_ready"])

    def test_standards_document_lists_every_required_item(self) -> None:
        text = STANDARDS.read_text(encoding="utf-8")
        ids = list(fa.UNIVERSAL_ITEMS)
        for items in fa.ARCHETYPE_ITEMS.values():
            ids.extend(items)
        missing = [item for item in ids if item not in text]
        self.assertEqual(missing, [], f"journal-standards.md §9 must name: {missing}")


if __name__ == "__main__":
    unittest.main()
