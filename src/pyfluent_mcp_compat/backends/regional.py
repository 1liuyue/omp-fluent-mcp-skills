"""SP0 setup-only qualification: bind the mesh, apply physics, reload and re-read."""
from __future__ import annotations

import hashlib
import math

import h5py

from omp_platform.post.cff_pair import _scalar
from omp_platform.post.connectivity import check_contact_pair, nci_zones, zone_ranges, zone_table
from omp_platform.post.contact import Contact, resolve_contacts
from omp_platform.post.regional_mesh import FACE_TYPES
from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file
from .shared_setup import _verify_cells, configure_settings as _settings


def _topology(path, source, settings, *, initial=False):
    """Build all bindings and area integrals in one open of this immutable snapshot."""
    with h5py.File(path, 'r') as case:
        mesh = case['meshes/1']
        count = _scalar(mesh.attrs['cellCount'])
        if (_scalar(mesh.attrs['dimension']) != source['dimension'] or count <= 0
                or source.get('cell_count') not in (None, count)):
            raise ValueError('regional_mesh_size_mismatch')
        cells = zone_table(mesh, 'cells', ('id', 'zoneType', 'minId', 'maxId'))
        faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'c0', 'c1', 'shadowZoneId'))
        spans = zone_ranges(mesh)
        walls = _bind_mesh(mesh, cells, faces, spans, count, settings, source.get('planar_depth_m', 1.), initial)
    return dict(cells=cells, faces=faces, cell_count=count), walls, spans


def _paired_walls(settings, cells, faces):
    """Resolve solver-generated shadow names only through reciprocal, frozen region bindings."""
    by_id = {face['id']: name for name, face in faces.items()}
    reserved = set(settings['faces']) | set(settings['interfaces'])
    pairs = {}
    for name, bc in settings['faces'].items():
        if 'shadow_owner' not in bc:
            continue
        face = faces[name]
        shadow = by_id.get(face['shadowZoneId'])
        if (bc['kind'] != 'wall' or not shadow or shadow in reserved or shadow in pairs.values()
                or bc['zone_id'] not in (None, face['id'])):
            raise ValueError('regional_wall_shadow_missing_or_ambiguous:' + name)
        check_contact_pair(faces, name, shadow, cells[bc['owner']]['id'], cells[bc['shadow_owner']]['id'],
                           nonconformal=False)
        pairs[name] = shadow
    return pairs


def runtime_settings(settings, topology, interface_walls):
    """Rebuild zone bindings and signed interior flux conventions on setup and resume."""
    faces, cells = topology['faces'], topology['cells']
    pairs = _paired_walls(settings, cells, faces)
    result = dict(settings, interface_walls=interface_walls)
    if pairs:
        result['wall_shadows'] = pairs
    if 'regional' in settings:
        signs = {binding['role']: (1 if faces[name]['c0'] == cells[binding['owner']]['id'] else -1)
                 for name, binding in settings['interfaces'].items() if binding['kind'] == 'fluid-continuity'}
        result['regional'] = dict(settings['regional'], interface_walls=interface_walls, continuity_signs=signs)
    return result


def _bind_mesh(mesh, cells, faces, spans, count, settings, depth, initial):
    cursor = 1
    for name, cell in sorted(cells.items(), key=lambda item: item[1]['minId']):
        if cell['minId'] != cursor or cell['maxId'] < cursor:
            raise ValueError('regional_cell_span_mismatch')
        cursor = cell['maxId'] + 1
    if cursor != count + 1:
        raise ValueError('incomplete_regional_cells')
    if cells.keys() != settings['cells'].keys():
        raise ValueError(f'regional_cell_coverage:{sorted(cells)}')
    contacts = []
    used = set()
    pairs = _paired_walls(settings, cells, faces)
    for name, bc in settings['faces'].items():
        if name in pairs:
            other = pairs[name]
            a, b = spans[name][0], spans[other][0]
            if a.stop - a.start != b.stop - b.start:
                raise ValueError('regional_wall_shadow_size_mismatch:' + name)
            used.update((name, other))
            continue
        face = faces[name]
        if (face['zoneType'] != FACE_TYPES[bc['kind']] or face['c0'] != cells[bc['owner']]['id']
                or face['c1'] or face['shadowZoneId'] or bc['zone_id'] not in (None, face['id'])):
            raise ValueError('regional_boundary_mismatch:' + name)
        used.add(name)
    for name, binding in settings['interfaces'].items():
        face = faces[name]
        a, b = (cells[binding[key]]['id'] for key in ('owner', 'neighbour'))
        other = binding['shadow']
        if binding['kind'] == 'fluid-continuity':
            if face['zoneType'] != 2 or face['shadowZoneId'] or {face['c0'], face['c1']} != {a, b}:
                raise ValueError('regional_continuity_mismatch:' + name)
            used.add(name)
            continue
        if initial and binding['connection'] == 'nonconformal':
            for side, owner_id in ((face, a), (faces[other], b)):
                if (side['zoneType'] != 3 or side['c0'] != owner_id or side['c1'] or side['shadowZoneId']):
                    raise ValueError('nonconformal_source_zone_mismatch:' + name)
        else:
            contacts.append(Contact(binding['role'], name, other, a, b, binding['connection']))
        used.update((name, other))
    prepaired_nci = settings.get('mesh_interfaces_mode') == 'prepaired-nci'
    walls, _ = resolve_contacts(
        mesh, faces, spans, contacts, depth, expected=settings.get('interface_walls'), allow_extra_nci=prepaired_nci
    )
    for row in walls.values():
        used.update((row['a'], row['b']))
    for role, pair in (settings.get('periodic_pairs') or {}).items():
        pz, sz = pair['zone'], pair['shadow_zone']
        if pz not in faces:
            raise ValueError('regional_periodic_missing:' + role)
        # Fluent 24.2 SP0 Solver canonicalizes periodic shadow zones (zoneType=8) to '<primary>-shadow'
        # upon read_case() while preserving exact face zone ID and bidirectional shadowZoneId.
        if sz not in faces and (pz + '-shadow') in faces and faces[pz + '-shadow']['id'] == faces[pz]['shadowZoneId']:
            sz = pz + '-shadow'
        if sz not in faces:
            raise ValueError('regional_periodic_missing:' + role)
        fa, fb = faces[pz], faces[sz]
        owner_id = cells[pair['owner']]['id']
        if (fa['c0'] != owner_id or fb['c0'] != owner_id
                or fa['shadowZoneId'] != fb['id'] or fb['shadowZoneId'] != fa['id']
                or {fa['zoneType'], fb['zoneType']} - {8, 12}):
            raise ValueError('regional_periodic_mismatch:' + role)
        used.update((pz, sz))
    ids = {c['id'] for c in cells.values()}
    nci = set(nci_zones(mesh, spans)) if prepaired_nci else set()
    face_by_id = {f['id']: f for f in faces.values()} if prepaired_nci else {}
    for name in faces.keys() - used:
        face = faces[name]
        if prepaired_nci:
            if face['zoneType'] == 24 and face['c0'] in ids and face['c1'] == 0 and face['shadowZoneId'] == 0:
                continue
            if name in nci and face['c0'] in ids:
                sh_id = face['shadowZoneId']
                if sh_id == 0:
                    continue
                peer = face_by_id.get(sh_id)
                if peer is not None and peer['c0'] in ids and peer['shadowZoneId'] == face['id']:
                    continue
        if (face['zoneType'] != 2 or face['c0'] != face['c1'] or face['c0'] not in ids or face['shadowZoneId']):
            raise ValueError('undeclared_regional_face:' + name)
    return walls


def _same_bounds(actual, expected):
    return bool(actual and expected and all(
        len(actual[key]) == len(expected[key]) == 3
        and all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-10)
                for a, b in zip(actual[key], expected[key], strict=True))
        for key in ('min', 'max', 'extent')))


def _ensure_si_mesh(session, load, before, guard):
    # Some Fluent readers convert CFF units on import. Check the loaded case before scaling.
    from omp_platform.meshing.h5_audit import audit_mesh_h5
    from .shared_setup import scale_mesh
    raw = audit_mesh_h5(load['source_path'])
    if (raw['sha256'] != load['sha256'] or raw['coord_unit'] != 'mm' or not raw.get('bbox_m')
            or load['verify_scale_to_m'] != .001 or raw['non_finite_coord_count']):
        raise ValueError('regional_mesh_unit_or_digest_mismatch')
    bounds = audit_mesh_h5(before)['bbox_raw']
    applied = False
    if not _same_bounds(bounds, raw['bbox_m']):
        if not _same_bounds(bounds, raw['bbox_raw']):
            raise ValueError('regional_import_scale_ambiguous')
        guard()
        scale_mesh(session, load['dimension'], load['verify_scale_to_m'])
        guard()
        before = before.with_name('scaled.cas.h5')
        session.settings.file.write_case(file_name=str(before))
        if not _same_bounds(audit_mesh_h5(before)['bbox_raw'], raw['bbox_m']):
            raise ValueError('regional_scaled_bounds_mismatch')
        applied = True
    return before, dict(applied=applied, bbox_m=raw['bbox_m'], source_unit=raw['coord_unit'])


def setup_case(session, plan, run, guard, native_check):
    source = plan.spec_ir.extras['source']
    base_settings = plan.ops[1].params
    root = resolve_confined_path(run/'setup'/'physics'/guard.tx_id, [run])
    guard()
    root.mkdir(exist_ok=False, parents=True)
    before, paired, configured = root/'loaded.cas.h5', root/'paired.cas.h5', root/'configured.cas.h5'
    _verify_cells(session.settings.setup, base_settings)
    evidence = {}
    if profile := plan.ops[0].params.get('mesh_profile'):
        from .meshing import quality_reports
        from omp_platform.meshing import evaluate_mesh_quality
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
        metrics = quality_reports(session, root)
        metrics['min_cell_volume'] = native_check['minimum_volume']
        gate = evaluate_mesh_quality(metrics, profile=profile)
        if gate['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError(f'regional_mesh_quality_failed:{metrics}')
        evidence['regional_mesh_quality'] = dict(metrics=metrics, gate=gate,
            native_report_sha256=sha256_file(root/'native-quality.trn'), native_ranges_sha256=sha256_file(root/'ranges.json'))
        guard()
    session.settings.file.write_case(file_name=str(before))
    if 'verify_scale_to_m' in plan.ops[0].params:
        before, evidence['coordinate_scale'] = _ensure_si_mesh(session, plan.ops[0].params, before, guard)
    nonconformal = [(n, c) for n, c in sorted(base_settings['interfaces'].items())
                    if c['kind'] == 'thermal-contact' and c['connection'] == 'nonconformal']
    topology, interface_walls, _ = _topology(before, source, base_settings, initial=bool(nonconformal))
    if nonconformal:
        mesh_interfaces = session.settings.setup.mesh_interfaces
        for _, c in nonconformal:
            if (base_settings['cells'][c['owner']]['kind'] == 'solid'
                    and base_settings['cells'][c['neighbour']]['kind'] == 'solid'):
                mesh_interfaces.enforce_coupled_wall_between_solids.set_state(True)
                if mesh_interfaces.enforce_coupled_wall_between_solids.get_state() is not True:
                    raise ValueError('enforce_coupled_wall_between_solids_failed')
        for name, c in nonconformal:
            guard()
            prefix = 'ompnc' + hashlib.sha256(c['role'].encode()).hexdigest()[:10]
            mesh_interfaces.create_manually(name=prefix, zone_list_1=[name], zone_list_2=[c['shadow']])
        mi = mesh_interfaces.interface
        for mi_name in mi.get_object_names():
            obj = mi[mi_name]
            if 'coupled' in obj.child_names and obj.coupled.is_active() and obj.coupled.get_state() is False:
                obj.coupled.set_state(True)
        guard()
        session.settings.file.write_case(file_name=str(paired))
        topology, interface_walls, _ = _topology(paired, source, base_settings)
    settings = runtime_settings(base_settings, topology, interface_walls)
    if 'udf' in settings:
        from .regional_udf import compile_and_load
        evidence['udf_build'] = compile_and_load(session, run, plan.spec_ir.extras, guard)
    initial = _settings(session, settings, source['dimension'], guard, write=True)
    if settings.get('vof'):
        from .vof_initial import configure_phases
        configure_phases(session, plan.spec_ir.extras, guard)
    guard()
    session.settings.file.write_case(file_name=str(configured))
    if settings.get('vof'):
        # Model selection may reset the solver, gravity or wall settings. Verify the active mixture.
        initial = _settings(session, settings, source['dimension'], guard, write=False)
    if 'coordinate_scale' in evidence:
        from omp_platform.meshing.h5_audit import audit_mesh_h5
        if not _same_bounds(audit_mesh_h5(configured)['bbox_raw'], evidence['coordinate_scale']['bbox_m']):
            raise ValueError('regional_configured_bounds_mismatch')
    digest = sha256_file(configured)
    reloaded_topology, _, _ = _topology(configured, source, settings)
    if reloaded_topology != topology:
        raise ValueError('regional_topology_changed')
    guard()
    if 'udf' in settings:
        from omp_platform.tx.udf import verify_library
        verify_library(run, plan.spec_ir.extras, evidence['udf_build'])
    session.settings.file.read_case(file_name=str(configured))
    final = _settings(session, settings, source['dimension'], guard, write=False)
    if initial != final:
        diff = {k: (initial.get(k), final.get(k)) for k in initial.keys() | final.keys()
                if initial.get(k) != final.get(k)}
        raise ValueError(f'regional_settings_changed_on_reload:{diff}')
    continuity_signs = settings.get('regional', {}).get('continuity_signs', {})
    return dict(regional_topology_verified=True, regional_settings_verified=True, regional_case_reloaded=True,
                configured_case_sha256=digest, regional_topology=topology, regional_settings=final,
                interface_walls=interface_walls, continuity_signs=continuity_signs, **evidence)
