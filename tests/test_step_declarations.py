"""Part 21 labels and comments cannot establish geometry or physical scale."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.geometry import audit_step_file, clean_step_non_ascii


class StepRecords(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "fluid.stp"

    def audit(self, text, header="ISO-10303-21;\nDATA;\n"):
        self.src.write_text(header+text, encoding="ascii")
        return audit_step_file(self.src)

    def test_missing_or_quoted_units_cannot_pass(self):
        for value in ("#1=MANIFOLD_SOLID_BREP('body',#3);", "#2=FALSE_SI_UNIT($,.METRE.);",
                      "#1=PRODUCT('a''b; SI_UNIT(.MILLI.,.METRE.)','x','',());"):
            row = self.audit(value)
            self.assertEqual(row["length_unit"], "unknown")
            self.assertEqual(row["verdict"], "UNKNOWN")

    def test_audit_binds_declarations_to_actual_stream(self):
        with patch("omp_platform.geometry.step_audit.sha256_file", return_value="0"*64):
            with self.assertRaisesRegex(ValueError, "changed_during_audit"):
                self.audit("#1=SI_UNIT(.MILLI.,.METRE.);")

    def test_comment_or_footer_cannot_substitute_for_header(self):
        for line in ("/* ISO-10303-21; */", "END-ISO-10303-21;", "'ISO-10303-21;';"):
            row = self.audit("#1=SI_UNIT($,.METRE.);", header=line+"\n")
            self.assertEqual(row["reason"], "missing_iso_10303_21_header")

    def test_quoted_and_commented_geometry_cannot_hide_open_shell(self):
        row = self.audit("#1=SI_UNIT(.MILLI.,.METRE.);\n/* #2=CLOSED_SHELL('',());\n"
                         "#3=SI_UNIT($,.METRE.); */ #4=OPEN_SHELL('MANIFOLD_SOLID_BREP(''s'',#5)',());")
        self.assertEqual(row["length_unit"], "mm")
        self.assertEqual(row["entities"]["CLOSED_SHELL"], 0)
        self.assertEqual(row["entities"]["MANIFOLD_SOLID_BREP"], 0)
        self.assertEqual(row["reason"], "open_shell_only_no_solid_body")

    def test_long_split_and_mixed_declarations(self):
        row = self.audit("#1=SI_UNIT(.CENTI.,\n/*"+(" "*300)+"*/\n.METRE.);"
                         "#2=CLOSED_SHELL\n('a',()); #3=CLOSED_SHELL('',());")
        self.assertEqual(row["length_unit"], "cm")
        self.assertEqual(row["entities"]["CLOSED_SHELL"], 2)
        mixed = self.audit("#1=CONVERSION_BASED_UNIT('inch',#5);#2=SI_UNIT($,.METRE.);")
        self.assertEqual(mixed["reason"], "mixed_length_units_detected")
        self.assertEqual(self.audit("#1=CONVERSION_BASED_UNIT('foot',#5);")["length_unit"], "ft")

    def test_incomplete_record_blocked_even_after_units(self):
        for suffix in ("/* comment", "#2=PRODUCT('label", "#2=CLOSED_SHELL('',())"):
            self.assertEqual(self.audit("#1=SI_UNIT($,.METRE.);"+suffix)["reason"], "incomplete_step_record")

    def test_cleaner_cannot_create_or_replace_immutable_input(self):
        self.src.write_text("source", encoding="ascii")
        target = self.root/"Inputs"/"geometry"/"clean.step"
        with self.assertRaisesRegex(ValueError, "immutable_inputs"):
            clean_step_non_ascii(self.src, target)
        self.assertFalse(target.parent.exists())
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
        with self.assertRaisesRegex(ValueError, "immutable_inputs"):
            clean_step_non_ascii(self.src, target)
        self.assertEqual(target.read_bytes(), b"original")
