"""Offline field diagnostics and real MCP stdio interactions on temporary Runs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import anyio
from mcp.client import Client
from mcp.types import ElicitResult, ResourceUpdatedNotification

from omp_platform.physics import audit_field_physicality as audit
from pyfluent_mcp_compat.server import OmpMcpServer, build_mcp_app
from scripts.check_tool_surface import isolated_stdio
from tests._demo_fixtures import prepare_synthetic_project
from tests.test_pub_checkpoints import segmented
from tests.workstation import isolated_workstation


class Physicality(unittest.TestCase):
    def failed(self, code, **inputs):
        result = audit(**inputs)
        self.assertEqual(result["verdict"], "FAIL", result)
        self.assertIn(code, [row["code"] for row in result["violations"]])
        for row in result["violations"]:
            self.assertEqual(row["severity"], "fail")
            self.assertTrue({"field", "measured", "limit", "message"} <= row.keys())
        json.dumps(result, allow_nan=False)

    def test_complete_and_missing(self):
        result = audit(fields=dict(temperature_k=[300, 301], absolute_pressure_pa=[100000],
                                   density_kg_m3=[1], k=[0], epsilon=[1], omega=[2],
                                   turbulent_viscosity_ratio=[0], volume_fraction=[0, 1]),
                       boundary_temperature_range_k=[300, 301], species_mass_fractions=[[0, .3], [1, .7]],
                       outlet_normal_velocity=[1, 0], profile_values=[0, 3, 4, 3, 0])
        self.assertEqual(result["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(result["checked_count"], 13)
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["warnings"], [])
        for inputs in ({}, dict(fields={"unknown": [1]}), dict(profile_values=[1, 2, 3, 4]),
                       dict(fields={"k": []}, outlet_normal_velocity=[], profile_values=[])):
            result = audit(**inputs)
            self.assertEqual((result["checked_count"], result["verdict"], result["reason"]),
                             (0, "UNKNOWN", "no_evaluable_field_inputs"))

    def test_bounds_and_extrema(self):
        for name in ("temperature_k", "static_temperature_k", "TOTAL_TEMPERATURE_K"):
            self.failed("non_positive_absolute_temperature", fields={name: [0]})
            for value in (299.49, 310.51):
                self.failed("temperature_extrema_violation", fields={name: [value]},
                            boundary_temperature_range_k=[300, 310])
            for options in (dict(fields={name: [325]}, has_heat_source=True, boundary_temperature_range_k=[300, 310]),
                            dict(fields={name: [299, 1301]}, boundary_temperature_range_k=[300, 1300])):
                self.assertEqual(audit(**options)["verdict"], "EVIDENCE-COMPLETE")
        for key, value, code in (
            ("absolute_pressure_pa", -1, "non_positive_absolute_pressure"),
            ("density_kg_m3", 0, "non_positive_density"),
            ("k", -1, "negative_turbulent_kinetic_energy"),
            ("turbulent_kinetic_energy", -1, "negative_turbulent_kinetic_energy"),
            ("turbulent_viscosity_ratio", -.1, "negative_turbulent_viscosity_ratio"),
            ("epsilon", 0, "non_positive_dissipation_rate"),
            ("specific_dissipation_rate", 0, "non_positive_specific_dissipation_rate"),
            ("volume_fraction", 1.002, "volume_fraction_bounds"),
            ("volume_fraction", -.002, "volume_fraction_bounds"),
        ):
            self.failed(code, fields={key: [value]})
        for rule in (dict(min=1), dict(max=-1), dict(strictly_positive=True)):
            self.failed("field_bounds_violation", fields={"scalar": [0]}, field_bounds={"scalar": rule})
        self.failed("species_fraction_bounds", species_mass_fractions=[[1.1], [-.1]])
        self.failed("species_sum_violation", species_mass_fractions=[[.5, .3], [.5, .6]])

    def test_numbers_and_shapes(self):
        for value in (float("nan"), float("inf"), True):
            for inputs in (dict(fields={"k": [value]}), dict(species_mass_fractions=[[value]]),
                           dict(outlet_normal_velocity=[value]), dict(boundary_temperature_range_k=[1, value]),
                           dict(outlet_normal_velocity=[1], outlet_face_areas=[value]), dict(profile_values=[value])):
                if value is True:
                    with self.assertRaises(ValueError):
                        audit(**inputs)
                else:
                    self.failed("non_finite_values", **inputs)
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[])
        for inputs in (dict(species_mass_fractions=[[1], [0, 1]]), dict(species_mass_fractions=[[]]),
                       dict(boundary_temperature_range_k=[0, 1]), dict(boundary_temperature_range_k=[3, 2]),
                       dict(boundary_temperature_range_k=[1]), dict(outlet_face_areas=[1]),
                       dict(outlet_normal_velocity=[1], outlet_face_areas=[1, 2]),
                       dict(outlet_normal_velocity=[1], outlet_face_areas=[0]),
                       dict(field_bounds={"x": {"min": 3, "max": 2}}), dict(max_backflow_fraction=1.1),
                       dict(fields={"k": [False]}), dict(fraction_tolerance=-1), dict(has_heat_source=1)):
            with self.subTest(inputs=inputs):
                with self.assertRaises(ValueError):
                    audit(**inputs)
                result = server.call_tool("validation_audit", dict(mode="physicality", **inputs))
                self.assertEqual((result["status"], result["error_code"]), ("error", "invalid_arguments"))

    def test_outlet_and_profiles(self):
        velocity = [-2, 1]
        self.failed("outlet_backflow_exceeded", outlet_normal_velocity=velocity, outlet_face_areas=[6, 94])
        result = audit(outlet_normal_velocity=velocity, outlet_face_areas=[2, 98])
        self.assertEqual(result["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(result["warnings"][0]["code"], "minor_outlet_backflow")
        backflow = result["checks"]["backflow"]
        self.assertEqual(backflow["backflow_fraction"], .02)
        self.assertAlmostEqual(backflow["backflow_flux_ratio"], 4 / 98)
        backflow = audit(outlet_normal_velocity=[-1, 0])["checks"]["backflow"]
        self.assertEqual(backflow["backflow_fraction"], .5)
        self.assertIsNone(backflow["backflow_flux_ratio"])
        self.failed("checkerboard_oscillation", profile_values=[0, 1, 0, 1, 0, 1])
        for values in (range(6), [0, 3, 4, 3, 0], [1, .8, .1, .8, 1], [0, .8, .96, .99, 1], [1]*6):
            self.assertEqual(audit(profile_values=values)["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(audit(profile_values=[1]*6)["checks"]["checkerboard"],
                         dict(sign_flip_fraction=0, roughness_ratio=0))

    def test_cli(self):
        def invoke(*args, stdin=""):
            proc = subprocess.run([sys.executable, "-m", "omp_fluent_mcp.cli", "audit-field", *args],
                                  input=stdin, capture_output=True, encoding="utf-8", timeout=30)
            self.assertTrue(proc.stdout, proc.stderr)
            return proc.returncode, json.loads(proc.stdout)

        point = json.dumps(dict(fields={"k": [0]}))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "field.json"
            path.write_text(point, encoding="utf-8")
            for code, result in (invoke("--input", str(path)), invoke(stdin=point)):
                self.assertEqual((code, result["verdict"]), (0, "EVIDENCE-COMPLETE"))
        code, result = invoke(stdin='{"fields":{"k":[-1]}}')
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        for bad in ('{"fields":{"k":[true]}}', '{"fields":{}, "fields":{}}'):
            code, result = invoke(stdin=bad)
            self.assertEqual((code, result["error_code"]), (1, "invalid_arguments"))

    def test_demo_identities(self):
        from tests.test_v5_2_enhancements import DemoIdentity
        DemoIdentity("test_baseline").test_baseline()


class Runtime(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.enterContext(isolated_workstation(self.root))

    def test_transport_failure_preserves_write(self):
        from mcp.server.mcpserver import Context

        project = prepare_synthetic_project(self.root / "projects", "01-mixing-elbow", slug="alpha")
        run = project / "runs/r1"
        app = build_mcp_app(OmpMcpServer(backend_mode="fake", allowed_roots=[self.root]))

        async def scenario():
            async with Client(app) as client:
                with (patch.object(Context, "report_progress", side_effect=OSError),
                      patch.object(Context, "info", side_effect=OSError),
                      patch.object(Context, "notify_resource_updated", side_effect=OSError)):
                    result = await client.call_tool("create_run", dict(run_dir=str(run), decision="offline"))
                self.assertFalse(result.is_error, result.content)
                receipt = await client.read_resource("omp://project/alpha/run/r1/summary")
                self.assertEqual(json.loads(receipt.contents[0].text)["run_meta"]["run_id"], "r1")

        anyio.run(scenario)

    def test_wire_events(self):
        project = prepare_synthetic_project(self.root / "projects", "01-mixing-elbow", slug="alpha")
        run = dict(run_dir=str(project / "runs/r1"))
        base = "omp://project/alpha"
        summary = base + "/run/r1/summary"
        created = [summary, base + "/runs", base + "/run/r1/spec"]
        updates, logs, steps = [], [], []

        async def message(event):
            if isinstance(event, ResourceUpdatedNotification):
                updates.append(str(event.params.uri))

        async def logging(params):
            logs.append(params.data)

        async def progress(value, total, text):
            steps.append((value, total, text))

        async def checked(client, name, args, expected):
            steps.clear()
            logs.clear()
            updates.clear()
            result = await client.call_tool(name, args, progress_callback=progress)
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(steps, [(0, 2, f"Starting {name}"), (2, 2, f"Completed {name}: ok")])
            self.assertEqual(logs, [dict(event="tool_start", tool=name),
                                    dict(event="tool_finish", tool=name, status="ok", error_code=None)])
            self.assertCountEqual(updates, expected)
            return result.structured_content

        async def scenario():
            async with Client(isolated_stdio(self.root), mode="legacy", logging_callback=logging,
                              message_handler=message) as client:
                manifest = json.loads((await client.read_resource("omp://server/manifest")).contents[0].text)
                self.assertEqual(manifest["tool_count"], 31)
                for flag in ("progress", "logging", "resource_notifications", "elicitation"):
                    self.assertIs(manifest["capabilities"][flag], True)
                await checked(client, "create_run", dict(run, decision="private text"), created)
                result = await checked(client, "validation_audit", dict(mode="physicality", fields={"k": [1]}), [])
                self.assertEqual(result["verdict"], "EVIDENCE-COMPLETE")
                await checked(client, "set_workflow_phase", dict(run, layer="deliver"), [summary])
                await checked(client, "create_run", dict(run_dir=str(self.root / "plain"), decision="private"), [])
                failed = await client.call_tool("set_workflow_phase", dict(run, layer="secret text"))
                self.assertTrue(failed.is_error)
                self.assertEqual(logs[-1], dict(event="tool_finish", tool="set_workflow_phase", status="error",
                                                error_code="invalid_arguments"))
                self.assertFalse(updates)

            async with Client(isolated_stdio(self.root), log_level="info", logging_callback=logging) as client:
                async with client.listen(resource_subscriptions=created) as stream:
                    await checked(client, "set_workflow_phase", dict(run, layer="post"), [])
                    with anyio.fail_after(5):
                        self.assertEqual(str((await anext(stream)).uri), summary)

        anyio.run(scenario)

    def test_cleanup_confirmation(self):
        store, (_, old, middle, newest) = segmented(self.root / "projects")
        folder = store.run_dir / "solve/checkpoints"
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        args = dict(run_dir=str(store.run_dir), dry_run=False, keep_latest_checkpoints=2)
        prompts = []
        replies = iter([ElicitResult(action="decline"), ElicitResult(action="cancel"),
                        ElicitResult(action="accept", content={"confirm": False}),
                        ElicitResult(action="accept", content={"confirm": True})])

        async def answer(context, params):
            prompts.append(params)
            return next(replies)

        async def phase(client):
            result = await client.call_tool("set_workflow_phase", dict(run_dir=args["run_dir"], layer="deliver"))
            self.assertFalse(result.is_error, result.content)

        async def scenario():
            for mode in ("legacy", "auto"):
                async with Client(isolated_stdio(self.root), mode=mode, elicitation_callback=answer) as client:
                    await phase(client)
                    count = len(prompts)
                    for change in (dict(dry_run=True), dict(keep_latest_checkpoints=-1)):
                        result = await client.call_tool("cleanup_run", dict(args, **change))
                        self.assertEqual(result.is_error, "dry_run" not in change)
                        self.assertEqual(len(prompts), count)
                    if mode == "legacy":
                        result = await client.call_tool("cleanup_run", args)
                        self.assertTrue(result.is_error)
                        self.assertEqual(result.structured_content["error_code"], "elicitation_declined")
                        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
                        continue
                    for _ in range(2):
                        result = await client.call_tool("cleanup_run", args)
                        self.assertTrue(result.is_error, result.content)
                        self.assertEqual(result.structured_content["error_code"], "elicitation_declined")
                        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
                    result = await client.call_tool("cleanup_run", args)
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(len(result.structured_content["deleted"]), 3)
                    self.assertFalse(list(folder.glob(old + ".*")))
                    self.assertEqual(len(list(folder.glob(middle + ".*"))), 3)
            self.assertEqual(len(prompts), 4)
            for prompt in prompts:
                self.assertNotIn(str(self.root), prompt.message)
                self.assertIn("run_id=trial", prompt.message)
                self.assertIn("keep_latest_checkpoints=2", prompt.message)
                self.assertEqual(prompt.requested_schema["properties"]["confirm"]["type"], "boolean")
            async with Client(isolated_stdio(self.root)) as client:
                await phase(client)
                result = await client.call_tool("cleanup_run", dict(args, keep_latest_checkpoints=1))
                self.assertFalse(result.is_error, result.content)
                self.assertFalse(list(folder.glob(middle + ".*")))
                self.assertEqual(len(list(folder.glob(newest + ".*"))), 3)

        anyio.run(scenario)
