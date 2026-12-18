import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.setting_probe import SettingPathError, resolve_setting, set_setting_checked  # noqa: E402


class _Leaf:
    def __init__(self, value=None, allowed=None):
        self.value = value
        self._allowed = allowed
        self.writes = []

    def allowed_values(self):
        return self._allowed

    def set_state(self, value):
        self.writes.append(value)
        self.value = value


class _Node:
    def __init__(self, **children):
        self._children = children
        self.child_names = list(children)

    def __getattr__(self, name):
        if name in self._children:
            return self._children[name]
        raise AttributeError(name)


class SettingProbeTests(unittest.TestCase):
    def test_missing_path_reports_available_children(self):
        root = _Node(methods=_Node(discretization_scheme=_Leaf()))
        with self.assertRaises(SettingPathError) as ctx:
            resolve_setting(root, "methods.import_cad_preferences")
        self.assertIn("methods.import_cad_preferences", str(ctx.exception))
        self.assertIn("discretization_scheme", str(ctx.exception))

    def test_checked_write_validates_allowed_values(self):
        leaf = _Leaf(allowed=["SIMPLE", "SIMPLEC"])
        root = _Node(solution=_Node(methods=_Node(flow_scheme=leaf)))
        set_setting_checked(root, "solution.methods.flow_scheme", "SIMPLEC")
        self.assertEqual(leaf.writes, ["SIMPLEC"])
        with self.assertRaises(SettingPathError):
            set_setting_checked(root, "solution.methods.flow_scheme", "COUPLED")
        self.assertEqual(leaf.writes, ["SIMPLEC"])


if __name__ == "__main__":
    unittest.main()
