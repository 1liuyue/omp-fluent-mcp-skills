from __future__ import annotations
import argparse,asyncio,json,os,re
from importlib import metadata
from pathlib import Path
from .discovery import discover_environment
from .profile import package_versions, runtime_facts, verify_profile
from .live_profile import verify_profile_live
from .capabilities import merge_matrix,statuses_from_probe

def _parser():
 p=argparse.ArgumentParser(prog='omp-pyfluent-compat'); sub=p.add_subparsers(dest='command')
 v=sub.add_parser('verify-profile', help='Fingerprint check only. Exit 0 is JSON status EVIDENCE-COMPLETE when the install matches the manifest, and limitations are copied from it. Not a gate PASS or official support.'); v.add_argument('--manifest',default=os.getenv('OMP_PYFLUENT_PROFILE_MANIFEST','')); v.add_argument('--ansys-root',default=os.getenv('AWP_ROOT242','')); v.add_argument('--report',default='')
 m=sub.add_parser('capability-matrix'); m.add_argument('--probe',required=True); m.add_argument('--base',default=''); m.add_argument('--report',default='')
 live=sub.add_parser('verify-profile-live', help='Licensed read-only probe: two owned sessions read the source mesh and compare settings/field observations without any Fluent Write. Exit 0 is JSON status EVIDENCE-COMPLETE, not a gate PASS.'); live.add_argument('--mesh',required=True); live.add_argument('--run-dir',required=True); live.add_argument('--product-version',default='24.2'); live.add_argument('--iterations',type=int,default=5); live.add_argument('--report',default='')
 p.add_argument('--ansys-root',default=os.getenv('AWP_ROOT242',''));p.add_argument('--generated-root',default='');p.add_argument('--profile-manifest',default=os.getenv('OMP_PYFLUENT_PROFILE_MANIFEST',''));p.add_argument('--legacy-verified',action='store_true');return p

def _runtime(root:Path):
 return runtime_facts(root)

def _packages():
 return package_versions()

def main(argv=None):
 args=_parser().parse_args(argv)
 if args.command=='verify-profile':
  if not args.manifest or not args.ansys_root: raise SystemExit('--manifest and --ansys-root are required')
  result=verify_profile(Path(args.manifest),runtime=_runtime(Path(args.ansys_root.strip('"'))),packages=_packages(),require_recorded_fingerprint=True)
  if args.report:
   path=Path(args.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
  print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['status']=='EVIDENCE-COMPLETE' else 2
 if args.command=='capability-matrix':
  probe=json.loads(Path(args.probe).read_text(encoding='utf-8'))
  base=json.loads(Path(args.base).read_text(encoding='utf-8')) if args.base else {}
  doc=merge_matrix(base,statuses_from_probe(probe))
  if args.report:
   path=Path(args.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(doc,ensure_ascii=False,indent=2),encoding='utf-8')
  print(json.dumps(doc,ensure_ascii=False,indent=2))
  return 0 if all(v.get('status')!='FAIL' for v in doc['capabilities'].values()) else 2
 if args.command=='verify-profile-live':
  result=asyncio.run(verify_profile_live(mesh=Path(args.mesh),run_dir=Path(args.run_dir),product_version=args.product_version,iterations=args.iterations))
  if args.report:
   path=Path(args.report);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
  print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['status']=='EVIDENCE-COMPLETE' else 2
 if not args.ansys_root: raise SystemExit('--ansys-root is required when AWP_ROOT242 is unset')
 if args.generated_root: generated=Path(args.generated_root)
 else:
  import ansys.fluent.core as pyfluent
  generated=Path(pyfluent.__file__).resolve().parent/'generated'
 report=discover_environment(ansys_root=Path(args.ansys_root.strip('"')),generated_root=generated,legacy_verified=args.legacy_verified,profile_manifest=Path(args.profile_manifest) if args.profile_manifest else None)
 print(json.dumps(report.to_dict(),ensure_ascii=False,indent=2));return 0 if report.verdict=='supported' else 2
if __name__=='__main__': raise SystemExit(main())
