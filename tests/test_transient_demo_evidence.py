"""Replay numerical checks from the compact public SP0 samples, without Fluent."""
import csv
import hashlib
import json
import math
import unittest
from pathlib import Path

from omp_platform.convergence.transient import TransientSample, TransientStatsWindow, compute_time_series_stats
from omp_platform.spec_identity import canonical_digest

TESTS = Path(__file__).parent


def _load(folder, filename):
    return json.loads((folder / filename).read_bytes())


# These archival projections were exported once and verified against all four
# archived numerical summaries. Key by the entire canonical input so
# neither editing the input nor swapping a summary can replay another record.
_ARCHIVED_PROJECTIONS = {'43120af9b426c36acb15e44b368a81224fd90664584c28afbf7ec4c9b0e6cd86': {'boundaries': {'inlet': {'kind': 'pressure-inlet',
                                                                                               'supersonic_initial_gauge_pressure_pa': 74666.3925,
                                                                                               'temperature_k': 300.0,
                                                                                               'total_pressure_pa': 91192.5,
                                                                                               'turbulence_intensity': 0.015,
                                                                                               'viscosity_ratio': 10.0},
                                                                                     'outlet': {'gauge_pressure_pa': 74666.3925,
                                                                                                'kind': 'pressure-outlet',
                                                                                                'temperature_k': 300.0,
                                                                                                'turbulence_intensity': 0.015,
                                                                                                'viscosity_ratio': 10.0},
                                                                                     'symmetry': {'kind': 'symmetry'},
                                                                                     'throat_wall': {'heat_flux_w_m2': 0.0,
                                                                                                     'kind': 'wall'},
                                                                                     'wall': {'heat_flux_w_m2': 0.0,
                                                                                              'kind': 'wall'}},
                                                                      'fluid': {'density_law': 'ideal-gas',
                                                                                'molecular_weight_kg_kmol': 28.966,
                                                                                'name': 'air',
                                                                                'specific_heat_j_kg_k': 1006.43,
                                                                                'thermal_conductivity_w_m_k': 0.0242,
                                                                                'viscosity_pa_s': 1.7894e-05},
                                                                      'measurements': {'outlet_mdot': {'field': 'mass_flow_kg_s',
                                                                                                       'kind': 'surface',
                                                                                                       'per_zone': False,
                                                                                                       'reduction': 'integral',
                                                                                                       'role': 'outlet',
                                                                                                       'zones': ['outlet']},
                                                                                       'outlet_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'reduction': 'area_average',
                                                                                                    'role': 'outlet',
                                                                                                    'zones': ['outlet']},
                                                                                       'throat_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'plane': {'axis': 'x',
                                                                                                              'position_m': 0.15},
                                                                                                    'reduction': 'area_average',
                                                                                                    'zones': ['omp_plane_throat_p']}},
                                                                      'operating_point': {'characteristic_length_m': 0.2},
                                                                      'physics': {'compressible': True,
                                                                                  'energy': True,
                                                                                  'operating_pressure_pa': 0.0,
                                                                                  'solver': 'density-based-implicit',
                                                                                  'time_mode': 'steady',
                                                                                  'turbulence': 'sst-k-omega'},
                                                                      'regime': {'axisymmetric': False,
                                                                                 'compressible': True,
                                                                                 'energy': True,
                                                                                 'reacting': False,
                                                                                 'turbulent': True},
                                                                      'regions': {'solid': 'air'},
                                                                      'schema_version': 2,
                                                                      'solution': {'courant_number': 25.0,
                                                                                   'flux_type': 'Roe-FDS',
                                                                                   'initialization': 'hybrid',
                                                                                   'normalize_residuals': False,
                                                                                   'residual_criteria': {'continuity': 0.001,
                                                                                                         'energy': 1e-06,
                                                                                                         'k': 0.001,
                                                                                                         'omega': 0.001,
                                                                                                         'x-velocity': 0.001,
                                                                                                         'y-velocity': 0.001,
                                                                                                         'z-velocity': 0.001},
                                                                                   'residual_scaling': 'global',
                                                                                   'stages': [{'discretization': {},
                                                                                               'equations': {},
                                                                                               'iterations': 1600,
                                                                                               'monitor': {'absolute_tol_kg_s': 1e-10,
                                                                                                           'batch_iterations': 25,
                                                                                                           'consecutive': 3,
                                                                                                           'max_sample_age_s': 60,
                                                                                                           'min_span_iterations': 50,
                                                                                                           'observables': {'temperature:outlet': {'absolute_tol': 0.01,
                                                                                                                                                  'field': 'temperature_k',
                                                                                                                                                  'relative_tol': 0.0,
                                                                                                                                                  'role': 'outlet'}},
                                                                                                           'policy_version': 3,
                                                                                                           'recovery': [],
                                                                                                           'relative_tol': 0.001,
                                                                                                           'resample_attempts': 2,
                                                                                                           'residual_limits': {'continuity': 0.001,
                                                                                                                               'energy': 1e-06,
                                                                                                                               'k': 0.001,
                                                                                                                               'omega': 0.001,
                                                                                                                               'x-velocity': 0.001,
                                                                                                                               'y-velocity': 0.001,
                                                                                                                               'z-velocity': 0.001},
                                                                                                           'residual_sources': {'continuity': 'fluent-242-global',
                                                                                                                                'energy': 'fluent-242-global',
                                                                                                                                'k': 'fluent-242-global',
                                                                                                                                'omega': 'fluent-242-global',
                                                                                                                                'x-velocity': 'fluent-242-global',
                                                                                                                                'y-velocity': 'fluent-242-global',
                                                                                                                                'z-velocity': 'fluent-242-global'},
                                                                                                           'segment_batches': 10,
                                                                                                           'stagnation_drop': 0.02,
                                                                                                           'window': 2},
                                                                                               'time_mode': 'steady'},
                                                                                              {'batch_time_steps': 1,
                                                                                               'boundary_updates': {'outlet': {'expressions': {'gauge_pressure_pa': {'amplitude_si': 12159.0,
                                                                                                                                                                     'compiled_expression': '(74676.525 '
                                                                                                                                                                                            '+ '
                                                                                                                                                                                            '12159.0*sin(2*pi*350.1408748021698[Hz]*t))[Pa]',
                                                                                                                                                                     'frequency_hz': 350.1408748021698,
                                                                                                                                                                     'mean_si': 74676.525,
                                                                                                                                                                     'phase_rad': 0.0,
                                                                                                                                                                     'type': 'sinusoidal',
                                                                                                                                                                     'unit_si': 'Pa'}},
                                                                                                                               'gauge_pressure_pa': '(74676.525 '
                                                                                                                                                    '+ '
                                                                                                                                                    '12159.0*sin(2*pi*350.1408748021698[Hz]*t))[Pa]'}},
                                                                                               'discretization': {},
                                                                                               'equations': {},
                                                                                               'inherit_solution': True,
                                                                                               'iterations': 6000,
                                                                                               'max_iter_per_step': 60,
                                                                                               'num_time_steps': 100,
                                                                                               'time_mode': 'transient',
                                                                                               'time_step_s': 2.85596e-05,
                                                                                               'transient_formulation': 'first-order-implicit'}]},
                                                                      'source': {'dimension': 3},
                                                                      'tolerances': {'energy_balance_abs_tol_w': 10.0,
                                                                                     'mass_balance_rel_tol': 0.005}},
 '73f235289ce1ed07c12781c6cdd5c7b5662a3b844702a16b0c3adbf1249a2bb5': {'boundaries': {'cylinder': {'kind': 'wall'},
                                                                                     'inlet': {'inlet_method': 'normal-velocity',
                                                                                               'kind': 'velocity-inlet',
                                                                                               'reference_frame': 'absolute',
                                                                                               'velocity_m_s': 1.0},
                                                                                     'outlet': {'gauge_pressure_pa': 0.0,
                                                                                                'kind': 'pressure-outlet'},
                                                                                     'sides': {'kind': 'symmetry'}},
                                                                      'fluid': {'density_kg_m3': 1.0,
                                                                                'name': 'fluid-re100',
                                                                                'viscosity_pa_s': 0.01},
                                                                      'measurements': {'cd': {'force_vector': [1.0,
                                                                                                               0.0],
                                                                                              'kind': 'force',
                                                                                              'per_zone': False,
                                                                                              'quantity': 'drag_coefficient',
                                                                                              'role': 'cylinder',
                                                                                              'scaled': True,
                                                                                              'zones': ['cylinder']},
                                                                                       'cl': {'force_vector': [0.0,
                                                                                                               1.0],
                                                                                              'kind': 'force',
                                                                                              'per_zone': False,
                                                                                              'quantity': 'lift_coefficient',
                                                                                              'role': 'cylinder',
                                                                                              'scaled': True,
                                                                                              'zones': ['cylinder']}},
                                                                      'operating_point': {'characteristic_length_m': 1.0},
                                                                      'physics': {'energy': False,
                                                                                  'operating_pressure_pa': 101325.0,
                                                                                  'solver': 'pressure-based',
                                                                                  'time_mode': 'transient',
                                                                                  'transient_formulation': 'second-order-implicit',
                                                                                  'turbulence': 'laminar'},
                                                                      'reference_values': {'area_m2': 1.0,
                                                                                           'density_kg_m3': 1.0,
                                                                                           'depth_m': 1.0,
                                                                                           'length_m': 1.0,
                                                                                           'velocity_m_s': 1.0},
                                                                      'regime': {'axisymmetric': False,
                                                                                 'compressible': False,
                                                                                 'energy': False,
                                                                                 'reacting': False,
                                                                                 'turbulent': False},
                                                                      'regions': {'fluid': 'fluid'},
                                                                      'schema_version': 2,
                                                                      'solution': {'coupling': 'SIMPLE',
                                                                                   'initialization': 'hybrid',
                                                                                   'normalize_residuals': False,
                                                                                   'residual_criteria': {'continuity': 0.001,
                                                                                                         'x-velocity': 0.001,
                                                                                                         'y-velocity': 0.001},
                                                                                   'residual_scaling': 'global',
                                                                                   'stages': [{'discretization': {'mom': 'second-order-upwind',
                                                                                                                  'pressure': 'second-order'},
                                                                                               'equations': {},
                                                                                               'iterations': 320000,
                                                                                               'max_iter_per_step': 80,
                                                                                               'num_time_steps': 4000,
                                                                                               'time_mode': 'transient',
                                                                                               'time_step_s': 0.05,
                                                                                               'transient_formulation': 'second-order-implicit',
                                                                                               'transient_monitor': {'batch_time_steps': 10,
                                                                                                                     'burn_in_time_s': 100.0,
                                                                                                                     'characteristic_velocity_m_s': 1.0,
                                                                                                                     'fft_measurement': 'cl',
                                                                                                                     'mean_abs_tol': 0.025,
                                                                                                                     'mean_rel_tol': 0.02,
                                                                                                                     'min_samples': 200,
                                                                                                                     'min_window_s': 99.0}}]},
                                                                      'source': {'dimension': 2,
                                                                                 'planar_depth_m': 1.0},
                                                                      'tolerances': {'mass_balance_rel_tol': 0.001}},
 'a88bad53573d6bd860dc5fcf57dc1ed6ca0b7c5388d1d795ede4bee437ba00df': {'boundaries': {'inlet': {'kind': 'pressure-inlet',
                                                                                               'supersonic_initial_gauge_pressure_pa': 74666.3925,
                                                                                               'temperature_k': 300.0,
                                                                                               'total_pressure_pa': 91192.5,
                                                                                               'turbulence_intensity': 0.015,
                                                                                               'viscosity_ratio': 10.0},
                                                                                     'outlet': {'expressions': {'gauge_pressure_pa': {'definition': '74666.3925 '
                                                                                                                                                    '[Pa]',
                                                                                                                                      'name': 'steadybackpressure',
                                                                                                                                      'type': 'named_expression_ref',
                                                                                                                                      'unit': 'Pa'}},
                                                                                                'gauge_pressure_pa': 'steadybackpressure',
                                                                                                'kind': 'pressure-outlet',
                                                                                                'temperature_k': 300.0,
                                                                                                'turbulence_intensity': 0.015,
                                                                                                'viscosity_ratio': 10.0},
                                                                                     'symmetry': {'kind': 'symmetry'},
                                                                                     'throat_wall': {'heat_flux_w_m2': 0.0,
                                                                                                     'kind': 'wall'},
                                                                                     'wall': {'heat_flux_w_m2': 0.0,
                                                                                              'kind': 'wall'}},
                                                                      'fluid': {'density_law': 'ideal-gas',
                                                                                'molecular_weight_kg_kmol': 28.966,
                                                                                'name': 'air',
                                                                                'specific_heat_j_kg_k': 1006.43,
                                                                                'thermal_conductivity_w_m_k': 0.0242,
                                                                                'viscosity_pa_s': 1.7894e-05},
                                                                      'measurements': {'outlet_mdot': {'field': 'mass_flow_kg_s',
                                                                                                       'kind': 'surface',
                                                                                                       'per_zone': False,
                                                                                                       'reduction': 'integral',
                                                                                                       'role': 'outlet',
                                                                                                       'zones': ['outlet']},
                                                                                       'outlet_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'reduction': 'area_average',
                                                                                                    'role': 'outlet',
                                                                                                    'zones': ['outlet']},
                                                                                       'throat_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'plane': {'axis': 'x',
                                                                                                              'position_m': 0.15},
                                                                                                    'reduction': 'area_average',
                                                                                                    'zones': ['omp_plane_throat_p']}},
                                                                      'named_expressions': {'steadybackpressure': {'definition': '74666.3925 '
                                                                                                                                 '[Pa]',
                                                                                                                   'description': '',
                                                                                                                   'unit': 'Pa'}},
                                                                      'operating_point': {'characteristic_length_m': 0.2},
                                                                      'physics': {'compressible': True,
                                                                                  'energy': True,
                                                                                  'operating_pressure_pa': 0.0,
                                                                                  'solver': 'pressure-based',
                                                                                  'time_mode': 'steady',
                                                                                  'turbulence': 'sst-k-omega',
                                                                                  'viscous_heating': True},
                                                                      'regime': {'axisymmetric': False,
                                                                                 'compressible': True,
                                                                                 'energy': True,
                                                                                 'reacting': False,
                                                                                 'turbulent': True},
                                                                      'regions': {'solid': 'air'},
                                                                      'schema_version': 2,
                                                                      'solution': {'coupling': 'Coupled',
                                                                                   'initialization': 'hybrid',
                                                                                   'normalize_residuals': False,
                                                                                   'pseudo_time_method': 'off',
                                                                                   'residual_criteria': {'continuity': 5e-05,
                                                                                                         'energy': 1e-06,
                                                                                                         'k': 0.001,
                                                                                                         'omega': 0.001,
                                                                                                         'x-velocity': 0.001,
                                                                                                         'y-velocity': 0.001,
                                                                                                         'z-velocity': 0.001},
                                                                                   'residual_scaling': 'global',
                                                                                   'stages': [{'discretization': {},
                                                                                               'equations': {},
                                                                                               'iterations': 1600,
                                                                                               'monitor': {'absolute_tol_kg_s': 1e-10,
                                                                                                           'batch_iterations': 25,
                                                                                                           'consecutive': 3,
                                                                                                           'max_sample_age_s': 60,
                                                                                                           'min_span_iterations': 50,
                                                                                                           'observables': {'temperature:outlet': {'absolute_tol': 0.01,
                                                                                                                                                  'field': 'temperature_k',
                                                                                                                                                  'relative_tol': 0.0,
                                                                                                                                                  'role': 'outlet'}},
                                                                                                           'policy_version': 3,
                                                                                                           'recovery': [],
                                                                                                           'relative_tol': 0.001,
                                                                                                           'resample_attempts': 2,
                                                                                                           'residual_limits': {'continuity': 5e-05,
                                                                                                                               'energy': 1e-06,
                                                                                                                               'k': 0.001,
                                                                                                                               'omega': 0.001,
                                                                                                                               'x-velocity': 0.001,
                                                                                                                               'y-velocity': 0.001,
                                                                                                                               'z-velocity': 0.001},
                                                                                                           'residual_sources': {'continuity': 'explicit',
                                                                                                                                'energy': 'explicit',
                                                                                                                                'k': 'fluent-242-global',
                                                                                                                                'omega': 'fluent-242-global',
                                                                                                                                'x-velocity': 'fluent-242-global',
                                                                                                                                'y-velocity': 'fluent-242-global',
                                                                                                                                'z-velocity': 'fluent-242-global'},
                                                                                                           'segment_batches': 10,
                                                                                                           'stagnation_drop': 0.02,
                                                                                                           'window': 2},
                                                                                               'time_mode': 'steady'},
                                                                                              {'batch_time_steps': 1,
                                                                                               'boundary_updates': {'outlet': {'expressions': {'gauge_pressure_pa': {'amplitude_si': 12159.0,
                                                                                                                                                                     'compiled_expression': '(74676.525 '
                                                                                                                                                                                            '+ '
                                                                                                                                                                                            '12159.0*sin(2*pi*350.1408748021698[Hz]*t))[Pa]',
                                                                                                                                                                     'frequency_hz': 350.1408748021698,
                                                                                                                                                                     'mean_si': 74676.525,
                                                                                                                                                                     'phase_rad': 0.0,
                                                                                                                                                                     'type': 'sinusoidal',
                                                                                                                                                                     'unit_si': 'Pa'}},
                                                                                                                               'gauge_pressure_pa': '(74676.525 '
                                                                                                                                                    '+ '
                                                                                                                                                    '12159.0*sin(2*pi*350.1408748021698[Hz]*t))[Pa]'}},
                                                                                               'discretization': {},
                                                                                               'equations': {},
                                                                                               'inherit_solution': True,
                                                                                               'iterations': 10000,
                                                                                               'max_iter_per_step': 100,
                                                                                               'num_time_steps': 100,
                                                                                               'time_mode': 'transient',
                                                                                               'time_step_s': 2.85596e-05,
                                                                                               'transient_formulation': 'first-order-implicit'}]},
                                                                      'source': {'dimension': 3},
                                                                      'tolerances': {'energy_balance_abs_tol_w': 10.0,
                                                                                     'mass_balance_rel_tol': 0.005}},
 'f5ccaba3500cc831d892b9d44490b190ac2e00b4f4c0515530fef52216864295': {'boundaries': {'inlet': {'kind': 'pressure-inlet',
                                                                                               'supersonic_initial_gauge_pressure_pa': 74666.3925,
                                                                                               'temperature_k': 300.0,
                                                                                               'total_pressure_pa': 91192.5,
                                                                                               'turbulence_intensity': 0.015,
                                                                                               'viscosity_ratio': 10.0},
                                                                                     'outlet': {'gauge_pressure_pa': 74666.3925,
                                                                                                'kind': 'pressure-outlet',
                                                                                                'temperature_k': 300.0,
                                                                                                'turbulence_intensity': 0.015,
                                                                                                'viscosity_ratio': 10.0},
                                                                                     'symmetry': {'kind': 'symmetry'},
                                                                                     'throat_wall': {'heat_flux_w_m2': 0.0,
                                                                                                     'kind': 'wall'},
                                                                                     'wall': {'heat_flux_w_m2': 0.0,
                                                                                              'kind': 'wall'}},
                                                                      'fluid': {'density_law': 'ideal-gas',
                                                                                'molecular_weight_kg_kmol': 28.966,
                                                                                'name': 'air',
                                                                                'specific_heat_j_kg_k': 1006.43,
                                                                                'thermal_conductivity_w_m_k': 0.0242,
                                                                                'viscosity_pa_s': 1.7894e-05},
                                                                      'measurements': {'outlet_mdot': {'field': 'mass_flow_kg_s',
                                                                                                       'kind': 'surface',
                                                                                                       'per_zone': False,
                                                                                                       'reduction': 'integral',
                                                                                                       'role': 'outlet',
                                                                                                       'zones': ['outlet']},
                                                                                       'outlet_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'reduction': 'area_average',
                                                                                                    'role': 'outlet',
                                                                                                    'zones': ['outlet']},
                                                                                       'throat_p': {'field': 'pressure_pa',
                                                                                                    'kind': 'surface',
                                                                                                    'per_zone': False,
                                                                                                    'plane': {'axis': 'x',
                                                                                                              'position_m': 0.15},
                                                                                                    'reduction': 'area_average',
                                                                                                    'zones': ['omp_plane_throat_p']}},
                                                                      'operating_point': {'characteristic_length_m': 0.2},
                                                                      'physics': {'compressible': True,
                                                                                  'energy': True,
                                                                                  'operating_pressure_pa': 0.0,
                                                                                  'solver': 'density-based-implicit',
                                                                                  'time_mode': 'steady',
                                                                                  'turbulence': 'sst-k-omega'},
                                                                      'regime': {'axisymmetric': False,
                                                                                 'compressible': True,
                                                                                 'energy': True,
                                                                                 'reacting': False,
                                                                                 'turbulent': True},
                                                                      'regions': {'solid': 'air'},
                                                                      'schema_version': 2,
                                                                      'solution': {'courant_number': 25.0,
                                                                                   'flux_type': 'Roe-FDS',
                                                                                   'initialization': 'hybrid',
                                                                                   'normalize_residuals': False,
                                                                                   'residual_criteria': {'continuity': 0.001,
                                                                                                         'energy': 1e-06,
                                                                                                         'k': 0.001,
                                                                                                         'omega': 0.001,
                                                                                                         'x-velocity': 0.001,
                                                                                                         'y-velocity': 0.001,
                                                                                                         'z-velocity': 0.001},
                                                                                   'residual_scaling': 'global',
                                                                                   'stages': [{'discretization': {},
                                                                                               'equations': {},
                                                                                               'iterations': 1600,
                                                                                               'monitor': {'absolute_tol_kg_s': 1e-10,
                                                                                                           'batch_iterations': 25,
                                                                                                           'consecutive': 3,
                                                                                                           'max_sample_age_s': 60,
                                                                                                           'min_span_iterations': 50,
                                                                                                           'observables': {'temperature:outlet': {'absolute_tol': 0.01,
                                                                                                                                                  'field': 'temperature_k',
                                                                                                                                                  'relative_tol': 0.0,
                                                                                                                                                  'role': 'outlet'}},
                                                                                                           'policy_version': 3,
                                                                                                           'recovery': [],
                                                                                                           'relative_tol': 0.001,
                                                                                                           'resample_attempts': 2,
                                                                                                           'residual_limits': {'continuity': 0.001,
                                                                                                                               'energy': 1e-06,
                                                                                                                               'k': 0.001,
                                                                                                                               'omega': 0.001,
                                                                                                                               'x-velocity': 0.001,
                                                                                                                               'y-velocity': 0.001,
                                                                                                                               'z-velocity': 0.001},
                                                                                                           'residual_sources': {'continuity': 'fluent-242-global',
                                                                                                                                'energy': 'fluent-242-global',
                                                                                                                                'k': 'fluent-242-global',
                                                                                                                                'omega': 'fluent-242-global',
                                                                                                                                'x-velocity': 'fluent-242-global',
                                                                                                                                'y-velocity': 'fluent-242-global',
                                                                                                                                'z-velocity': 'fluent-242-global'},
                                                                                                           'segment_batches': 10,
                                                                                                           'stagnation_drop': 0.02,
                                                                                                           'window': 2},
                                                                                               'time_mode': 'steady'}]},
                                                                      'source': {'dimension': 3},
                                                                      'tolerances': {'energy_balance_abs_tol_w': 10.0,
                                                                                     'mass_balance_rel_tol': 0.005}}}


# The published coupled run predates replacement of the active solver graph.
_COUPLED_INPUT = {'acceptance': {'energy_balance_abs_tol_w': 10.0, 'mass_balance_rel_tol': 0.005},
 'boundaries': {'inlet': {'kind': 'pressure-inlet',
                          'supersonic_initial_gauge_pressure': {'confirmed': True,
                                                                'origin': 'PyFluent',
                                                                'unit': 'Pa',
                                                                'value': 74666.3925},
                          'temperature_k': 300.0,
                          'total_pressure': {'confirmed': True, 'origin': 'PyFluent', 'unit': 'Pa', 'value': 91192.5},
                          'turbulence_intensity': 0.015,
                          'viscosity_ratio': 10.0,
                          'zone': 'inlet'},
                'outlet': {'gauge_pressure': {'expression': 'steadybackpressure', 'type': 'expression', 'unit': 'Pa'},
                           'kind': 'pressure-outlet',
                           'temperature_k': 300.0,
                           'turbulence_intensity': 0.015,
                           'viscosity_ratio': 10.0,
                           'zone': 'outlet'},
                'symmetry': {'kind': 'symmetry', 'zone': 'symmetry'},
                'throat_wall': {'heat_flux_w_m2': 0.0, 'kind': 'wall', 'zone': 'solid:1'},
                'wall': {'heat_flux_w_m2': 0.0, 'kind': 'wall', 'zone': 'walls'}},
 'characteristic_length': {'confirmed': True, 'origin': 'PyFluent', 'unit': 'm', 'value': 0.2},
 'confirmed': True,
 'materials': {'air': {'density_law': 'ideal-gas',
                       'molecular_weight_kg_kmol': 28.966,
                       'name': 'air',
                       'specific_heat_j_kg_k': 1006.43,
                       'thermal_conductivity_w_m_k': 0.0242,
                       'viscosity_pa_s': 1.7894e-05}},
 'measurements': {'outlet_mdot': {'field': 'mass_flow_kg_s',
                                  'kind': 'surface',
                                  'reduction': 'integral',
                                  'role': 'outlet'},
                  'outlet_p': {'field': 'pressure_pa',
                               'kind': 'surface',
                               'reduction': 'area_average',
                               'role': 'outlet'},
                  'throat_p': {'field': 'pressure_pa',
                               'kind': 'surface',
                               'plane': {'axis': 'x', 'position_m': 0.15},
                               'reduction': 'area_average'}},
 'named_expressions': {'steadybackpressure': {'definition': '74666.3925 [Pa]', 'unit': 'Pa'}},
 'origin': 'PyFluent transient_compressible_nozzle_workflow.py, fixed mesh, SST and 300 K reference conditions',
 'physics': {'compressible': True,
             'energy': True,
             'operating_pressure_pa': 0.0,
             'solver': 'pressure-based',
             'time_mode': 'steady',
             'turbulence': 'sst-k-omega',
             'viscous_heating': True},
 'project_slug': 'pyfluent-09-nozzle-coupled-reference',
 'regions': {'solid': 'air'},
 'resources': {'max_cores': 2, 'max_ram_gb': 16.0, 'max_wall_seconds': 10800, 'min_free_disk_gb': 8.0},
 'schema_version': 2,
 'solution': {'coupling': 'Coupled',
              'initialization': 'hybrid',
              'pseudo_time_method': 'off',
              'residual_criteria': {'continuity': 5e-05, 'energy': 1e-06},
              'stages': [{'iterations': 1600, 'monitor': {'batch_iterations': 25}, 'time_mode': 'steady'},
                         {'batch_time_steps': 1,
                          'boundary_updates': {'outlet': {'gauge_pressure': {'amplitude': 12159.0,
                                                                             'frequency_hz': 350.1408748021698,
                                                                             'mean': 74676.525,
                                                                             'type': 'sinusoidal',
                                                                             'unit': 'Pa'}}},
                          'inherit_solution': True,
                          'max_iter_per_step': 100,
                          'monitor': None,
                          'num_time_steps': 100,
                          'time_mode': 'transient',
                          'time_step_s': 2.85596e-05,
                          'transient_formulation': 'first-order-implicit'}]},
 'source': {'cell_count': 16088,
            'coord_unit': 'm',
            'dimension': 3,
            'kind': 'case',
            'rel_path': 'inputs/geometry/volume.cas.h5',
            'sha256': '77004b45cc600f3d06468a82253afe7875dbe1a690605587d9e27d5b667857ee'},
 'title': '稳态喷管建场与正弦背压传播'}


def _physical_sha(raw, summary):
    if summary.get("physical_projection_version", 1) != 1:
        raise ValueError("unknown archive projection")
    return canonical_digest(_ARCHIVED_PROJECTIONS[canonical_digest(raw)])


class TransientVerification(unittest.TestCase):
    def _check_artifacts(self, folder, hashes):
        for filename, expected in hashes.items():
            with self.subTest(artifact=filename):
                self.assertEqual(hashlib.sha256((folder / filename).read_bytes()).hexdigest(), expected)

    def test_cylinder_history_window_and_frequency(self):
        folder = TESTS / "fixtures" / "cylinder_re100"
        summary = _load(folder, "live_comparison.json")
        self._check_artifacts(folder, summary["artifacts_sha256"])
        spec = _load(folder, "spec_light.json")
        spec["source"].update(sha256=summary["mesh_sha256"], cell_count=summary["cell_count"])
        self.assertEqual(_physical_sha(spec, summary), summary["physical_sha256"])
        stage = spec["solution"]["stages"][0]
        monitor = stage["transient_monitor"]
        window = TransientStatsWindow(**{k: monitor[k] for k in (
            "burn_in_time_s", "min_window_s", "min_samples", "mean_rel_tol", "mean_abs_tol")})
        samples = []
        with (folder / "force-history.csv").open(encoding="utf-8", newline="") as stream:
            for index, row in enumerate(csv.DictReader(stream), start=1):
                t = float(row["flow_time_s"])
                self.assertAlmostEqual(t, index * stage["time_step_s"] * monitor["batch_time_steps"])
                self.assertEqual(json.loads(row["unconverged_steps"]), [])
                metrics = {k: float(row[k]) for k in ("cl", "cd", "net_mass_flow_kg_s")}
                window.observe(time_s=t, inner_converged=True, metrics=metrics)
                samples.append(TransientSample(time_s=t, inner_converged=True, metrics=metrics))
        self.assertEqual(len(samples) * monitor["batch_time_steps"], stage["num_time_steps"])
        self.assertEqual(window.evaluate()["verdict"], "EVIDENCE-COMPLETE")
        args = dict(burn_in_time_s=monitor["burn_in_time_s"],
                    characteristic_length_m=spec["characteristic_length"]["value"],
                    characteristic_velocity_m_s=monitor["characteristic_velocity_m_s"])
        lift = compute_time_series_stats(samples, "cl", **args)
        drag = compute_time_series_stats(samples, "cd", **args)
        self.assertEqual(lift["sample_count"], 201)
        self.assertAlmostEqual(lift["strouhal"], summary["cl"]["strouhal"])
        self.assertAlmostEqual(lift["strouhal"], 0.165, delta=0.01)
        self.assertAlmostEqual(drag["dominant_freq_hz"], summary["cd_offline"]["dominant_freq_hz"])
        self.assertLess(abs(drag["dominant_freq_hz"] - 2 * lift["dominant_freq_hz"]), summary["frequency_spacing_hz"])
        for i, interval in enumerate(((100, 150), (150, 200))):
            half = [p for p in samples if interval[0] <= p.time_s <= interval[1]]
            rms = compute_time_series_stats(half, "cl")["rms_fluctuation"]
            self.assertAlmostEqual(rms, summary["cl_rms_halves"][i])
        first, last = summary["cl_rms_halves"]
        self.assertLess(abs(last / first - 1), 0.10)

    def test_independent_steady_run_preserves_the_original_first_stage(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "steady-verification.json")
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
        original = _load(folder, "spec_extended.json")
        original["project_slug"] = raw["project_slug"]
        original["solution"]["stages"] = original["solution"]["stages"][:1]
        self.assertEqual(raw, original)
        self.assertTrue(summary["reloaded"])
        self.assertFalse(summary["physical_pass_signed"])
        self.assertEqual(summary["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(summary["flux_verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(summary["flux_type"], raw["solution"]["flux_type"])
        self.assertEqual(summary["solver"], raw["physics"]["solver"])
        flows = summary["fluxes"]
        mass = abs(flows["inlet"]["mass_flow_kg_s"] + flows["outlet"]["mass_flow_kg_s"])
        heat = abs(math.fsum(q["heat_rate_w"] for q in flows.values()))
        self.assertLessEqual(heat, raw["acceptance"]["energy_balance_abs_tol_w"])
        self.assertLessEqual(mass / flows["inlet"]["mass_flow_kg_s"], raw["acceptance"]["mass_balance_rel_tol"])
        for zone in ("inlet", "outlet"):
            self.assertTrue(summary["ports"][zone]["matches"])
            self.assertAlmostEqual(summary["ports"][zone]["net_kg_s"], flows[zone]["mass_flow_kg_s"])

    def test_nozzle_transport_estimates_do_not_change_audit(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        run = _load(folder, "live_comparison.json")["solve"]
        data = _load(folder, "port-transport.json")
        self.assertEqual(data["time_history_sha256"], run["transient"]["time_history_sha256"])
        self.assertFalse(data["included_in_balance"])
        self.assertEqual(data["verdict"], "FAIL")
        self.assertEqual([s["step"] for s in data["samples"]], [0, 25, 50, 75, 100])
        snapshots = [run["steady"], *run["transient"]["symmetry_snapshots"]]
        for row, archive in zip(data["samples"], snapshots, strict=True):
            for name in ("cas_sha256", "dat_sha256"):
                self.assertEqual(row[name], archive[name])
            delta = row["energy_rate_w"] - row["boundary_heat_rate_w"]
            self.assertAlmostEqual(row["signed_defect_w"], delta)
            for port in row["port_diagnostics"].values():
                self.assertLess(port["max_abs_convective_defect_w"], 1e-12)
        self.assertAlmostEqual(delta, run["transient"]["terminal_balance"]["matrix"][1]["observed"])
        self.assertGreater(delta, 10.)

    def test_coupled_run_closes_at_both_enthalpy_references(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "coupled-verification.json")["solve"]
        self.assertEqual(summary["spec"], "spec_coupled.json")
        raw = _COUPLED_INPUT
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
        original = _load(folder, "spec_extended.json")
        for name in ("source", "materials", "regions", "measurements", "acceptance"):
            self.assertEqual(raw[name], original[name])
        self.assertEqual(raw["acceptance"]["energy_balance_abs_tol_w"], 10.)
        self.assertEqual(raw["physics"]["solver"], "pressure-based")
        self.assertIs(raw["physics"]["viscous_heating"], True)
        self.assertEqual(summary["coupling"], "Coupled")
        self.assertEqual(summary["step_balance_counts"], {"EVIDENCE-COMPLETE": 100})
        self.assertEqual(summary["verdict"], "EVIDENCE-COMPLETE")
        self.assertTrue(summary["reloaded"])
        self.assertFalse(summary["physical_pass_signed"])
        self.assertIs(summary["energy_options"]["viscous_heating"], True)
        self.assertIs(summary["energy_options"]["viscous_dissipation"], True)
        self.assertIs(summary["energy_options"]["inlet_diffusion"], True)
        self._check_artifacts(folder / "coupled", summary["assets_sha256"])
        cfg = raw["solution"]["stages"][1]
        baseline = original["solution"]["stages"][1]
        for name in ("num_time_steps", "time_step_s", "boundary_updates", "transient_formulation"):
            self.assertEqual(cfg[name], baseline[name])
        ref = summary["reference_check"]
        cp = raw["materials"]["air"]["specific_heat_j_kg_k"]
        shift = ref["shift_j_kg"]
        self.assertAlmostEqual(shift / cp, ref["zero_temperature_k"])
        dt = cfg["time_step_s"]
        previous = summary["transient"]["initial_inventory"]
        mass, energy = previous["mass_kg"], previous["energy_j"]
        errors = []
        with (folder / "coupled" / "time-history.csv").open(encoding="utf-8", newline="") as stream:
            for step, row in enumerate(csv.DictReader(stream), 1):
                self.assertEqual(step, int(row["step"]))
                self.assertEqual(row["converged"], "True")
                self.assertLessEqual(float(row["energy_residual"]), 1e-6)
                self.assertLessEqual(int(row["inner_iterations"]), cfg["max_iter_per_step"])
                self.assertAlmostEqual(float(row["time_s"]), step * dt, places=12)
                command = 74676.525 + 12159. * math.sin(2200. * step * dt)
                self.assertAlmostEqual(float(row["outlet_pa"]), command, delta=0.01)
                m, e = float(row["mass_kg"]), float(row["energy_j"])
                net = float(row["inlet_kg_s"]) + float(row["outlet_kg_s"])
                q = float(row["net_heat_w"])
                native = (e - energy) / dt - q
                shifted = ((e + shift * m) - (energy + shift * mass)) / dt - (q + shift * net)
                effect = shift * ((m - mass) / dt - net)
                self.assertAlmostEqual(shifted - native, effect, delta=2e-7)
                self.assertAlmostEqual(abs(native), float(row["energy_closure_abs_w"]), places=6)
                self.assertLessEqual(max(abs(native), abs(shifted)), 10.)
                self.assertLessEqual(abs((m - mass) / dt - net) / float(row["inlet_kg_s"]), .005)
                errors.append((abs(native), abs(shifted), abs(effect)))
                mass, energy = m, e
        self.assertEqual(len(errors), cfg["num_time_steps"])
        for i, key in enumerate(("native_defect_w", "shifted_defect_w", "reference_effect_w")):
            values = [e[i] for e in errors]
            self.assertAlmostEqual(max(values), ref["peaks"][key]["value"], delta=2e-7)
            self.assertEqual(values.index(max(values)) + 1, ref["peaks"][key]["step"])

    def test_nozzle_time_series_pressure_and_storage(self):
        folder = TESTS.parent / "demo" / "aero-compressible-transient" / "09-transient-compressible-nozzle"
        summary = _load(folder, "live_comparison.json")["solve"]
        self._check_artifacts(folder / "assets", summary["assets_sha256"])
        raw = _load(folder, summary["spec"])
        self.assertEqual(_physical_sha(raw, summary), summary["physical_sha256"])
        spec = _ARCHIVED_PROJECTIONS[canonical_digest(raw)]
        stage = raw["solution"]["stages"][1]
        law = stage["boundary_updates"]["outlet"]["gauge_pressure"]
        step = stage["time_step_s"]
        stats = summary["transient"]
        previous = stats["initial_inventory"]
        errors = []
        with (folder / "assets" / "time-history.csv").open(encoding="utf-8", newline="") as stream:
            for i, row in enumerate(csv.DictReader(stream), start=1):
                self.assertEqual(int(row["step"]), i)
                self.assertEqual(row["converged"], "True")
                self.assertTrue(0 < int(row["inner_iterations"]) <= stage["max_iter_per_step"])
                self.assertLessEqual(float(row["energy_residual"]), spec["solution"]["residual_criteria"]["energy"])
                t = float(row["time_s"])
                self.assertAlmostEqual(t, step * i, places=12)
                pressure = law["mean"] + law["amplitude"] * math.sin(2 * math.pi * law["frequency_hz"] * t)
                self.assertAlmostEqual(float(row["command_pa"]), pressure, places=6)
                self.assertAlmostEqual(float(row["outlet_pa"]), pressure, delta=0.01)
                self.assertGreater(float(row["throat_pa"]), 0.)
                current = {k: float(row[k]) for k in ("mass_kg", "energy_j")}
                inlet, outlet = float(row["inlet_kg_s"]), float(row["outlet_kg_s"])
                self.assertGreater(inlet, 0.)
                self.assertLess(outlet, 0.)
                mass = abs((current["mass_kg"] - previous["mass_kg"]) / step - (inlet + outlet)) / inlet
                energy = abs((current["energy_j"] - previous["energy_j"]) / step - float(row["net_heat_w"]))
                self.assertAlmostEqual(mass, float(row["mass_closure_rel"]), places=9)
                self.assertAlmostEqual(energy, float(row["energy_closure_abs_w"]), places=6)
                errors.append((mass, energy))
                previous = current
        self.assertEqual(len(errors), stage["num_time_steps"])
        self.assertAlmostEqual(max(m for m, _ in errors), stats["max_mass_closure_rel"])
        self.assertAlmostEqual(max(e for _, e in errors), stats["max_energy_closure_abs_w"])
        self.assertEqual(sum(e > raw["acceptance"]["energy_balance_abs_tol_w"] for _, e in errors), stats["steps_above_10_w"])
        self.assertLessEqual(errors[-1][0], raw["acceptance"]["mass_balance_rel_tol"])
        self.assertGreater(errors[-1][1], raw["acceptance"]["energy_balance_abs_tol_w"])
        self.assertEqual(summary["verdict"], "FAIL")
        self.assertEqual(stats["terminal_balance"]["overall_verdict"], "FAIL")
        self.assertEqual(stats["steps_above_10_w"], 28)
        self.assertAlmostEqual(stats["terminal_balance"]["matrix"][1]["observed"], errors[-1][1])
        self.assertEqual([snapshot["step"] for snapshot in stats["symmetry_snapshots"]], [25, 50, 75, 100])
        sensitivity = _load(folder, "live_comparison.json")["energy_sensitivity"]
        checkpoint = stats["symmetry_snapshots"][2]
        for key in ("cas_sha256", "dat_sha256"):
            self.assertEqual(sensitivity["restart_" + key], checkpoint[key])
        self.assertAlmostEqual(sensitivity["start_time_s"], checkpoint["time_s"], places=12)
        self.assertAlmostEqual(sensitivity["end_time_s"], stats["end_s"], places=12)
        trial = sensitivity["energy_closure_abs_w"]
        self.assertEqual(len(trial), len(errors) - checkpoint["step"])
        changes = [abs(a - b) for (_, a), b in zip(errors[checkpoint["step"]:], trial, strict=True)]
        self.assertAlmostEqual(max(changes), sensitivity["largest_change_vs_original_w"])
        self.assertEqual(sum(e > raw["acceptance"]["energy_balance_abs_tol_w"] for e in trial), 15)
        self.assertEqual(sensitivity["verdict"], "FAIL")


import tempfile
from unittest.mock import Mock, patch
from demo import replay_live
from omp_platform.jobs.convergence import Convergence
from omp_platform.ir import compile_case_graph


class LiveDemoReplay(unittest.TestCase):
    def test_delivery_requires_all_gates_and_a_current_registered_report(self):
        from omp_platform.store import sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            store = Mock(run_dir=Path(tmp).resolve())
            gates = [dict(gate_id=k, verdict=replay_live.COMPLETE) for k in replay_live.GATES]
            store.list_gates.return_value = gates[:-1]
            self.assertEqual(replay_live.delivery_check(store)["verdict"], "UNKNOWN")
            store.list_gates.return_value = gates
            store.list_artifacts.return_value = []
            self.assertEqual(replay_live.delivery_check(store)["reason"], "missing_report")
            report = store.run_dir / "result/report.md"
            report.parent.mkdir()
            report.write_bytes(b"report")
            store.list_artifacts.return_value = [dict(rel_path="result/report.md", sha256=sha256_file(report), pruned=False)]
            with patch.object(replay_live, "check_report_sync", return_value={"status": "stale"}):
                self.assertEqual(replay_live.delivery_check(store)["reason"], "report_not_current")
            report.write_bytes(b"drift")
            self.assertEqual(replay_live.delivery_check(store)["verdict"], "FAIL")

    def test_missing_archive_is_unknown_and_does_not_create_a_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = replay_live.replay_archive(Path(tmp))
            self.assertEqual(result["overall_verdict"], "UNKNOWN")
            self.assertEqual(len(result["cases"]), 9)
            self.assertEqual(result["complete"], 0)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            with self.assertRaises(ValueError):
                replay_live.replay_run(Path(tmp), {"path": "../foreign/runs/test"})

    def test_replay_stops_at_mismatched_pins_and_requires_field_hashes(self):
        pin = dict(path="example/runs/a", spec_sha256="frozen", receipt_sha256="bound")
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay_live, "RunStore") as store, \
                patch.object(replay_live, "audit_run_integrity", return_value=dict(ok=True, run_id="a")), \
                patch.object(replay_live, "verified_solution") as solution, \
                patch.object(replay_live, "evidence_check") as evidence:
            root = Path(tmp).resolve()
            db = root / pin["path"] / ".evidence/state.db"
            db.parent.mkdir(parents=True)
            db.touch()
            store.return_value.verify_spec_snapshot_integrity.return_value = dict(
                ok=True, anchored=True, spec_sha256="frozen", spec={})
            result = replay_live.replay_run(root, dict(pin, spec_sha256="other"))
            self.assertEqual(result["verdict"], "FAIL")
            solution.assert_not_called()
            solution.return_value = ({}, {"receipt_sha256": "other"})
            result = replay_live.replay_run(root, pin)
            self.assertEqual(result["verdict"], "FAIL")
            solution.assert_called_once_with(store.return_value, verify_fields=True)
            evidence.assert_not_called()

    def test_both_independent_design_points_are_required(self):
        pins = json.loads(replay_live.INDEX.read_bytes())
        self.assertEqual(set(pins), set(replay_live.CASES))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pins.json"
            with patch.object(replay_live, "INDEX", path), patch.object(
                    replay_live, "replay_run", return_value={"verdict": "EVIDENCE-COMPLETE"}):
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 9)
                points = pins["03-parametric-static-mixer"]
                points.pop()
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 8)
                points.append(points[0])
                path.write_text(json.dumps(pins), encoding="utf8")
                self.assertEqual(replay_live.replay_archive(Path(tmp))["complete"], 8)
        self.assertEqual(replay_live.aggregate(["UNKNOWN", "FAIL"]), "FAIL")

    def test_selected_force_must_be_finite_and_stable(self):
        from tests._demo_fixtures import planar_isothermal
        raw = planar_isothermal()
        raw["observations"] = {
            "cd_ahmed": dict(target=dict(kind="boundary", role="outlet"),
                             field=dict(kind="standard", name="pressure"), reduction="area-average", monitor_tol=.0001),
        }
        spec = compile_case_graph(raw)["spec"]
        monitor = spec["execution"]["stages"][0]["monitor"]
        for invalid in (["absent"], ["cd_ahmed", "cd_ahmed"], ["cl_ahmed"]):
            monitor["measurements"] = invalid
            with self.assertRaises(ValueError):
                Convergence.from_spec(spec, 0)
        monitor["measurements"] = ["cd_ahmed"]
        tracker = Convergence.from_spec(spec, 0)
        fluxes = {tracker.roles[role]: dict(mass_flow_kg_s=rate, pressure_pa=pressure)
                  for role, rate, pressure in (("inlet", 1., 12.), ("outlet", -1., 10.))}
        residuals = dict.fromkeys(tracker.policy["residual_limits"], 1.e-9)
        with self.assertRaisesRegex(ValueError, "invalid_monitored_measurement"):
            tracker.sample(residuals, fluxes, 0., iteration=1)
        for i in range(1, 21):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i * 25,
                                    measurements={"cd_ahmed": .3 + (.01 * (i % 2) if i <= 10 else 0.)})
            if i == 10:
                self.assertIn("unstable_observables", sample["reasons"])
        self.assertEqual(sample["decision"], "converged")
