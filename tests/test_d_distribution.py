"""Exercise declared wheel data and contaminated skill roots through MCP SDK v2."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from mcp.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError

from pyfluent_mcp_compat.server import build_mcp_app
from pyfluent_mcp_compat.skills_ext import resolve_default_skills_root

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = {"fluent-sim-flow", "fluent-data-offline", "journal-figure", "ansys-license-recovery"}
BUNDLE = Path("omp_fluent_mcp/_bundled_skills")


class TestSkillDistribution(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with (ROOT / "pyproject.toml").open("rb") as stream:
            self.wheel = tomllib.load(stream)["tool"]["hatch"]["build"]["targets"]["wheel"]

    def test_wheel_inputs_separate_public_memory_from_quarantine_and_maintenance(self) -> None:
        inputs = (*self.wheel["packages"], *self.wheel["force-include"])
        for private in (ROOT / "memory/candidates", ROOT / ".omp/skills"):
            for source in inputs:
                path = (ROOT / source).resolve()
                self.assertFalse(path.is_relative_to(private) or private.is_relative_to(path), source)
        self.assertEqual(self.wheel["force-include"]["memory/pitfalls"], "omp_fluent_mcp/_bundled_memory/pitfalls")

    def test_packaged_public_cards_win_over_unrelated_installation_sibling(self) -> None:
        from omp_platform.memory import MemoryStore

        # Stage just the installed reader and published data, not a second editable checkout.
        site = self.work / "lib/site-packages"
        cli = site / "omp_fluent_mcp"
        cli.mkdir(parents=True)
        shutil.copyfile(ROOT / "src/omp_fluent_mcp/__init__.py", cli / "__init__.py")
        reader = site / "omp_platform/memory/store.py"
        reader.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "src/omp_platform/memory/store.py", reader)
        for src, dst in self.wheel["force-include"].items():
            if src.startswith("memory/"):
                if (ROOT / src).is_dir():
                    shutil.copytree(ROOT / src, site / dst)
                else:
                    (site / dst).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / src, site / dst)
        decoy = site.parent / "memory"
        decoy.mkdir()
        (decoy / "local.md").write_text("not a published card", encoding="utf-8")
        script = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("omp_platform.memory.wheel_reader", "omp_platform/memory/store.py")
reader = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = reader
spec.loader.exec_module(reader)
cards = reader.MemoryStore(reader.resolve_default_memory_root())
print(json.dumps({r["id"]: cards.read_l2(r["id"])["revision"] for r in cards.build_l0_index()}))
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], cwd=site, timeout=20, capture_output=True, encoding="utf-8",
            env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        public = MemoryStore(ROOT / "memory")
        self.assertEqual(json.loads(result.stdout),
                         {r["id"]: public.read_l2(r["id"])["revision"] for r in public.build_l0_index()})

    def test_missing_installed_bundle_cannot_publish_adjacent_skills_as_product(self) -> None:
        site = self.work / "lib/site-packages"
        module = site / "pyfluent_mcp_compat/skills_ext.py"
        module.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "src/pyfluent_mcp_compat/skills_ext.py", module)
        decoy = site.parent / "skills/fluent-data-offline/SKILL.md"
        decoy.parent.mkdir(parents=True)
        decoy.write_bytes(b"private instructions")
        import importlib.util

        spec = importlib.util.spec_from_file_location("isolated_skills", module)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        root = reader.resolve_default_skills_root(bundled_root=site / BUNDLE)
        self.assertIsNone(root)

    def test_release_rejects_hidden_files_inside_a_mapped_memory_directory(self) -> None:
        src = self.work / "memory"
        check = self.work / "scripts/check_memory.py"
        check.parent.mkdir()
        shutil.copyfile(ROOT / "scripts/check_memory.py", check)
        for name in ("README.md", "schema/card-frontmatter.schema.json",
                     "concepts/continuity-residual-scaling.md"):
            (src / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "memory" / name, src / name)
        (self.work / "pyproject.toml").write_text(
            "[tool.hatch.build.targets.wheel.force-include]\n" +
            "".join(f'"memory/{name}" = "omp_fluent_mcp/_bundled_memory/{name}"\n'
                    for name in ("README.md", "schema", "concepts")), encoding="utf-8")

        def verify():
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(check)], cwd=self.work, timeout=20,
                                    env=dict(os.environ, PYTHONPATH=str(ROOT / "src")), capture_output=True)
            return result.returncode, json.loads(result.stdout)

        rc, clean = verify()
        self.assertEqual(rc, 0, clean)
        self.assertEqual(clean["canonical_cards"], 1)
        for extra in ("candidates/draft.md", "private.md.bak"):
            leaked = src / "concepts" / extra
            leaked.parent.mkdir(exist_ok=True)
            leaked.write_bytes(b"not reviewed")
            with self.subTest(extra=extra):
                rc, report = verify()
                self.assertNotEqual(rc, 0, report)
                self.assertIn(leaked.relative_to(self.work).as_posix(), {v["file"] for v in report["violations"]})
                self.assertNotIn("not reviewed", str(report))
            leaked.unlink()

    def _stage_skills(self, project: Path = ROOT) -> Path:
        # Stage the declared resource mappings, not an installed (possibly stale) editable wheel.
        for source, destination in self.wheel["force-include"].items():
            if not Path(destination).is_relative_to(BUNDLE):
                continue
            src = (project / source).resolve()
            dest = (self.work / destination).resolve()
            self.assertTrue(src.is_relative_to(project / "skills"), source)
            self.assertTrue(dest.is_relative_to(self.work / BUNDLE), destination)
            if src.is_dir():
                shutil.copytree(src, dest, symlinks=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
        return self.work / BUNDLE

    def test_wheel_mapping_excludes_extras_before_mcp_starts(self) -> None:
        project = self.work / "source"
        skills = shutil.copytree(ROOT / "skills", project / "skills", symlinks=True)
        extras = [
            "fluent-sim-flow/dev/verify-recovery-safety/SKILL.md",
            "fluent-sim-flow/candidates/private.md",
            "journal-figure/references/notes.md",
            "journal-figure/references/data.md.bak",
        ]
        for extra in extras:
            (skills / extra).parent.mkdir(parents=True, exist_ok=True)
            (skills / extra).write_bytes(b"not for publication")
        bundle = self._stage_skills(project)
        self.assertTrue((bundle / "journal-figure/references/data.md").is_file())
        self.assertEqual([path for path in extras if (bundle / path).exists()], [])

    async def test_manifest_and_staged_resources_deliver_every_linked_reference(self) -> None:
        entries = json.loads((ROOT / ".agents/skills.json").read_text(encoding="utf-8"))["skills"]
        self.assertCountEqual(
            [(e["name"], e["audience"], e["path"]) for e in entries],
            [(name, "user", f"skills/{name}/SKILL.md") for name in PUBLIC],
        )
        bundle = self._stage_skills()
        root = resolve_default_skills_root(bundled_root=bundle, repo_root=self.work / "missing")
        self.assertEqual(root, bundle)
        app = build_mcp_app(skills_root=root, allowed_roots=[self.work])
        async with Client(app, extensions=[SkillsClientExtension()]) as client:
            skills = client.extension(SkillsClientExtension)
            listing = await skills.list_skills()
            self.assertCountEqual([item.name for item in listing.skills], PUBLIC)
            expected = set()
            for entry in entries:
                source = ROOT / entry["path"]
                uri = f"skill://{entry['name']}/SKILL.md"
                skill = (await skills.get_skill(uri)).skill
                document = await skills.read_file(skill)
                self.assertEqual(document.content, source.read_bytes())
                expected.add(uri)
                links = set(re.findall(r"\]\((references/[^)]+)\)", document.text))
                files = {p.relative_to(source.parent).as_posix() for p in (source.parent / "references").glob("*.md")}
                self.assertEqual({link.partition("#")[0] for link in links}, files, uri)
                for link in sorted(links):
                    reference = await skills.read_file(skill, link)
                    self.assertEqual(reference.content, (source.parent / link.partition("#")[0]).read_bytes(), link)
                    expected.add(reference.uri)
            resources = await client.list_resources()
            self.assertIsNone(resources.next_cursor)
            self.assertCountEqual([r.uri for r in resources.resources if r.uri.startswith("skill://")], expected)

    async def test_repo_fallback_does_not_publish_an_extra_developer_skill(self) -> None:
        repo = shutil.copytree(ROOT / "skills", self.work / "skills", symlinks=True)
        internal = "verify-pyfluent-compat"
        shutil.copytree(ROOT / ".omp/skills" / internal, repo / internal)
        root = resolve_default_skills_root(bundled_root=self.work / BUNDLE, repo_root=repo)
        self.assertEqual(root, repo)
        await self._check_isolation(repo, [f"{internal}/SKILL.md"])

    async def test_bundled_skill_does_not_publish_nested_maintenance_or_private_sidecars(self) -> None:
        bundle = self._stage_skills()
        nested = "fluent-sim-flow/dev/verify-recovery-safety/SKILL.md"
        private = "fluent-sim-flow/candidates/private.md"
        backup = "journal-figure/references/data.md.bak"
        (bundle / nested).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / ".omp/skills/verify-recovery-safety/SKILL.md", bundle / nested)
        (bundle / private).parent.mkdir()
        (bundle / private).write_bytes(b"---\nstatus: candidate\n---\nprivate review note")
        (bundle / backup).write_bytes(b"unpublished editor backup")
        unlinked = "journal-figure/references/notes.md"
        (bundle / unlinked).write_bytes(b"unlinked private notes")
        await self._check_isolation(bundle, [nested, private, backup, unlinked])

    async def test_reference_directory_cannot_redirect_readers_outside_the_skill(self) -> None:
        bundle = self._stage_skills()
        folder = bundle / "journal-figure/references"
        outside = folder.rename(self.work / "private")
        (outside / "data.md").write_bytes(b"private data outside the bundle")
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(folder))
        else:
            folder.symlink_to(outside, target_is_directory=True)
        await self._check_isolation(bundle, ["journal-figure/references/data.md"])

    async def test_reference_filename_cannot_alias_a_private_file(self) -> None:
        bundle = self._stage_skills()
        private = self.work / "candidate.md"
        private.write_bytes(b"unpublished candidate")
        reference = bundle / "journal-figure/references/data.md"
        reference.unlink()
        reference.hardlink_to(private)
        await self._check_isolation(bundle, ["journal-figure/references/data.md"])

    async def test_direct_links_cannot_publish_candidates_backups_or_parent_files(self) -> None:
        bundle = self._stage_skills()
        folder = bundle / "journal-figure"
        (folder / "candidates").mkdir()
        (folder / "candidates/draft.md").write_bytes(b"candidate")
        (folder / "references/data.md.bak").write_bytes(b"backup")
        (folder / "private.md").write_bytes(b"not in references")
        with (folder / "SKILL.md").open("a", encoding="utf-8") as stream:
            stream.write("\n[draft](candidates/draft.md) [backup](references/data.md.bak) "
                         "[outside](references/../private.md)\n")
        await self._check_isolation(bundle, [
            "journal-figure/candidates/draft.md",
            "journal-figure/references/data.md.bak",
            "journal-figure/private.md",
        ])

    async def _check_isolation(self, root: Path, unexpected: list[str]) -> None:
        for enabled in (False, True):
            app = build_mcp_app(skills_root=root, allowed_roots=[self.work])
            async with Client(
                app, mode="auto" if enabled else "legacy", extensions=[SkillsClientExtension()] if enabled else []
            ) as client:
                resources = await client.list_resources()
                listed = {r.uri for r in resources.resources}
                self.assertTrue({f"skill://{name}/SKILL.md" for name in PUBLIC} <= listed)
                leaks = {}
                for path in unexpected:
                    uri = f"skill://{path}"
                    channels = ["resources/list"] if uri in listed else []
                    try:
                        result = await client.read_resource(uri)
                    except MCPError as exc:
                        self.assertEqual(exc.code, -32602)
                    else:
                        self.assertEqual(result.contents[0].text.encode(), (root / path).read_bytes())
                        channels.append("resources/read: exact bytes")
                    if channels:
                        leaks[uri] = channels
                if enabled:
                    catalog = await client.extension(SkillsClientExtension).list_skills()
                    for skill in catalog.skills:
                        if skill.name not in PUBLIC:
                            leaks.setdefault(skill.uri, []).append("skills/list")
                        for file in skill.resources:
                            if file.uri.removeprefix("skill://") in unexpected:
                                leaks.setdefault(file.uri, []).append(f"{skill.name} manifest")
                with self.subTest(skills_extension=enabled):
                    self.assertFalse(leaks)
