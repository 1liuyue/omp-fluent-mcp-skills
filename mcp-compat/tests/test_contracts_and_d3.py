from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

from ansys.fluent.mcp.common.domain_tools import DomainTool, DomainToolSpec

from pyfluent_mcp_compat.contracts import (
    contract_error,
    contract_rule_catalog,
    contract_violations,
    contract_warnings,
)
from pyfluent_mcp_compat.upstream import _wrap_describe_path, _wrap_list_fields


class ContractExpansionTest(unittest.TestCase):
    def test_add_child_to_task_is_hard_violation(self):
        code = "task.AddChildToTask()"
        violations = contract_violations(code)
        self.assertEqual([code for code, _ in violations], ["workflow_add_child_noop"])
        err = contract_error(code)
        self.assertIsNotNone(err)
        self.assertEqual(err.error_code, "workflow_add_child_noop")

    def test_insert_compound_child_task_is_allowed(self):
        code = "task.InsertCompoundChildTask()"
        self.assertEqual(contract_violations(code), [])

    def test_flux_physics_argument_is_hard_violation_across_flux_commands_and_aliases(self):
        for code in (
            "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], physics=[])",
            "solver.settings.results.report.fluxes.heat_transfer(zones=['wall'], physics=[])",
            "fn = solver.settings.results.report.fluxes.mass_flow\nfn(zones=['inlet'], physics=[])",
            "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **{'physics': []})",
            "kw = {'physics': []}\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "solver.settings.results.report.fluxes.mass_flow(**dict(zones=['inlet'], physics=[]))",
            "getattr(solver.settings.results.report.fluxes, 'mass_flow')(zones=['inlet'], physics=[])",
            "fn = getattr(solver.settings.results.report.fluxes, 'mass_flow')\nfn(zones=['inlet'], physics=[])",
            "kw = {}\nkw['physics'] = []\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nkw.update({'physics': []})\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nkw |= {'physics': []}\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "key = 'physics'\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **{key: []})",
            "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **{'phy' + 'sics': []})",
            "import json\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **json.loads('{\"physics\": []}'))",
            "def run(opts):\n    solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **opts)\nrun({'physics': []})",
            "getattr(solver.settings.results.report.fluxes, 'mass_' + 'flow')(zones=['inlet'], physics=[])",
            "g = getattr\ng(solver.settings.results.report.fluxes, 'mass_flow')(zones=['inlet'], physics=[])",
            "f = solver.settings.results.report.fluxes\nf.heat_transfer(zones=['wall'], physics=[])",
            "f = solver.settings.results.report.fluxes\nfn = f.heat_transfer\nfn(zones=['wall'], physics=[])",
            "(lambda fn: fn(zones=['inlet'], physics=[]))(solver.settings.results.report.fluxes.mass_flow)",
            "fn, = (solver.settings.results.report.fluxes.mass_flow,)\nfn(zones=['inlet'], physics=[])",
            "[fn] = [solver.settings.results.report.fluxes.mass_flow]\nfn(zones=['inlet'], physics=[])",
            "for fn in [solver.settings.results.report.fluxes.mass_flow]:\n    fn(zones=['inlet'], physics=[])",
            "fns = [solver.settings.results.report.fluxes.mass_flow]\nfns[0](zones=['inlet'], physics=[])",
            "solver.settings.results.report.fluxes['mass_flow'](zones=['inlet'], physics=[])",
            "import functools\nfunctools.partial(solver.settings.results.report.fluxes.mass_flow, physics=[])(zones=['inlet'])",
            "import functools\nfunctools.partial(solver.settings.results.report.fluxes.mass_flow, **{'physics': []})(zones=['inlet'])",
            "import functools\np = functools.partial(solver.settings.results.report.fluxes.mass_flow, zones=['inlet'])\np(physics=[])",
            "def apply_flux(fn):\n    fn(zones=['inlet'], physics=[])\napply_flux(solver.settings.results.report.fluxes.mass_flow)",
            "kw = {}\nkw.setdefault('physics', [])\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nu = kw.update\nu({'physics': []})\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\ndict.update(kw, {'physics': []})\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nalias = kw\nalias['physics'] = []\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nalias = kw\nalias.update({'physics': []})\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "f = lambda fn: fn(zones=['inlet'], physics=[])\nf(solver.settings.results.report.fluxes.mass_flow)",
            "[fn(zones=['inlet'], physics=[]) for fn in [solver.settings.results.report.fluxes.mass_flow]]",
            "list(map(lambda fn: fn(zones=['inlet'], physics=[]), [solver.settings.results.report.fluxes.mass_flow]))",
            "import functools\np = functools.partial(solver.settings.results.report.fluxes.mass_flow, zones=['inlet'])\np.func(physics=[])",
            "import functools\np = functools.partial(solver.settings.results.report.fluxes.mass_flow, zones=['inlet'])\ngetattr(p, 'func')(physics=[])",
            "class Box:\n    fn = solver.settings.results.report.fluxes.mass_flow\nBox.fn(zones=['inlet'], physics=[])",
            "class Box:\n    fn = solver.settings.results.report.fluxes.mass_flow\nb = Box()\nb.fn(zones=['inlet'], physics=[])",
            "kw = {}\nholder = [kw]\nholder[0]['physics'] = []\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nbox = {'inner': kw}\nbox['inner']['physics'] = []\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "def make():\n    def apply(fn):\n        fn(zones=['inlet'], physics=[])\n    return apply\nmake()(solver.settings.results.report.fluxes.mass_flow)",
            "import functools\ndef apply(fn):\n    fn(zones=['inlet'], physics=[])\nfunctools.partial(apply, solver.settings.results.report.fluxes.mass_flow)()",
            "import functools\ndef apply(fn):\n    fn(zones=['inlet'], physics=[])\np = functools.partial(apply, solver.settings.results.report.fluxes.mass_flow)\np()",
            "fns = [solver.settings.results.report.fluxes.mass_flow]\nfns.pop()(zones=['inlet'], physics=[])",
            "fs = [lambda fn: fn(zones=['inlet'], physics=[])]\nfs[0](solver.settings.results.report.fluxes.mass_flow)",
            "fns = [solver.settings.results.report.fluxes.mass_flow] + []\nfns[0](zones=['inlet'], physics=[])",
            "class Box:\n    def __init__(self):\n        self.fn = solver.settings.results.report.fluxes.mass_flow\nBox().fn(zones=['inlet'], physics=[])",
            "box = {}\nbox['cmd'] = solver.settings.results.report.fluxes.mass_flow\nbox['cmd'](zones=['inlet'], physics=[])",
            "box = {}\nbox.setdefault('cmd', solver.settings.results.report.fluxes.mass_flow)\nbox['cmd'](zones=['inlet'], physics=[])",
            "fns = []\nfns.append(solver.settings.results.report.fluxes.mass_flow)\nfns[0](zones=['inlet'], physics=[])",
            "fns = []\nfns.insert(0, solver.settings.results.report.fluxes.mass_flow)\nfns[0](zones=['inlet'], physics=[])",
            "fns = []\nfns += [solver.settings.results.report.fluxes.mass_flow]\nfns[0](zones=['inlet'], physics=[])",
            "fns = [solver.settings.results.report.fluxes.mass_flow]\ng = list(reversed(fns))\ng[0](zones=['inlet'], physics=[])",
            "fn = (lambda: solver.settings.results.report.fluxes.mass_flow)()\nfn(zones=['inlet'], physics=[])",
            "def holder():\n    return [solver.settings.results.report.fluxes.mass_flow]\nholder()[0](zones=['inlet'], physics=[])",
            "import itertools\ndef apply(fn):\n    fn(zones=['inlet'], physics=[])\nlist(itertools.starmap(apply, [[solver.settings.results.report.fluxes.mass_flow]]))",
            "def attach(obj):\n    obj.fn = solver.settings.results.report.fluxes.mass_flow\nattach(b)\nb.fn(zones=['inlet'], physics=[])",
            "setattr(b, 'fn', solver.settings.results.report.fluxes.mass_flow)\nb.fn(zones=['inlet'], physics=[])",
            "fns = []\nadd = fns.append\nadd(solver.settings.results.report.fluxes.mass_flow)\nfns[0](zones=['inlet'], physics=[])",
            "fns = []\ngetattr(fns, 'append')(solver.settings.results.report.fluxes.mass_flow)\nfns[0](zones=['inlet'], physics=[])",
            "def push(dst, fn):\n    dst.append(fn)\nfns = []\npush(fns, solver.settings.results.report.fluxes.mass_flow)\nfns[0](zones=['inlet'], physics=[])",
            "def put(box):\n    box['cmd'] = solver.settings.results.report.fluxes.mass_flow\nbox = {}\nput(box)\nbox['cmd'](zones=['inlet'], physics=[])",
            "cmds = {name: solver.settings.results.report.fluxes.mass_flow for name in ['mass_flow']}\ncmds['mass_flow'](zones=['inlet'], physics=[])",
            "list(map(lambda x: x, [solver.settings.results.report.fluxes.mass_flow]))[0](zones=['inlet'], physics=[])",
            "min([solver.settings.results.report.fluxes.mass_flow], key=lambda f: 0)(zones=['inlet'], physics=[])",
            "max([solver.settings.results.report.fluxes.mass_flow], key=lambda f: 0)(zones=['inlet'], physics=[])",
            "(lambda x: x)(solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "def ident(x):\n    return x\nident(solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "def ident(x):\n    return x\nident(solver.settings.results.report.fluxes).heat_transfer(zones=['wall'], physics=[])",
            "dict(cmd=solver.settings.results.report.fluxes.mass_flow)['cmd'](zones=['inlet'], physics=[])",
            "import collections\ncollections.deque([solver.settings.results.report.fluxes.mass_flow])[0](zones=['inlet'], physics=[])",
            "import itertools\nlist(itertools.repeat(solver.settings.results.report.fluxes.mass_flow, 1))[0](zones=['inlet'], physics=[])",
            "import functools\nfunctools.reduce(lambda a, b: b, [solver.settings.results.report.fluxes.mass_flow])(zones=['inlet'], physics=[])",
            "(solver.settings.results.report.fluxes.mass_flow if True else None)(zones=['inlet'], physics=[])",
            "fn = solver.settings.results.report.fluxes.mass_flow if True else None\nfn(zones=['inlet'], physics=[])",
            "[solver.settings.results.report.fluxes.mass_flow if True else None][0](zones=['inlet'], physics=[])",
            "class Box:\n    pass\nbox = Box()\nbox.cmd = solver.settings.results.report.fluxes.mass_flow if True else None\nbox.cmd(zones=['inlet'], physics=[])",
            "for fn in [solver.settings.results.report.fluxes.mass_flow if True else None]:\n    fn(zones=['inlet'], physics=[])",
            "(solver.settings.results.report.fluxes.mass_flow or None)(zones=['inlet'], physics=[])",
            "(True and solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow or None\npick()(zones=['inlet'], physics=[])",
            "(lambda: solver.settings.results.report.fluxes.mass_flow if True else None)()(zones=['inlet'], physics=[])",
            "(fn := solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "fns = [*(solver.settings.results.report.fluxes.mass_flow,)]\nfns[0](zones=['inlet'], physics=[])",
            "def gen():\n    yield solver.settings.results.report.fluxes.mass_flow\nlist(gen())[0](zones=['inlet'], physics=[])",
            "def gen():\n    yield from [solver.settings.results.report.fluxes.mass_flow]\nlist(gen())[0](zones=['inlet'], physics=[])",
            "def run(fn=solver.settings.results.report.fluxes.mass_flow):\n    fn(zones=['inlet'], physics=[])\nrun()",
            "obj = type('N', (), {'cmd': solver.settings.results.report.fluxes.mass_flow})()\nobj.cmd(zones=['inlet'], physics=[])",
            "{**({'cmd': solver.settings.results.report.fluxes.mass_flow} if True else {})}['cmd'](zones=['inlet'], physics=[])",
            "f = lambda: solver.settings.results.report.fluxes.mass_flow\nf()(zones=['inlet'], physics=[])",
            "fns = [lambda: solver.settings.results.report.fluxes.mass_flow]\nfns[0]()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nalias = pick\nalias()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\ndef make():\n    return pick\nmake()()(zones=['inlet'], physics=[])",
            "import functools\ndef pick():\n    return solver.settings.results.report.fluxes.mass_flow\nfunctools.partial(pick)()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nclass Box:\n    pass\nbox = Box()\nbox.pick = pick\nbox.pick()(zones=['inlet'], physics=[])",
            "def outer():\n    fn = solver.settings.results.report.fluxes.mass_flow\n    def inner():\n        return fn\n    return inner\nouter()()(zones=['inlet'], physics=[])",
            "class Bag:\n    def __getitem__(self, i):\n        return solver.settings.results.report.fluxes.mass_flow\nBag()[0](zones=['inlet'], physics=[])",
            "class Bag:\n    def __call__(self):\n        return solver.settings.results.report.fluxes.mass_flow\nBag()()(zones=['inlet'], physics=[])",
            "class Bag:\n    def __iter__(self):\n        yield solver.settings.results.report.fluxes.mass_flow\nlist(Bag())[0](zones=['inlet'], physics=[])",
            "import collections\nRow = collections.namedtuple('Row', 'cmd')\nRow(solver.settings.results.report.fluxes.mass_flow).cmd(zones=['inlet'], physics=[])",
            "import collections\nRow = collections.namedtuple('Row', 'cmd')\nrow = Row(solver.settings.results.report.fluxes.mass_flow)\nrow.cmd(zones=['inlet'], physics=[])",
            "class Box:\n    def fn(self):\n        return solver.settings.results.report.fluxes.mass_flow\nBox().fn()(zones=['inlet'], physics=[])",
            "class Box:\n    fn = lambda: solver.settings.results.report.fluxes.mass_flow\nBox.fn()(zones=['inlet'], physics=[])",
            "class Box:\n    def __init__(self):\n        self.fn = lambda: solver.settings.results.report.fluxes.mass_flow\nBox().fn()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nfns = [lambda: pick]\nfns[0]()()(zones=['inlet'], physics=[])",
            "from collections import defaultdict\nbox = defaultdict(lambda: solver.settings.results.report.fluxes.mass_flow)\nbox['k'](zones=['inlet'], physics=[])",
            "from collections import defaultdict\ndef pick():\n    return solver.settings.results.report.fluxes.mass_flow\nbox = defaultdict(pick)\nbox['k'](zones=['inlet'], physics=[])",
            "import collections\ndef pick():\n    return solver.settings.results.report.fluxes.mass_flow\nRow = collections.namedtuple('Row', 'cmd')\nRow(pick).cmd()(zones=['inlet'], physics=[])",
            "class Box:\n    def fn(self):\n        return solver.settings.results.report.fluxes.mass_flow\ngetattr(Box(), 'fn')()(zones=['inlet'], physics=[])",
            "def gen():\n    yield lambda: solver.settings.results.report.fluxes.mass_flow\nlist(gen())[0]()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nclass Bag:\n    def __getitem__(self, i):\n        return pick\nBag()[0]()(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nclass Bag:\n    def __call__(self):\n        return pick\nBag()()()(zones=['inlet'], physics=[])",
            "class Bag:\n    def __iter__(self):\n        yield lambda: solver.settings.results.report.fluxes.mass_flow\nlist(Bag())[0]()(zones=['inlet'], physics=[])",
            "import itertools\nlist(itertools.repeat(lambda: solver.settings.results.report.fluxes.mass_flow, 1))[0]()(zones=['inlet'], physics=[])",
            "fns = [lambda: solver.settings.results.report.fluxes.mass_flow for _ in [0]]\nfns[0]()(zones=['inlet'], physics=[])",
            "for fn in [lambda: solver.settings.results.report.fluxes.mass_flow]:\n    fn()(zones=['inlet'], physics=[])",
            "def apply(fn):\n    fn()(zones=['inlet'], physics=[])\napply(lambda: solver.settings.results.report.fluxes.mass_flow)",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\n(pick if True else len)()(zones=['inlet'], physics=[])",
            "list({lambda: solver.settings.results.report.fluxes.mass_flow})[0]()(zones=['inlet'], physics=[])",
        ):
            with self.subTest(code=code):
                violations = contract_violations(code)
                self.assertEqual([c for c, _ in violations], ["flux_physics_argument"])
                err = contract_error(code)
                self.assertIsNotNone(err)
                self.assertEqual(err.error_code, "flux_physics_argument")
        self.assertEqual(
            contract_violations(
                "solver.settings.results.report.fluxes.mass_flow(**{'boundaries': ['inlet']})"
            ),
            [("flux_argument", "mass_flow takes zones=, not surface_names or boundaries.")],
        )
        for allowed in (
            "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], write_to_file=False)",
            "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **{'write_to_file': False})",
            "kw = {'write_to_file': False}\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nkw['write_to_file'] = False\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {}\nalias = kw\nalias['write_to_file'] = False\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw)",
            "kw = {'write_to_file': False}\nkw2 = {**kw}\nsolver.settings.results.report.fluxes.mass_flow(zones=['inlet'], **kw2)",
            "box = {}\nbox['cmd'] = solver.settings.results.report.fluxes.mass_flow\nbox['cmd'](zones=['inlet'], write_to_file=False)",
            "import itertools\ndef apply(fn):\n    fn(zones=['inlet'], physics=[])\nitertools.starmap(apply, [[solver.settings.results.report.fluxes.mass_flow]])",
            "cmds = {name: solver.settings.results.report.fluxes.mass_flow for name in ['mass_flow']}\ncmds['mass_flow'](zones=['inlet'], write_to_file=False)",
            "list(map(lambda x: x, [solver.settings.results.report.fluxes.mass_flow]))[0](zones=['inlet'], write_to_file=False)",
            "min([solver.settings.results.report.fluxes.mass_flow], key=lambda f: 0)(zones=['inlet'], write_to_file=False)",
            "dict(cmd=solver.settings.results.report.fluxes.mass_flow)['cmd'](zones=['inlet'], write_to_file=False)",
            "(lambda x: x)(solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], write_to_file=False)",
            "(lambda fn: fn(zones=['inlet'], write_to_file=False))(solver.settings.results.report.fluxes.mass_flow)",
            "f = lambda fn: fn(zones=['inlet'], write_to_file=False)\nf(solver.settings.results.report.fluxes.mass_flow)",
            "def make():\n    def apply(fn):\n        fn(zones=['inlet'], write_to_file=False)\n    return apply\nmake()(solver.settings.results.report.fluxes.mass_flow)",
            "(solver.settings.results.report.fluxes.mass_flow if False else None)(zones=['inlet'], physics=[])",
            "(True or solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "(solver.settings.results.report.fluxes.mass_flow and len)(zones=['inlet'], physics=[])",
            "(len or solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], physics=[])",
            "def run(fn=solver.settings.results.report.fluxes.mass_flow):\n    fn(zones=['inlet'], write_to_file=False)\nrun()",
            "def run(fn=solver.settings.results.report.fluxes.mass_flow):\n    fn(zones=['inlet'], physics=[])\nrun(len)",
            "(fn := solver.settings.results.report.fluxes.mass_flow)(zones=['inlet'], write_to_file=False)",
            "obj = type('N', (), {'cmd': solver.settings.results.report.fluxes.mass_flow})()\nobj.cmd(zones=['inlet'], write_to_file=False)",
            "def gen():\n    yield solver.settings.results.report.fluxes.mass_flow\nlist(gen())[0](zones=['inlet'], write_to_file=False)",
            "fns = [*(solver.settings.results.report.fluxes.mass_flow,)]\nfns[0](zones=['inlet'], write_to_file=False)",
            "type('N', (), {'n': 1})",
            "f = lambda: len\nf()(zones=['inlet'], physics=[])",
            "def pick():\n    return len\nalias = pick\nalias()(zones=['inlet'], physics=[])",
            "f = lambda: solver.settings.results.report.fluxes.mass_flow\nf()(zones=['inlet'], write_to_file=False)",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\npick(physics=[])",
            "import collections\nRow = collections.namedtuple('Row', 'cmd')\nRow(len).cmd(zones=['inlet'], physics=[])",
            "import collections\nRow = collections.namedtuple('Row', 'cmd')\nRow(solver.settings.results.report.fluxes.mass_flow).index(zones=['inlet'], physics=[])",
            "class Bag:\n    def __getitem__(self, i):\n        return len\nBag()[0](zones=['inlet'], physics=[])",
            "class Bag:\n    def __call__(self):\n        return len\nBag()()(zones=['inlet'], physics=[])",
            "class Bag:\n    def __iter__(self):\n        yield len\nlist(Bag())[0](zones=['inlet'], physics=[])",
            "class Bag:\n    def __getitem__(self, i):\n        return solver.settings.results.report.fluxes.mass_flow\nBag()[0](zones=['inlet'], write_to_file=False)",
            "class Box:\n    def fn(self):\n        return solver.settings.results.report.fluxes.mass_flow\nBox().fn(zones=['inlet'], physics=[])",
            "def pick():\n    return solver.settings.results.report.fluxes.mass_flow\nfns = [lambda: pick]\nfns[0](zones=['inlet'], physics=[])",
            "from collections import defaultdict\nbox = defaultdict(lambda: len)\nbox['k'](zones=['inlet'], physics=[])",
            "class Box:\n    def fn(self):\n        return solver.settings.results.report.fluxes.mass_flow\ngetattr(Box(), 'fn')(zones=['inlet'], physics=[])",
            "def apply(fn):\n    fn()(zones=['inlet'], physics=[])\napply(lambda: len)",
            "class Box:\n    def fn(self):\n        return solver.settings.results.report.fluxes.mass_flow\nBox().fn()(zones=['inlet'], write_to_file=False)",
            "for fn in [lambda: len]:\n    fn()(zones=['inlet'], physics=[])",
            "def pick():\n    return len\n(pick if True else len)()(zones=['inlet'], physics=[])",
        ):
            self.assertEqual(contract_violations(allowed), [])

    def test_compute_boundary_flux_description_documents_prefer_file_and_receipts(self):
        from pyfluent_mcp_compat.tools import companion_domain_tools

        flux_tool = next(t for t in companion_domain_tools() if t.spec.name == "compute_boundary_flux")
        desc = flux_tool.spec.description
        self.assertIn("prefer_file=False", desc)
        self.assertIn("prefer_file=True", desc)
        self.assertIn("file_name", desc)
        self.assertIn("flux_stdout", desc)
        self.assertIn("flux_file", desc)
        self.assertIn("precision='double'", desc)
        self.assertNotIn("Never passes physics, boundaries, current_domain, or file_name", desc)

    def test_unavailable_ansys_imports_are_rejected_with_route_hint(self):
        cases = (
            ("import ansys.dpf.core as dpf", ".venv-dpf"),
            ("from ansys.workbench.core import launch_workbench", ".venv-workbench"),
            ("import ansys.fluent.visualization", "render_case_figure"),
            ("from ansys import dpf", ".venv-dpf"),
        )
        for code, expected_hint in cases:
            with self.subTest(code=code):
                violations = contract_violations(code)
                self.assertEqual([c for c, _ in violations], ["unavailable_ansys_import"])
                self.assertIn(expected_hint, violations[0][1])
                err = contract_error(code)
                self.assertIsNotNone(err)
                self.assertEqual(err.error_code, "unavailable_ansys_import")
        for allowed in (
            "import ansys.fluent.core as pyfluent",
            "from ansys.fluent.core import FluentVersion",
        ):
            with self.subTest(allowed=allowed):
                self.assertEqual(contract_violations(allowed), [])

    def test_contract_rule_catalog_covers_all_rules_and_scopes(self):
        catalog = contract_rule_catalog()
        by_id = {entry["rule_id"]: entry for entry in catalog}
        expected_ids = {
            "workflow_argument_cache",
            "flux_argument",
            "flux_physics_argument",
            "workflow_add_child_noop",
            "unavailable_ansys_import",
            "meshing_filename_casing",
            "boi_size_relative_length_no",
            "meshing_buffer_layers_unprobed",
            "meshing_modify_refinement_trap",
            "d2_surface_integral_none_return",
            "d1_flux_report_known_defect",
        }
        self.assertEqual(set(by_id), expected_ids)
        for entry in catalog:
            self.assertIn(entry["kind"], {"violation", "warning"})
            self.assertIn(entry["scope"], {"local_v242_sp0", "hard_boundary", "upstream_mcp"})
            self.assertIsInstance(entry["removable_if_upstream_fixed"], bool)
            self.assertGreaterEqual(len(entry["keywords"]), 2)

    def test_advisory_warnings_cover_filename_d2_and_d1(self):
        filename = 'task._task.Arguments.update_dict({"file_name": "a.step"})'
        violations = contract_violations(filename)
        self.assertEqual([code for code, _ in violations], ["meshing_filename_casing"])
        err = contract_error(filename)
        self.assertIsNotNone(err)
        self.assertEqual(err.error_code, "meshing_filename_casing")
        self.assertEqual(
            contract_violations('task._task.Arguments.set_state({"FileName": "a.step"})'),
            [],
        )
        code = (
            'r = solver.settings.results.report.surface_integrals.mass_flow_rate(surface_names=["inlet"])\n'
            'solver.settings.results.report.fluxes.mass_flow(domain="mixture", zones=["inlet"])\n'
        )
        warnings = contract_warnings(code)
        joined = "\n".join(warnings)
        self.assertNotIn("meshing_filename_casing", joined)
        self.assertIn("d2_surface_integral_none_return", joined)
        self.assertIn("d1_flux_report_known_defect", joined)

    def test_meshing_boi_buffer_layers_and_modify_refinement_rules(self):
        bad_boi_str = 'task._task.Arguments.set_state({"BoundingBoxObject": {"SizeRelativeLength": "no"}})'
        bad_boi_bool = (
            'payload = {"CreationMethod": "Box", "BoundingBoxObject": {"SizeRelativeLength": False}}\n'
            'task._task.Arguments.update_dict(payload)'
        )
        for bad in (bad_boi_str, bad_boi_bool):
            self.assertEqual([c for c, _ in contract_violations(bad)], ["boi_size_relative_length_no"])
        good_boi = 'task._task.Arguments.set_state({"BoundingBoxObject": {"SizeRelativeLength": "Directly specify coordinates"}})'
        self.assertEqual(contract_violations(good_boi), [])

        unprobed_buf = 'vol_task._task.Arguments.set_state({"VolumeFillControls": {"HexMaxCellLength": 0.5, "BufferLayers": 3}})'
        probed_buf = (
            'ok = vol_task.Arguments.VolumeFillControls.BufferLayers.is_active()\n'
            'vol_task._task.Arguments.set_state({"VolumeFillControls": {"HexMaxCellLength": 0.5, "BufferLayers": 3}})'
        )
        self.assertIn("meshing_buffer_layers_unprobed", "\n".join(contract_warnings(unprobed_buf)))
        self.assertNotIn("meshing_buffer_layers_unprobed", "\n".join(contract_warnings(probed_buf)))

        trap_code = 'cand_name = "modify_mesh_refinement"'
        self.assertIn("meshing_modify_refinement_trap", "\n".join(contract_warnings(trap_code)))


class DescribePathD3FixTest(unittest.IsolatedAsyncioTestCase):
    async def test_lowercase_command_kind_populates_command_arguments(self):
        path = "results/report/surface_integrals/mass_flow_rate"

        async def upstream_stub(backend, *, paths, include_template=True, include_command_arguments=True):
            del backend, include_template, include_command_arguments
            return {
                "connected": True,
                "status": "ok",
                "results": {
                    paths[0]: {
                        "path": paths[0],
                        "kind": "command",
                        "exists": True,
                        "is_active": True,
                        "command_arguments": None,
                        "template": None,
                    }
                },
            }

        tool = _wrap_describe_path(
            DomainTool(
                spec=DomainToolSpec(name="describe_path", description="stub"),
                handler=upstream_stub,
                requires_live_session=True,
            )
        )
        backend = AsyncMock()
        backend.get_command_arguments.return_value = {"arguments": {"surface_names": {"type": "list"}}}

        result = await tool.handler(backend, paths=[path], include_command_arguments=True)
        entry = result["results"][path]
        self.assertEqual(entry["command_arguments"], {"arguments": {"surface_names": {"type": "list"}}})
        self.assertEqual(entry["command_arguments_source"], "compat_get_command_arguments")
        backend.get_command_arguments.assert_awaited_once_with(path)

    async def test_lowercase_named_object_populates_template_and_fail_soft_errors(self):
        path = "setup/boundary_conditions/velocity_inlet"

        async def upstream_stub(backend, *, paths, include_template=True, include_command_arguments=True):
            del backend, include_template, include_command_arguments
            return {
                "connected": True,
                "status": "ok",
                "results": {
                    paths[0]: {
                        "path": paths[0],
                        "kind": "named_object_container",
                        "exists": True,
                        "is_active": True,
                        "command_arguments": None,
                        "template": None,
                    }
                },
            }

        tool = _wrap_describe_path(
            DomainTool(
                spec=DomainToolSpec(name="describe_path", description="stub"),
                handler=upstream_stub,
                requires_live_session=True,
            )
        )
        backend = AsyncMock()
        backend.describe_named_object_template.side_effect = RuntimeError("probe hiccup")

        result = await tool.handler(backend, paths=[path], include_template=True)
        entry = result["results"][path]
        self.assertIsNone(entry["template"])
        self.assertIn("RuntimeError: probe hiccup", entry["template_error"])


class ListFieldsEmptyNoteTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_field_note_does_not_authorize_initialization(self):
        async def upstream_stub(backend, *, scope="any"):
            del backend, scope
            return {
                "connected": True,
                "fields": [],
                "note": (
                    "no field info available (data may not be loaded). "
                    "This is NOT a blocker — proceed and queue "
                    "`solution.initialization.hybrid_initialize` as a prerequisite. "
                    "do not stop after initialize."
                ),
            }

        tool = _wrap_list_fields(
            DomainTool(
                spec=DomainToolSpec(name="list_fields", description="stub"),
                handler=upstream_stub,
                requires_live_session=True,
            )
        )
        result = await tool.handler(object(), scope="any")
        self.assertEqual(result["fields"], [])
        self.assertNotIn("hybrid_initialize", result["note"])
        self.assertNotIn("not a blocker", result["note"].lower())
        self.assertIn("does not authorize initialization", result["note"])

    async def test_disconnected_note_is_left_unchanged(self):
        async def upstream_stub(backend, *, scope="any"):
            del backend, scope
            return {"connected": False, "fields": [], "note": "live session required to list solver fields"}

        tool = _wrap_list_fields(
            DomainTool(
                spec=DomainToolSpec(name="list_fields", description="stub"),
                handler=upstream_stub,
                requires_live_session=True,
            )
        )
        result = await tool.handler(object(), scope="cell")
        self.assertEqual(result["note"], "live session required to list solver fields")



if __name__ == "__main__":
    unittest.main()
