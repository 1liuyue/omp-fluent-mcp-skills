from __future__ import annotations
from pathlib import Path
from typing import Any,Callable
from .backend import CompatPyFluentBackend

async def _call(backend,code):
 v=await backend.validate_code(code)
 if v.status!='ok':raise RuntimeError(f'validation failed: {v.error_code}: {v.message}')
 r=await backend.run_code(code)
 if r.status!='ok':raise RuntimeError(f'execution failed: {r.error_code}: {r.stderr}')
 return r

async def verify_profile_live(*,mesh:Path,run_dir:Path,product_version:str,iterations:int=5,backend_factory:Callable[[],Any]=CompatPyFluentBackend)->dict[str,Any]:
 run_dir.mkdir(parents=True,exist_ok=True);checkpoints=run_dir/'checkpoints';checkpoints.mkdir(exist_ok=True);case=checkpoints/'profile-smoke.cas.h5';data=checkpoints/'profile-smoke.dat.h5'
 result={'status':'FAIL','mesh':str(mesh),'iterations':iterations}
 first=backend_factory()
 try:
  c=await first.connect(product_version=product_version,dimension=3,precision='double',processor_count=1,ui_mode='no_gui',cwd=str(run_dir))
  if c.status!='ok':raise RuntimeError(c.message or 'connect failed')
  await _call(first,f"solver.settings.file.read_case(file_name=r'{mesh}')")
  before=(await first.get_state(paths=['mesh.check_verbosity']))['mesh.check_verbosity'];changed=1 if before!=1 else 0
  await _call(first,f'solver.settings.mesh.check_verbosity = {changed}')
  after=(await first.get_state(paths=['mesh.check_verbosity']))['mesh.check_verbosity']
  await _call(first,f'solver.settings.mesh.check_verbosity = {before}')
  restored=(await first.get_state(paths=['mesh.check_verbosity']))['mesh.check_verbosity']==before;applied=after==changed
  await _call(first,'solver.settings.solution.initialization.hybrid_initialize()')
  await _call(first,f'solver.settings.solution.run_calculation.iterate(iter_count={iterations})')
  pressure=(await _call(first,"__return__ = solver.fields.field_data.scalar_fields.range('pressure')")).return_value
  await _call(first,f"solver.settings.file.write_case_data(file_name=r'{case}')")
  result['mutation']={'before':before,'after':after,'applied':applied,'restored':restored};result['solve']={'pressure_range':pressure};result['outputs']={'case':str(case),'data':str(data)}
 finally:await first.disconnect()
 second=backend_factory()
 try:
  c=await second.connect(product_version=product_version,dimension=3,precision='double',processor_count=1,ui_mode='no_gui',cwd=str(run_dir))
  if c.status!='ok':raise RuntimeError(c.message or 'reconnect failed')
  await _call(second,f"solver.settings.file.read_case(file_name=r'{case}')")
  await _call(second,f"solver.settings.file.read_data(file_name=r'{data}')")
  reloaded=(await _call(second,"__return__ = solver.fields.field_data.scalar_fields.range('pressure')")).return_value
  result['reload']={'pressure_range':reloaded};result['status']='EVIDENCE-COMPLETE' if applied and restored and pressure==reloaded else 'FAIL';result['verdict_scope']='mechanical qualification; not a gate PASS'
 finally:await second.disconnect()
 return result
