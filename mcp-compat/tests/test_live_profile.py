import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from pyfluent_mcp_compat.live_profile import verify_profile_live

class FakeBackend:
 instances=[]
 def __init__(self): self.values={'mesh.check_verbosity':0};self.closed=False;self.__class__.instances.append(self)
 async def connect(self,**kwargs): return SimpleNamespace(status='ok',endpoint='fake')
 async def validate_code(self,code): return SimpleNamespace(status='ok',error_code=None,message='ok')
 async def run_code(self,code):
  if 'check_verbosity = 1' in code:self.values['mesh.check_verbosity']=1
  if 'check_verbosity = 0' in code:self.values['mesh.check_verbosity']=0
  if "scalar_fields.range('pressure')" in code:return SimpleNamespace(status='ok',error_code=None,return_value=[1.0,2.0],stderr='')
  return SimpleNamespace(status='ok',error_code=None,return_value=None,stderr='')
 async def get_state(self,*,paths,key=None): return {paths[0]:self.values[paths[0]]}
 async def disconnect(self):self.closed=True

class LiveProfileTests(unittest.IsolatedAsyncioTestCase):
 async def test_live_verifier_runs_save_and_fresh_reload(self):
  FakeBackend.instances=[]
  with tempfile.TemporaryDirectory() as td:
   mesh=Path(td)/'mesh.msh.h5';mesh.write_bytes(b'x')
   result=await verify_profile_live(mesh=mesh,run_dir=Path(td)/'run',product_version='24.2',iterations=2,backend_factory=FakeBackend)
  self.assertEqual(result['status'],'EVIDENCE-COMPLETE');self.assertEqual(result['verdict_scope'],'mechanical qualification; not a gate PASS');self.assertTrue(result['mutation']['applied']);self.assertEqual(result['mutation']['after'],1);self.assertTrue(result['mutation']['restored']);self.assertEqual(result['reload']['pressure_range'],[1.0,2.0]);self.assertEqual(len(FakeBackend.instances),2);self.assertTrue(all(x.closed for x in FakeBackend.instances))

 async def test_ignored_verbosity_write_is_not_evidence_complete(self):
  class NoOpBackend(FakeBackend):
   async def run_code(self,code):
    if "scalar_fields.range('pressure')" in code:return SimpleNamespace(status='ok',error_code=None,return_value=[1.0,2.0],stderr='')
    return SimpleNamespace(status='ok',error_code=None,return_value=None,stderr='')
  FakeBackend.instances=[]
  with tempfile.TemporaryDirectory() as td:
   mesh=Path(td)/'mesh.msh.h5';mesh.write_bytes(b'x')
   result=await verify_profile_live(mesh=mesh,run_dir=Path(td)/'run',product_version='24.2',iterations=2,backend_factory=NoOpBackend)
  self.assertEqual(result['status'],'FAIL');self.assertFalse(result['mutation']['applied']);self.assertEqual(result['mutation']['after'],0);self.assertTrue(result['mutation']['restored'])
