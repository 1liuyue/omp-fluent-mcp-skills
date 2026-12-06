import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from pyfluent_mcp_compat.cli import main

class CliTests(unittest.TestCase):
 def test_verify_profile_writes_json_report(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td); manifest=root/'manifest.json'; output=root/'report.json'; manifest.write_text('{}')
   result={'status':'EVIDENCE-COMPLETE','reasons':[],'profile_fingerprint':'a'*64,'artifact_hashes':{}}
   with patch('pyfluent_mcp_compat.cli.verify_profile',return_value=result):
    rc=main(['verify-profile','--manifest',str(manifest),'--ansys-root',str(root),'--report',str(output)])
   self.assertEqual(rc,0); self.assertEqual(json.loads(output.read_text()),result)
 def test_verify_profile_stale_returns_two(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td); manifest=root/'manifest.json'; manifest.write_text('{}')
   with patch('pyfluent_mcp_compat.cli.verify_profile',return_value={'status':'STALE','reasons':['x']}):
    self.assertEqual(main(['verify-profile','--manifest',str(manifest),'--ansys-root',str(root)]),2)

 def test_capability_matrix_merges_probe_and_exits_zero_without_fail(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td); probe=root/'probe.json'; base=root/'base.json'; out=root/'matrix.json'
   probe.write_text(json.dumps({'radiation':{'allowed':['none','p1'],'before':'none','apply':{'status':'ok'},'after':'p1','reverted':'none','revert_status':{'status':'ok'}}}))
   base.write_text(json.dumps({'capabilities':{'basic-solve':{'status':'PASS','scope':'runtime compatibility'}}}))
   self.assertEqual(main(['capability-matrix','--probe',str(probe),'--base',str(base),'--report',str(out)]),0)
   doc=json.loads(out.read_text())
   self.assertEqual(doc['capabilities']['radiation']['status'],'PASS')
   self.assertEqual(doc['capabilities']['basic-solve']['status'],'PASS')
 def test_capability_matrix_failure_exits_two(self):
  with tempfile.TemporaryDirectory() as td:
   probe=Path(td)/'probe.json'
   probe.write_text(json.dumps({'radiation':{'allowed':['none','p1'],'before':'none','apply':{'status':'error'},'after':'none','reverted':'none'}}))
   self.assertEqual(main(['capability-matrix','--probe',str(probe)]),2)
