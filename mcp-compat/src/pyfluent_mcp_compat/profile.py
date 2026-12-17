from __future__ import annotations
import hashlib, json, re
from pathlib import Path
from typing import Mapping

from .error_receipt import error_envelope, recovery_directive

def _sha(path: Path) -> str:
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()

def verify_profile(
    manifest_path: Path,
    *,
    runtime: Mapping[str, object],
    packages: Mapping[str, str],
    require_recorded_fingerprint: bool = False,
) -> dict[str, object]:
    manifest=json.loads(manifest_path.read_text(encoding='utf-8')); reasons=[]; root=manifest_path.parent
    source=manifest.get('source',{}); client=manifest.get('client',{}); artifacts=manifest.get('artifacts',{})
    for key in ('product_version','service_pack','build_id'):
        if source.get(key)!=runtime.get(key): reasons.append(f'runtime-mismatch:{key}')
    for key,value in client.items():
        if key in packages and packages.get(key)!=value: reasons.append(f'package-mismatch:{key}')
    hashes={}
    for name,relative in artifacts.items():
        if name=='codegen_root' or not isinstance(relative,str): continue
        path=(root/relative).resolve()
        if not path.is_file(): reasons.append(f'artifact-missing:{name}'); continue
        hashes[name]=_sha(path)
    recorded=manifest.get('fingerprint',{}).get('artifacts',{})
    for name,value in recorded.items():
        if hashes.get(name)!=value: reasons.append(f'artifact-hash-mismatch:{name}')
    if require_recorded_fingerprint:
        for name in hashes:
            if name not in recorded:
                reasons.append(f'artifact-hash-missing:{name}')
    material=json.dumps({'source':source,'client':client,'verification':manifest.get('verification',{}),'artifacts':hashes},sort_keys=True,separators=(',',':')).encode()
    fingerprint=hashlib.sha256(material).hexdigest()
    recorded_profile=manifest.get('fingerprint',{}).get('profile')
    if require_recorded_fingerprint and not recorded_profile:
        reasons.append('profile-fingerprint-missing')
    elif recorded_profile and recorded_profile!=fingerprint and not any(r.startswith('artifact-hash-mismatch:') for r in reasons):
        reasons.append('profile-fingerprint-mismatch')
    limitations=manifest.get('limitations'); limitations=limitations if isinstance(limitations, list) else []
    return {'status':'EVIDENCE-COMPLETE' if not reasons else 'STALE','verdict_scope':'fingerprint match; not a gate PASS or official support','limitations':limitations,'reasons':reasons,'profile_id':manifest.get('profile_id'),'operating_mode':manifest.get('operating_mode'),'mutations_allowed':bool(manifest.get('mutations_allowed')) and not reasons,'artifact_hashes':hashes,'profile_fingerprint':fingerprint}


def runtime_facts(ansys_root: Path) -> dict[str, object]:
    sp = ansys_root / "installer/splevel.txt"
    build = ansys_root / "fluent/FLUENT.Build.win64"
    text = build.read_text(errors="replace") if build.is_file() else ""
    build_id = re.search(r"Build\s+Id:\s*(\d+)", text, re.I)
    ver = re.search(r"v(\d{3})", ansys_root.name, re.I)
    compact = ver.group(1) if ver else ""
    return {
        "product_version": f"{int(compact[:2])}.{int(compact[2])}.0" if len(compact) == 3 else "unknown",
        "service_pack": int(sp.read_text().strip()) if sp.is_file() else None,
        "build_id": build_id.group(1) if build_id else None,
    }


def package_versions() -> dict[str, str]:
    from importlib import metadata  # lazy: importlib.metadata costs ~115 ms at startup

    out: dict[str, str] = {}
    for name in ("ansys-fluent-core", "ansys-fluent-mcp", "ansys-api-fluent"):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = "missing"
    return out


def connect_gate(
    manifest_path: Path,
    *,
    ansys_root: Path,
    packages: Mapping[str, str],
    allow_stale: bool = False,
    runtime: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """Block launches when the validated profile no longer matches this install."""
    if allow_stale:
        return None
    if not Path(manifest_path).is_file():
        return error_envelope(
            error_code="profile_missing",
            message=f"configured profile manifest does not exist: {manifest_path}",
            error_class="configuration",
            recovery=recovery_directive(
                "fix_arguments",
                hint="point OMP_PYFLUENT_PROFILE_MANIFEST at an existing profile manifest",
            ),
        )
    facts = runtime if runtime is not None else runtime_facts(Path(ansys_root))
    result = verify_profile(
        Path(manifest_path),
        runtime=facts,
        packages=packages,
        require_recorded_fingerprint=True,
    )
    if result["status"] == "EVIDENCE-COMPLETE":
        return None
    return error_envelope(
        error_code="profile_stale",
        message=(
            "profile validation failed; set OMP_PYFLUENT_ALLOW_STALE_PROFILE=1 only after "
            "reviewing the reasons, or regenerate the profile"
        ),
        error_class="configuration",
        recovery=recovery_directive(
            "fix_arguments",
            hint="regenerate the profile or explicitly allow a reviewed stale profile",
        ),
        reasons=result["reasons"],
        profile_fingerprint=result["profile_fingerprint"],
    )
