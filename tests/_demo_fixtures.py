"""Test-only minimal synthetic Cartesian fixtures decoupled from the 1:1 official demos under demo/."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from demo.pyfluent_cases import (
    case_dir,
    load_case_spec,
    prepare_case_project,
    write_cartesian_mesh,
)
from omp_platform.project import init_project, register_input_file

# Minimal 3D synthetic specs used exclusively by offline unit tests that construct 16-48 cell
# Cartesian meshes without Fluent or official CAD/mesh downloads.
_SYNTHETIC_SPECS = {'02-conjugate-heat-transfer': {'project_slug': 'pyfluent-02-conjugate-heat-transfer',
                                'title': 'Synthetic 3-Region Nonconformal CHT Test Fixture',
                                'source': {'kind': 'mesh',
                                           'rel_path': 'inputs/geometry/hx-fin-2mm.msh',
                                           'sha256': '0000000000000000000000000000000000000000000000000000000000000000',
                                           'dimension': 3,
                                           'coord_unit': 'm'},
                                'confirmed': True,
                                'origin': 'Synthetic CHT unit test fixture',
                                'schema_version': 4,
                                'physics': {'flow': {'solver': 'pressure-based',
                                                     'time_mode': 'steady',
                                                     'operating_pressure_pa': 101325.0,
                                                     'compressible': False},
                                            'thermal': {'enabled': True},
                                            'turbulence': 'laminar'},
                                'acceptance': {'relative_tolerances': {'mass': 0.001,
                                                                       'energy': 0.01,
                                                                       'interface-heat-balance': 0.01},
                                               'energy_reference_w': 10.0},
                                'execution': {'stages': [{'iterations': 250,
                                                          'monitor': {'batch_iterations': 10,
                                                                      'window': 2,
                                                                      'min_span_iterations': 50,
                                                                      'consecutive': 3,
                                                                      'absolute_tol_kg_s': 1e-06,
                                                                      'relative_tol': 0.001,
                                                                      'max_sample_age_s': 60}}]},
                                'characteristic_length': {'value': 0.1, 'unit': 'm'},
                                'resources': {'cores': 2,
                                              'memory_gb': 3.0,
                                              'wall_time_s': 1200,
                                              'min_free_disk_gb': 4.0},
                                'materials': {'air': {'kind': 'fluid',
                                                      'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                       'value': 1.2},
                                                                     'viscosity_pa_s': {'kind': 'constant',
                                                                                        'value': 1.5e-05},
                                                                     'thermal_conductivity_w_m_k': {'kind': 'constant',
                                                                                                    'value': 0.026},
                                                                     'specific_heat_j_kg_k': {'kind': 'constant',
                                                                                              'value': 1006.0}}},
                                              'aluminum': {'kind': 'solid',
                                                           'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                            'value': 2719.0},
                                                                          'thermal_conductivity_w_m_k': {'kind': 'constant',
                                                                                                         'value': 200.0},
                                                                          'specific_heat_j_kg_k': {'kind': 'constant',
                                                                                                   'value': 871.0}}},
                                              'copper': {'kind': 'solid',
                                                         'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                          'value': 8978.0},
                                                                        'thermal_conductivity_w_m_k': {'kind': 'constant',
                                                                                                       'value': 340.0},
                                                                        'specific_heat_j_kg_k': {'kind': 'constant',
                                                                                                 'value': 381.0}}}},
                                'topology': {'regions': {'fluid_fin': {'kind': 'fluid',
                                                                       'material': 'air',
                                                                       'zone': 'fluid-fin'},
                                                         'solid_fin': {'kind': 'solid',
                                                                       'material': 'aluminum',
                                                                       'zone': 'solid-fin'},
                                                         'solid_tube': {'kind': 'solid',
                                                                        'material': 'copper',
                                                                        'zone': 'solid-tube-1'}},
                                             'interfaces': {'fin_to_fluid': {'regions': ['solid_fin', 'fluid_fin'],
                                                                             'zones': ['wall-fluid-fin-a',
                                                                                       'wall-solid-fin-b'],
                                                                             'kind': 'thermal-contact',
                                                                             'conformal': False},
                                                            'tube_to_fin': {'regions': ['solid_tube', 'solid_fin'],
                                                                            'zones': ['interface-tube-1-solid-a',
                                                                                      'interface-tube-1-fin-b'],
                                                                            'kind': 'thermal-contact',
                                                                            'conformal': False}}},
                                'boundaries': {'inlet': {'kind': 'velocity-inlet',
                                                         'zone': 'inlet',
                                                         'region': 'fluid_fin',
                                                         'direction': 'normal-scalar',
                                                         'values': {'velocity_m_s': 4.0, 'temperature_k': 293.15}},
                                               'outlet': {'kind': 'pressure-outlet',
                                                          'zone': 'outlet',
                                                          'region': 'fluid_fin',
                                                          'values': {'temperature_k': 293.15,
                                                                     'gauge_pressure_pa': 0.0}},
                                               'fluid_outer': {'kind': 'wall',
                                                               'zone': 'wall-fluid-outer',
                                                               'region': 'fluid_fin',
                                                               'values': {'heat_flux_w_m2': 0.0}},
                                               'fin_outer': {'kind': 'wall',
                                                             'zone': 'wall-fin-outer',
                                                             'region': 'solid_fin',
                                                             'values': {'heat_flux_w_m2': 0.0}},
                                               'tube_inner': {'kind': 'wall',
                                                              'zone': 'wall-inner-tube-1',
                                                              'region': 'solid_tube',
                                                              'values': {'heat_transfer_coefficient_w_m2_k': 1050.0,
                                                                         'ambient_temperature_k': 353.15}},
                                               'tube_outer': {'kind': 'wall',
                                                              'zone': 'wall-tube-outer',
                                                              'region': 'solid_tube',
                                                              'values': {'heat_flux_w_m2': 0.0}}},
                                'observations': {'avg_pressure_drop': {'target': {'kind': 'boundary',
                                                                                  'role': 'inlet'},
                                                                       'field': {'kind': 'standard',
                                                                                 'name': 'pressure'},
                                                                       'reduction': 'area-average',
                                                                       'reference_target': {'kind': 'boundary',
                                                                                            'role': 'outlet'}},
                                                 'outlet_temp': {'target': {'kind': 'boundary', 'role': 'outlet'},
                                                                 'field': {'kind': 'standard',
                                                                           'name': 'temperature'},
                                                                 'reduction': 'mass-average'},
                                                 'fin_heat_duty': {'target': {'kind': 'interface',
                                                                              'role': 'fin_to_fluid'},
                                                                   'field': {'kind': 'standard',
                                                                             'name': 'heat-transfer-rate'},
                                                                   'reduction': 'integral'},
                                                 'tube_heat_duty': {'target': {'kind': 'interface',
                                                                               'role': 'tube_to_fin'},
                                                                    'field': {'kind': 'standard',
                                                                              'name': 'heat-transfer-rate'},
                                                                    'reduction': 'integral'},
                                                 'tube_peak_temp': {'target': {'kind': 'region',
                                                                               'role': 'solid_tube'},
                                                                    'field': {'kind': 'standard',
                                                                              'name': 'temperature'},
                                                                    'reduction': 'max'}}},
 '04-species-transport': {'project_slug': 'pyfluent-04-species-transport',
                          'title': 'Synthetic 3-Species Isothermal Mixing Test Fixture',
                          'source': {'kind': 'mesh',
                                     'rel_path': 'inputs/geometry/species_mixer.msh',
                                     'sha256': '0000000000000000000000000000000000000000000000000000000000000000',
                                     'dimension': 3,
                                     'coord_unit': 'm'},
                          'confirmed': True,
                          'origin': 'Synthetic 3-species isothermal unit test fixture',
                          'schema_version': 4,
                          'physics': {'flow': {'solver': 'pressure-based',
                                               'time_mode': 'steady',
                                               'operating_pressure_pa': 101325.0,
                                               'compressible': False},
                                      'thermal': {'enabled': False},
                                      'turbulence': 'sst-k-omega',
                                      'species': {'enabled': True, 'components': ['h2o', 'o2', 'n2']}},
                          'acceptance': {'relative_tolerances': {'mass': 0.001, 'species': 0.002}},
                          'execution': {'stages': [{'iterations': 200,
                                                    'monitor': {'batch_iterations': 10,
                                                                'window': 2,
                                                                'min_span_iterations': 50,
                                                                'consecutive': 3,
                                                                'absolute_tol_kg_s': 1e-06,
                                                                'relative_tol': 0.001,
                                                                'max_sample_age_s': 60}}]},
                          'characteristic_length': {'value': 0.1, 'unit': 'm'},
                          'resources': {'cores': 2, 'memory_gb': 3.0, 'wall_time_s': 600, 'min_free_disk_gb': 2.0},
                          'materials': {'mixture_template': {'kind': 'mixture',
                                                             'properties': {'viscosity_pa_s': {'kind': 'constant',
                                                                                               'value': 1.72e-05},
                                                                            'diffusivity_m2_s': {'kind': 'constant',
                                                                                                 'value': 2.88e-05},
                                                                            'mixture': {'kind': 'fluent-database',
                                                                                        'name': 'mixture-template'}}}},
                          'topology': {'regions': {'combustor-fluid': {'zone': 'combustor-fluid',
                                                                       'material': 'mixture_template',
                                                                       'kind': 'fluid'}},
                                       'interfaces': {}},
                          'boundaries': {'air_inlet': {'kind': 'velocity-inlet',
                                                       'zone': 'air-inlet',
                                                       'region': 'combustor-fluid',
                                                       'mass_fractions': {'h2o': 0.0, 'o2': 0.23, 'n2': 0.77},
                                                       'direction': 'normal-scalar',
                                                       'values': {'velocity_m_s': 0.5,
                                                                  'turbulence_intensity': 0.1,
                                                                  'viscosity_ratio': 10.0}},
                                         'fuel_inlet': {'kind': 'velocity-inlet',
                                                        'zone': 'fuel-inlet',
                                                        'region': 'combustor-fluid',
                                                        'mass_fractions': {'h2o': 1.0, 'o2': 0.0, 'n2': 0.0},
                                                        'direction': 'normal-scalar',
                                                        'values': {'velocity_m_s': 8.0,
                                                                   'turbulence_intensity': 0.1,
                                                                   'viscosity_ratio': 10.0}},
                                         'outlet': {'kind': 'pressure-outlet',
                                                    'zone': 'pressure-outlet-9',
                                                    'region': 'combustor-fluid',
                                                    'mass_fractions': {'h2o': 0.0, 'o2': 0.23, 'n2': 0.77},
                                                    'values': {'turbulence_intensity': 0.1,
                                                               'viscosity_ratio': 10.0,
                                                               'gauge_pressure_pa': 0.0}},
                                         'outer_wall': {'kind': 'wall',
                                                        'zone': 'outer-wall',
                                                        'region': 'combustor-fluid',
                                                        'values': {}},
                                         'nozzle': {'kind': 'wall',
                                                    'zone': 'nozzle',
                                                    'region': 'combustor-fluid',
                                                    'values': {}}},
                          'observations': {}},
 '05-catalytic-converter': {'project_slug': 'pyfluent-05-catalytic-converter',
                            'title': 'Synthetic 2-Region Porous Substrate Test Fixture',
                            'source': {'kind': 'mesh',
                                       'rel_path': 'inputs/geometry/catalytic_converter.msh',
                                       'sha256': '0000000000000000000000000000000000000000000000000000000000000000',
                                       'dimension': 3,
                                       'coord_unit': 'm'},
                            'confirmed': True,
                            'origin': 'Synthetic porous unit test fixture',
                            'schema_version': 4,
                            'physics': {'flow': {'solver': 'pressure-based',
                                                 'time_mode': 'steady',
                                                 'operating_pressure_pa': 101325.0,
                                                 'compressible': False},
                                        'thermal': {'enabled': True},
                                        'turbulence': 'k-epsilon-realizable'},
                            'acceptance': {'relative_tolerances': {'mass': 0.001,
                                                                   'energy': 0.01,
                                                                   'interface-heat-balance': 0.01},
                                           'energy_reference_w': 10000.0},
                            'execution': {'stages': [{'iterations': 150,
                                                      'monitor': {'batch_iterations': 10,
                                                                  'window': 2,
                                                                  'min_span_iterations': 50,
                                                                  'consecutive': 3,
                                                                  'absolute_tol_kg_s': 1e-05,
                                                                  'relative_tol': 0.001,
                                                                  'max_sample_age_s': 60}}],
                                          'discretization': {'k': 'second-order-upwind',
                                                             'epsilon': 'second-order-upwind'}},
                            'characteristic_length': {'value': 0.1, 'unit': 'm'},
                            'resources': {'cores': 2,
                                          'memory_gb': 3.0,
                                          'wall_time_s': 1200,
                                          'min_free_disk_gb': 4.0},
                            'materials': {'nitrogen': {'kind': 'fluid',
                                                       'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                        'value': 0.427},
                                                                      'viscosity_pa_s': {'kind': 'constant',
                                                                                         'value': 3.5e-05},
                                                                      'specific_heat_j_kg_k': {'kind': 'constant',
                                                                                               'value': 1122.0},
                                                                      'thermal_conductivity_w_m_k': {'kind': 'constant',
                                                                                                     'value': 0.056}}},
                                          'aluminum': {'kind': 'solid',
                                                       'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                        'value': 2719.0},
                                                                      'thermal_conductivity_w_m_k': {'kind': 'constant',
                                                                                                     'value': 200.0},
                                                                      'specific_heat_j_kg_k': {'kind': 'constant',
                                                                                               'value': 871.0}}}},
                            'topology': {'regions': {'substrate_flow': {'kind': 'fluid',
                                                                        'material': 'nitrogen',
                                                                        'zone': 'fluid-substrate-1',
                                                                        'porous': {'viscous_resistance_m2': [1000000.0,
                                                                                                             1000000.0,
                                                                                                             1000.0],
                                                                                   'inertial_resistance_m': [1000.0,
                                                                                                             1000.0,
                                                                                                             1000.0]}},
                                                     'converter_shell': {'kind': 'solid',
                                                                         'material': 'aluminum',
                                                                         'zone': 'solid-shell'}},
                                         'interfaces': {'substrate_to_shell': {'regions': ['substrate_flow',
                                                                                           'converter_shell'],
                                                                               'zones': ['int-substrate-shell-a',
                                                                                         'int-substrate-shell-b'],
                                                                               'kind': 'thermal-contact',
                                                                               'conformal': False}}},
                            'boundaries': {'inlet': {'kind': 'velocity-inlet',
                                                     'zone': 'inlet',
                                                     'region': 'substrate_flow',
                                                     'direction': 'normal-scalar',
                                                     'values': {'velocity_m_s': 125.0,
                                                                'temperature_k': 800.0,
                                                                'turbulence_intensity': 0.05,
                                                                'viscosity_ratio': 10.0}},
                                           'outlet': {'kind': 'pressure-outlet',
                                                      'zone': 'outlet',
                                                      'region': 'substrate_flow',
                                                      'values': {'temperature_k': 800.0,
                                                                 'turbulence_intensity': 0.05,
                                                                 'viscosity_ratio': 10.0,
                                                                 'gauge_pressure_pa': 0.0}},
                                           'wall_substrate': {'kind': 'wall',
                                                              'zone': 'wall-substrate-1',
                                                              'region': 'substrate_flow',
                                                              'values': {'heat_flux_w_m2': 0.0}},
                                           'wall_shell_outer': {'kind': 'wall',
                                                                'zone': 'wall-shell-outer',
                                                                'region': 'converter_shell',
                                                                'values': {'heat_flux_w_m2': 0.0}}},
                            'observations': {'converter_pressure_drop': {'target': {'kind': 'boundary',
                                                                                    'role': 'inlet'},
                                                                         'field': {'kind': 'standard',
                                                                                   'name': 'pressure'},
                                                                         'reduction': 'area-average',
                                                                         'reference_target': {'kind': 'boundary',
                                                                                              'role': 'outlet'}},
                                             'outlet_mass_flow': {'target': {'kind': 'boundary', 'role': 'outlet'},
                                                                  'field': {'kind': 'standard',
                                                                            'name': 'mass-flow-rate'},
                                                                  'reduction': 'integral'},
                                             'substrate_mean_speed': {'target': {'kind': 'region',
                                                                                 'role': 'substrate_flow'},
                                                                      'field': {'kind': 'standard',
                                                                                'name': 'velocity-magnitude'},
                                                                      'reduction': 'volume-average'},
                                             'shell_peak_temp': {'target': {'kind': 'region',
                                                                            'role': 'converter_shell'},
                                                                 'field': {'kind': 'standard',
                                                                           'name': 'temperature'},
                                                                 'reduction': 'max'}}},
 '06-exhaust-system-ftm': {'project_slug': 'pyfluent-06-exhaust-system-ftm',
                           'title': 'Synthetic 3-Inlet Exhaust Mesh Test Fixture',
                           'source': {'kind': 'mesh',
                                      'rel_path': 'inputs/geometry/exhaust_system.msh',
                                      'sha256': '0000000000000000000000000000000000000000000000000000000000000000',
                                      'dimension': 3,
                                      'coord_unit': 'm'},
                           'confirmed': True,
                           'origin': 'Synthetic 3-inlet exhaust unit test fixture',
                           'schema_version': 4,
                           'physics': {'flow': {'solver': 'pressure-based',
                                                'time_mode': 'steady',
                                                'operating_pressure_pa': 101325.0,
                                                'compressible': False},
                                       'thermal': {'enabled': False},
                                       'turbulence': 'sst-k-omega'},
                           'acceptance': {'relative_tolerances': {'mass': 0.001}},
                           'execution': {'stages': [{'iterations': 200,
                                                     'monitor': {'batch_iterations': 10,
                                                                 'window': 2,
                                                                 'min_span_iterations': 50,
                                                                 'consecutive': 3,
                                                                 'absolute_tol_kg_s': 1e-06,
                                                                 'relative_tol': 0.001,
                                                                 'max_sample_age_s': 60}}]},
                           'characteristic_length': {'value': 0.1, 'unit': 'm'},
                           'resources': {'cores': 2,
                                         'memory_gb': 3.0,
                                         'wall_time_s': 600,
                                         'min_free_disk_gb': 2.0},
                           'materials': {'air': {'kind': 'fluid',
                                                 'properties': {'density_kg_m3': {'kind': 'constant',
                                                                                  'value': 1.225},
                                                                'viscosity_pa_s': {'kind': 'constant',
                                                                                   'value': 1.7894e-05}}}},
                           'topology': {'regions': {'fluid-region-1': {'zone': 'fluid-region-1',
                                                                       'material': 'air',
                                                                       'kind': 'fluid'}},
                                        'interfaces': {}},
                           'boundaries': {'inlet_1': {'kind': 'velocity-inlet',
                                                      'zone': 'inlet-1',
                                                      'region': 'fluid-region-1',
                                                      'direction': 'normal-scalar',
                                                      'values': {'velocity_m_s': 1.0,
                                                                 'turbulence_intensity': 0.05,
                                                                 'viscosity_ratio': 10.0}},
                                          'inlet_2': {'kind': 'velocity-inlet',
                                                      'zone': 'inlet-2',
                                                      'region': 'fluid-region-1',
                                                      'direction': 'normal-scalar',
                                                      'values': {'velocity_m_s': 1.0,
                                                                 'turbulence_intensity': 0.05,
                                                                 'viscosity_ratio': 10.0}},
                                          'inlet_3': {'kind': 'velocity-inlet',
                                                      'zone': 'inlet-3',
                                                      'region': 'fluid-region-1',
                                                      'direction': 'normal-scalar',
                                                      'values': {'velocity_m_s': 1.0,
                                                                 'turbulence_intensity': 0.05,
                                                                 'viscosity_ratio': 10.0}},
                                          'outlet_1': {'kind': 'pressure-outlet',
                                                       'zone': 'outlet-1',
                                                       'region': 'fluid-region-1',
                                                       'values': {'turbulence_intensity': 0.05,
                                                                  'viscosity_ratio': 10.0,
                                                                  'gauge_pressure_pa': 0.0}},
                                          'wall_main': {'kind': 'wall',
                                                        'zone': 'main.1',
                                                        'region': 'fluid-region-1',
                                                        'values': {}},
                                          'wall_flow_pipe': {'kind': 'wall',
                                                             'zone': 'flow-pipe',
                                                             'region': 'fluid-region-1',
                                                             'values': {}},
                                          'wall_outpipe3': {'kind': 'wall',
                                                            'zone': 'outpipe3.1',
                                                            'region': 'fluid-region-1',
                                                            'values': {}},
                                          'wall_object2': {'kind': 'wall',
                                                           'zone': 'object2.1',
                                                           'region': 'fluid-region-1',
                                                           'values': {}},
                                          'wall_object1': {'kind': 'wall',
                                                           'zone': 'object1.1',
                                                           'region': 'fluid-region-1',
                                                           'values': {}}},
                           'observations': {}}}

MESH_SENSITIVITY_PLAN: dict[str, Any] = {
    "schema_version": 1,
    "name": "static-mixer-mesh-gci",
    "max_core_seconds": 7200,
    "min_ratio": 1.3,
    "iteration_window": 3,
    "max_iteration_fraction": 0.1,
    "variables": {
        "inlet1_vel": {"role": "inlet1", "field": "velocity_m_s", "minimum": 0.5, "maximum": 1.5},
        "inlet2_vel": {"role": "inlet2", "field": "velocity_m_s", "minimum": 0.5, "maximum": 1.5},
    },
    "objectives": {
        "pressure": {"metric": "pressure_drop", "role": "inlet1", "reference": "outlet", "weighting": "area", "iteration_abs_tol": 0.005, "gci_limit_pct": 2.0},
        "outlet_temp": {"metric": "temperature", "role": "outlet", "weighting": "mass", "iteration_abs_tol": 0.05, "gci_limit_pct": 1.0},
    },
    "points": [
        {"name": "medium", "scale": 1.0, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "coarse", "scale": 1.4, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "fine", "scale": 0.7142857142857143, "values": {"inlet1_vel": 0.5, "inlet2_vel": 1.0}},
        {"name": "load", "scale": 1.0, "values": {"inlet1_vel": 1.0, "inlet2_vel": 1.2}, "warm_from": "medium"},
    ],
}


def mesh_sensitivity_plan() -> dict[str, Any]:
    return deepcopy(MESH_SENSITIVITY_PLAN)


def load_synthetic_spec(case_id: str) -> dict[str, Any]:
    if case_id in _SYNTHETIC_SPECS:
        return deepcopy(_SYNTHETIC_SPECS[case_id])
    return load_case_spec(case_id, spec_filename="spec.json")


def _apply_variant(case_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(spec)
    for region in out["topology"]["regions"].values():
        region["zone"] = "var-" + region["zone"]
    for bc in out["boundaries"].values():
        bc["zone"] = "var-" + bc["zone"]
    for iface in out["topology"]["interfaces"].values():
        iface["zones"] = ["var-" + zone for zone in iface["zones"]]
    if case_id == "04-species-transport":
        aux = deepcopy(out["boundaries"]["air_inlet"])
        aux["zone"] = "var-secondary-air-inlet"
        aux["values"]["velocity_m_s"] = 0.25
        out["boundaries"]["secondary_air_inlet"] = aux
    return out


def _build_single_fluid(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    region_zone = next(iter(spec["topology"]["regions"].values()))["zone"]
    boundaries = spec["boundaries"]
    inlets = [bc["zone"] for bc in boundaries.values() if bc["kind"] in ("velocity-inlet", "mass-flow-inlet")]
    outlet = next(bc["zone"] for bc in boundaries.values() if bc["kind"] == "pressure-outlet")
    symmetry = next((bc["zone"] for bc in boundaries.values() if bc["kind"] == "symmetry"), None)
    walls = [bc["zone"] for bc in boundaries.values() if bc["kind"] == "wall"]
    nx, ny, nz = max(4, len(inlets) + 2, len(walls)), max(2, len(walls)), max(2, len(inlets))
    axes = (tuple(i * 0.05 for i in range(nx + 1)), tuple(j * 0.02 for j in range(ny + 1)), tuple(k * 0.02 for k in range(nz + 1)))
    active = list(product(range(nx), range(ny), range(nz)))

    def classify(pos, axis, sign):
        i, j, k = pos
        if axis == 0 and sign < 0:
            return inlets[min(k, len(inlets) - 1)]
        if axis == 0 and sign > 0:
            return outlet
        if axis == 2 and sign < 0 and symmetry is not None:
            return symmetry
        if axis == 1 and sign > 0:
            return walls[min(i, len(walls) - 1)]
        return walls[0]

    zones = {bc["zone"]: bc["kind"] for bc in boundaries.values()}
    return write_cartesian_mesh(path, [(region_zone, "fluid", axes, active, classify)], zones)


def _build_cht(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    x_axis = tuple(i * 0.01 for i in range(5))
    z_axis = tuple(k * 0.005 for k in range(3))
    r_fluid, r_fin, r_tube = spec["topology"]["regions"]["fluid_fin"]["zone"], spec["topology"]["regions"]["solid_fin"]["zone"], spec["topology"]["regions"]["solid_tube"]["zone"]
    bcs, ifaces = spec["boundaries"], spec["topology"]["interfaces"]
    blocks = [
        (r_tube, "solid", (x_axis, (0.0, 0.002, 0.004), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: ifaces["tube_to_fin"]["zones"][0] if (a == 1 and s > 0) else (bcs["tube_inner"]["zone"] if (a == 1 and s < 0) else bcs["tube_outer"]["zone"])),
        (r_fin, "solid", (x_axis, (0.004, 0.006, 0.008), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: ifaces["fin_to_fluid"]["zones"][0] if (a == 1 and s > 0) else (ifaces["tube_to_fin"]["zones"][1] if (a == 1 and s < 0) else bcs["fin_outer"]["zone"])),
        (r_fluid, "fluid", (x_axis, (0.008, 0.011, 0.014), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: bcs["inlet"]["zone"] if (a == 0 and s < 0) else (bcs["outlet"]["zone"] if (a == 0 and s > 0) else (ifaces["fin_to_fluid"]["zones"][1] if (a == 1 and s < 0) else bcs["fluid_outer"]["zone"]))),
    ]
    zones = {bc["zone"]: bc["kind"] for bc in bcs.values()}
    for face in ifaces.values():
        zones[face["zones"][0]] = "wall"
        if len(face["zones"]) == 2:
            zones[face["zones"][1]] = "wall"
    return write_cartesian_mesh(path, blocks, zones)


def _build_catalytic(path: Path, spec: dict[str, Any]) -> int:
    from itertools import product
    x_axis, z_axis = tuple(i * 0.05 for i in range(5)), (0.0, 0.05, 0.10)
    r_sub, r_shell = spec["topology"]["regions"]["substrate_flow"]["zone"], spec["topology"]["regions"]["converter_shell"]["zone"]
    bcs, iface = spec["boundaries"], spec["topology"]["interfaces"]["substrate_to_shell"]
    blocks = [
        (r_sub, "fluid", (x_axis, (0.0, 0.04, 0.08), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: bcs["inlet"]["zone"] if (a == 0 and s < 0) else (bcs["outlet"]["zone"] if (a == 0 and s > 0) else (iface["zones"][0] if (a == 1 and s > 0) else bcs["wall_substrate"]["zone"]))),
        (r_shell, "solid", (x_axis, (0.08, 0.09, 0.10), z_axis), list(product(range(4), range(2), range(2))),
         lambda _p, a, s: iface["zones"][1] if (a == 1 and s < 0) else bcs["wall_shell_outer"]["zone"]),
    ]
    zones = {bc["zone"]: bc["kind"] for bc in bcs.values()}
    zones[iface["zones"][0]] = "wall"
    zones[iface["zones"][1]] = "wall"
    return write_cartesian_mesh(path, blocks, zones)


def prepare_synthetic_project(root: Path, case_id: str, *, variant: bool = False, slug: str | None = None) -> Path:
    """Build a minimal closed-shell Cartesian offline test project for unit tests."""
    if case_id not in _SYNTHETIC_SPECS:
        return prepare_case_project(root, case_id, variant=variant, slug=slug)
    spec = load_synthetic_spec(case_id)
    if case_id == "04-species-transport":
        spec['observations']['drop'] = dict(target=dict(kind='boundary', role='air_inlet'),
            reference_target=dict(kind='boundary', role='outlet'), field=dict(kind='standard', name='pressure'),
            reduction='area-average')
    if variant:
        spec = _apply_variant(case_id, spec)
    project_slug = slug or (f"{spec['project_slug']}-var" if variant else spec["project_slug"])
    project = Path(init_project(root, project_slug)["project_dir"])
    spec["project_slug"] = project_slug
    mesh_name = Path(spec["source"]["rel_path"]).name
    mesh_path = root / f"{project_slug}-{mesh_name}"
    if case_id == "02-conjugate-heat-transfer":
        cells = _build_cht(mesh_path, spec)
    elif case_id == "05-catalytic-converter":
        cells = _build_catalytic(mesh_path, spec)
    else:
        cells = _build_single_fluid(mesh_path, spec)
    reg = register_input_file(project, mesh_path, category="geometry", target_name=mesh_name)
    spec["source"]["rel_path"] = reg["rel_path"]
    spec["source"]["sha256"] = reg["sha256"]
    spec["source"]["cell_count"] = cells
    (project / "project.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return project


SAMPLE_NON_ASCII_STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Exhaust Manifold Test'),'2;1');
FILE_NAME('排气歧管_sample.step','2026-01-01',('OMP'),('OMP'),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#2 = PRODUCT('排气歧管','Exhaust Duct','',(#3));
#3 = MANIFOLD_SOLID_BREP('排气歧管壳体',#4);
#4 = CLOSED_SHELL('外壳',());
ENDSEC;
END-ISO-10303-21;
"""


def planar_isothermal():
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as tmp:
        project = prepare_synthetic_project(Path(tmp), "01-mixing-elbow")
        raw = json.loads((project / "project.json").read_bytes())
    raw["source"].update(dimension=2, two_dim_space="planar", reference_depth_m=1., planar_depth=dict(value=1., unit="m"))
    raw["physics"].update(turbulence="laminar", thermal=dict(enabled=False))
    raw["acceptance"] = dict(relative_tolerances={"mass": .001})
    raw["boundaries"] = {
        "inlet": dict(kind="velocity-inlet", zone="cold-inlet", direction="normal-scalar", values=dict(velocity_m_s=.4)),
        "outlet": dict(kind="pressure-outlet", zone="outlet", values=dict(gauge_pressure_pa=0.)),
        "top_wall": dict(kind="wall", zone="top_wall"),
        "bottom_wall": dict(kind="wall", zone="bottom_wall")}
    for boundary in raw["boundaries"].values():
        boundary["region"] = next(iter(raw["topology"]["regions"]))
    raw["observations"] = dict(flow=dict(target=dict(kind="boundary", role="outlet"),
                                           field=dict(kind="standard", name="mass-flow-rate"), reduction="integral"))
    raw["resources"]["min_free_disk_gb"] = 1.
    raw["execution"] = dict(initialization="hybrid", stages=[dict(iterations=150, monitor={})])
    return raw


def sdk_flow_spec():
    """Single-iteration graph for the isolated Settings SDK."""
    from tests.test_v5_ir_v4 import graph
    raw = graph()
    raw.update(project_slug="sdk-test", origin="SDK fixture",
               resources=dict(cores=1, memory_gb=1., wall_time_s=300, min_free_disk_gb=.01),
               characteristic_length=dict(value=.25, unit="m"),
               execution=dict(initialization="hybrid", stages=[dict(iterations=1)]),
               topology=dict(regions={"fluid": dict(material="air", zone="fluid", kind="fluid")}),
               materials=dict(air=dict(kind="fluid", properties={
                   "density_kg_m3": dict(kind="constant", value=1.2),
                   "viscosity_pa_s": dict(kind="constant", value=1.8e-5)})),
               boundaries={
                   "inlet": dict(kind="velocity-inlet", zone="inlet", region="fluid",
                                 values=dict(velocity_m_s=2.), direction="normal-scalar"),
                   "outlet": dict(kind="pressure-outlet", zone="outlet", region="fluid",
                                  values=dict(gauge_pressure_pa=0.))}, observations={})
    raw["physics"]["turbulence"] = "laminar"
    raw["source"]["rel_path"] = "inputs/geometry/cells.msh.h5"
    return raw
