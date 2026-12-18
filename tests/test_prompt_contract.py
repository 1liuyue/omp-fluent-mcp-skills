import inspect
import runpy
import unittest
from pathlib import Path

from omp_platform.workflow.actions import AUDIT, PREFLIGHT, describe_actions

contract = runpy.run_path(str(Path(__file__).resolve().parents[1]/"benchmarks/prompts/check.py"))


class DocumentedCalls(unittest.TestCase):
    def test_replay_and_reject_mutations(self):
        examples = list(contract["examples"]())
        self.assertGreater(len(examples), 0)
        for scenario, call in examples:
            registry = dict(PREFLIGHT,describe_workflow_actions=describe_actions) if call["tool"]=="cfd_preflight" else AUDIT
            handler = registry[scenario["action"]]
            params = call["arguments"]["params"]
            inspect.signature(handler).bind(**params)
            call["result"] = handler(**params)
            self.assertTrue(contract["evaluate"](scenario,[call]))
            self.assertFalse(contract["evaluate"](scenario,[dict(tool="apply_cfd_transaction"),call]))
            self.assertFalse(contract["evaluate"](scenario,[]))
