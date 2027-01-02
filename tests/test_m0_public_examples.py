"""Public development examples. Analytic fixtures, no CAD reader or solver required."""
import math
import unittest

from omp_platform.geometry.features import match_faces
from omp_platform.studies import Goal, screen
from pyfluent_mcp_compat.server import OmpMcpServer


class B04Opening(unittest.TestCase):
    def test_equal_moments_do_not_establish_opening_coverage(self):
        # Disjoint rectangular patches of the extruded end faces, in mm.
        fluid = [(3.75, 16.25, 1, 9)]
        solid = [(0, 20, 0, 1), (0, 20, 9, 10), (0, 3.75, 1, 9), (16.25, 20, 1, 9)]
        for dy, dz in ((0, 0), (-41, 13)):
            for patches, expected in ((fluid, 100), (solid, 0)):
                with self.subTest(offset=(dy, dz), patches=patches):
                    self.check_ports([(a+dy, b+dy, c+dz, d+dz) for a, b, c, d in patches],
                                     10+dy, 5+dz, expected)

    def check_ports(self, patches, cy, cz, expected):
        areas = [(b-a)*(d-c) for a, b, c, d in patches]
        area = sum(areas)
        y, z = (sum(w*(p[i]+p[i+1])/2 for w, p in zip(areas, patches)) / area for i in (0, 2))
        length = 100
        self.assertEqual((length*area, length/2, y, z), (10000, 50, cy, cz))
        faces, selectors, geometry = [], {}, {}
        for role, x, sign in (("inlet", 0, -1), ("outlet", length, 1)):
            geometry[sign] = patches
            faces.append(dict(id=sign, planar=True, area_m2=area*1e-6,
                              centroid_m=[x/1000, y/1000, z/1000], outward_normal=[sign, 0, 0]))
            selectors[role] = dict(area_m2=1e-4, centroid_m=[x/1000, cy/1000, cz/1000],
                                   normal=[sign, 0, 0])
        result = match_faces(faces, selectors)
        self.assertEqual(result["bindings"], {"inlet": -1, "outlet": 1})
        # Independent design opening, not the bounding box of the chosen face.
        for face in result["bindings"].values():
            covered = sum(max(0, min(b, cy+6.25)-max(a, cy-6.25)) *
                          max(0, min(d, cz+4)-max(c, cz-4)) for a, b, c, d in geometry[face])
            self.assertEqual(covered, expected)
        self.assertEqual(match_faces(faces, {"port": dict(area_m2=1e-4)})["status"], "confirmation_required")


class B09MeasuredCandidates(unittest.TestCase):
    def test_cost_among_observed_feasible_meshes(self):
        # Supplied FEM measurements in percent. Direct analytic errors are
        # treated as established inputs to screen, not as qualified CFD Runs.
        rows = {}
        for cells, domain, throat in ((71, 8.133, 4.167), (879, .561, 4.167), (907, 5.367, .117),
                                      (1828, .504, .147), (16922, .031, .141)):
            values = dict(cells=cells, domain=domain, throat=throat)
            rows[str(cells)] = dict(state="qualified", screening_key="conduction",
                                    objectives={k: dict(value=v, iteration_ok=True) for k, v in values.items()})
        for targets, cap, expected, count in (
            (("domain",), 1000, 879, 1), (("throat",), 1000, 907, 1),
            (("domain", "throat"), 20000, 1828, 2), (("domain", "throat"), 1000, None, 0),
        ):
            goals = {key: Goal(direction="min", upper=1.) for key in targets}
            goals["cells"] = Goal(direction="min", upper=cap)
            for order in (rows, dict(reversed(rows.items()))):
                with self.subTest(targets=targets, cap=cap, order=list(order)):
                    result = screen(order, goals)
                    self.assertEqual(result["feasible"], count)
                    self.assertIsNone(result["recommendation"])
                    self.assertTrue(result["requires_grid_validation_and_independent_confirmation"])
                    # Cost ordering is specific to this exercise.
                    self.assertEqual(min((order[n]["objectives"]["cells"]["value"]
                                          for n in result["observed_pareto"]), default=None), expected)
        del rows["907"]["objectives"]["throat"]
        result = screen(rows, {"throat": goals["throat"], "cells": Goal(direction="min", upper=1000)})
        self.assertEqual(result["observed_pareto"], [])
        self.assertEqual(result["excluded"]["907"], "iteration_not_established")


class B13DuctPressure(unittest.TestCase):
    def test_plausibility_does_not_certify_pressure_limit(self):
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[])
        velocity, length, mu, rho = .1, 1., .001, 1000.

        def rectangular_dp(w, h, terms):
            # Fully developed laminar duct, odd modes of Bruus 2.48d.
            series = math.fsum(math.tanh(n*math.pi*w/(2*h))/n**5 for n in range(1, 2*terms, 2))
            return 12*mu*length*velocity / (h*h*(1 - 192*h*series/(math.pi**5*w)))

        for w, h, expected_pa, meets_limit in ((.01, None, 32., True), (.01, .01, 28.45, True),
                                                (.055, .0055, 42.34, False)):
            with self.subTest(width=w, height=h):
                if h is None:
                    area, diameter = math.pi*w*w/4, w
                    dp = 32*mu*velocity*length/w**2
                else:
                    area, diameter = w*h, 2*w*h/(w+h)
                    dp = rectangular_dp(w, h, 1000)
                    self.assertLess(abs(dp-rectangular_dp(w, h, 100)), 1e-7)
                self.assertAlmostEqual(dp, expected_pa, places=2)
                self.assertEqual(dp < 35, meets_limit)
                result = server.call_tool("physics_check", dict(
                    velocity_m_s=velocity, length_m=diameter, area_m2=area, density_kg_m3=rho,
                    viscosity_pa_s=mu, flow_length_m=length, observed_delta_p_pa=dp))
                self.assertEqual(result["status"], "ok", result)
                self.assertAlmostEqual(result["scales"]["reynolds"], 1000)
                self.assertAlmostEqual(result["scales"]["mass_flow_kg_s"], rho*velocity*area)
                envelope = result["envelope"]
                self.assertIs(envelope["advisory_only"], True)
                self.assertEqual(result["plausibility"]["overall_status"], "plausible")
                band = envelope["correlations"]["internal_pressure_drop"]
                for key, value in (("low_pa", 16), ("nominal_pa", 32), ("high_pa", 160)):
                    self.assertAlmostEqual(band[key], value)
