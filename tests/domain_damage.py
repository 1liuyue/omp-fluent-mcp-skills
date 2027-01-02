"""Destructive perturbations of disposable synthetic copies only. Run from domain_matrix."""
from collections import defaultdict
from hashlib import sha256
import json
import shutil
import threading
import time
import uuid
from unittest.mock import patch

import numpy as np


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2))


class Mesh:
    """Fixture editor for real files, independent of production parsing."""
    def __init__(self, path):
        lines = path.read_text().splitlines()
        n = int(lines[1].split()[3], 16)
        self.count = int(lines[2].split()[3], 16)
        self.xyz = np.array([list(map(float, s.split())) for s in lines[5:5+n]])
        self.zones = []
        self.faces = {}
        labels = [s.split()[3].split(")")[0] for s in lines if s.startswith("(45")]
        i = n+9
        while lines[i].startswith("(13"):
            _, tag, start, last, kind, *_ = lines[i].split()
            name = labels[len(self.zones)+1]
            self.zones.append((name, tag[1:], kind))
            length = int(last, 16)-int(start, 16)+1
            self.faces[name] = [[int(v, 16) for v in s.split()[1:]] for s in lines[i+1:i+length+1]]
            i += length+2
        self.labels = lines[i:]

    def output(self):
        n, c, f = len(self.xyz), self.count, sum(map(len, self.faces.values()))
        lines = ["(2 3)", f"(10 (0 1 {n:x} 0 3))", f"(12 (0 1 {c:x} 0 0))", f"(13 (0 1 {f:x} 0 0))",
                 f"(10 (1 1 {n:x} 1 3) ("]
        lines.extend(" ".join(map(str, p)) for p in self.xyz)
        lines.extend(["))", f"(12 (10 1 {c:x} 1 0) (", " ".join(["2"]*c), "))"])
        start = 1
        for name, tag, kind in self.zones:
            rows = self.faces[name]
            lines.append(f"(13 ({tag} {start:x} {start+len(rows)-1:x} {kind} 0) (")
            lines.extend("3 "+" ".join(f"{x:x}" for x in row) for row in rows)
            lines.append("))")
            start += len(rows)
        return "\n".join(lines+self.labels)+"\n"

    def distort(self, flip):
        boundary = {i for k, rows in self.faces.items() if k != "interior" for row in rows for i in row[:3]}
        cells = defaultdict(set)
        for a, b, c, left, right in self.faces["interior"]:
            for owner in (left, right):
                cells[owner].update((a, b, c))
        node = next(i for i in range(1, len(self.xyz)+1) if i not in boundary)
        patch = np.array([[node, *sorted(s-{node})] for s in cells.values() if node in s])-1
        points = self.xyz[patch]
        direction = points[0, 1:].mean(axis=0)-points[0, 0]
        initial = np.linalg.det(points[:, 1:]-points[:, :1])
        final = np.linalg.det(points[:, 1:]-points[:, :1]-direction)
        rate = 1-final/initial
        self.xyz[node-1] += direction/rate.max()*(1.01 if flip else .9999)
        edited = self.xyz[patch]
        positive = np.linalg.det(edited[:, 1:]-edited[:, :1])/initial > 0
        assert bool(positive.all()) != flip

    def duplicate_component(self):
        n, c = len(self.xyz), self.count
        for rows in self.faces.values():
            rows.extend([[a+n, b+n, d+n, l+c, r+c if r else 0] for a, b, d, l, r in rows])
        self.xyz = np.vstack([self.xyz, self.xyz+1])
        self.count *= 2


def bad_meshes(path, double):
    base = Mesh(path)
    yield "truncated", base.output()[:-40], "unexpected_ascii"
    yield "rename", base.output().replace("skin", "shell"), "unexpected_ascii"
    yield "type", base.output().replace("velocity-inlet", "pressure-inlet"), "unexpected_ascii"
    # The rectangular fixture has nodes on x=0. Keep the numerical values
    # unchanged while corrupting the ASCII spelling or the field separator.
    text = base.output()
    assert "\n0.0 " in text
    for name, field in (("integer_separator", "0_0.0 "), ("fraction_separator", "0.0_0 "),
                        ("exponent_separator", "0.0e0_0 "), ("unit_separator", "0.0\x1f")):
        yield name, text.replace("\n0.0 ", "\n"+field, 1), "invalid_nodes"
    for name, reason in (("missing", "cell_face_count"), ("duplicate", "repeated_face"),
                         ("reverse", "reversed_cell"), ("adjacency", "invalid_mesh_reference"),
                         ("ports", "missing_cad_surface"), ("disconnected", "disconnected_cells"),
                         ("scale", "wrong_fluid_space"), ("negative", "nonpositive"),
                         ("sliver", "mesh_quality_failed"), ("nan", "invalid_nodes")):
        mesh = Mesh(path)
        faces = mesh.faces
        row = faces["port0"][0]
        if name == "missing":
            faces["port0"].pop()
        elif name == "duplicate":
            faces["port0"].append(row)
        elif name == "reverse":
            row[0], row[1] = row[1], row[0]
        elif name == "adjacency":
            row[4] = row[3]
        elif name == "ports":
            faces["port0"], faces["port1"] = faces["port1"], faces["port0"]
        elif name == "disconnected":
            mesh.duplicate_component()
        elif name == "scale":
            mesh.xyz *= 1000
        elif name == "nan":
            mesh.xyz[0, 0] = np.nan
        else:
            mesh.distort(name == "negative")
        yield name, mesh.output(), reason
    obstacles = Mesh(double)
    faces = obstacles.faces
    faces["insert0"], faces["insert1"] = faces["insert1"], faces["insert0"]
    yield "obstacle_exchange", obstacles.output(), "missing_cad_surface"
    obstacles.count, obstacles.xyz = base.count, base.xyz
    obstacles.faces = base.faces
    for key in ("insert0", "insert1"):
        obstacles.faces[key] = [base.faces["skin"].pop()]
    yield "filled", obstacles.output(), "wrong_fluid_space"


def mesh_cases(root, invoke):
    def volume(case):
        project = root/case
        return project/read(project/"result.json")["directory"]/"volume.msh"

    for name, text, reason in bad_meshes(volume("rect0"), volume("double0")):
        project = root/("double0" if name in ("filled", "obstacle_exchange") else "rect0")
        folder = project/"work/mesh-precheck"/name
        shutil.copytree(volume(project.name).parent, folder)
        mesh = folder/"volume.msh"
        mesh.write_text(text)
        route = read(folder/"route.json")
        route["attempts"][-1]["sha256"] = sha(mesh)
        save(folder/"route.json", route)
        manifest = read(folder/"manifest.json")
        manifest["directory"] = folder.relative_to(project).as_posix()
        manifest["sha256"].update({"volume.msh": sha(mesh), "route.json": sha(folder/"route.json")})
        save(folder/"manifest.json", manifest)
        result = invoke("domain-mesh-precheck", project, "--verify", manifest["directory"], expected=(2,))
        assert reason in result["reason"], (name, result)


def chain_cases(root, invoke):
    original = root/"rect0"
    cmd = "domain-mesh-precheck"
    options = ("--geometry", "inputs/geometry/domain.step", "--recipe", "recipe.json")
    # Each corrupt case is a separate disposable copy. Canonical fixtures stay intact.
    for key in ("unsigned", "single", "blank", "wrong_object", "cross", "source", "draft", "promoted",
                "selection", "role", "units", "evidence", "manifest", "signoff", "material", "concurrent"):
        project = root/"negative"/key/"rect0"
        for name in ("inputs", "work/geometry"):
            shutil.copytree(original/name, project/name)
        for name in ("project.json", "choice.json", "recipe.json"):
            shutil.copyfile(original/name, project/name)
        manifest = project/"inputs/input_manifest.json"
        data = read(manifest)
        src, entry = data["entries"]
        check = project/entry["dimension_check_rel_path"]
        evidence = check.parent/"domain-evidence.json"
        signed = read(check)
        ev = read(evidence)
        if key != "cross":
            ev["project"] = str(project)
            save(evidence, ev)
            signed["evidence_sha256"] = sha(evidence)
        if key == "unsigned":
            signed["human_signoff"] = dict(approved=False)
        elif key == "single":
            signed["ai_check"] = {}
        elif key == "blank":
            signed["human_signoff"]["reviewer"] = "  "
        elif key == "wrong_object":
            signed["draft_sha256"] = src["sha256"]
        elif key == "role":
            signed["selection"]["ports"]["port0"]["type"] = "wall"
        elif key == "units":
            signed["units"]["model_unit"] = "m"
        save(check, signed)
        entry["dimension_check_sha256"] = sha(check)
        if key == "manifest":
            entry["dimension_check_sha256"] = "0"*64
        save(manifest, data)
        changed = dict(source=src["rel_path"], draft=entry["draft_rel_path"], promoted=entry["rel_path"],
                       selection="choice.json", signoff=check, evidence=evidence)
        if key in changed:
            with (project/changed[key]).open("ab") as stream:
                stream.write(b" ")
        if key == "material":
            shutil.copyfile(project/src["rel_path"], project/entry["rel_path"])
        if key == "concurrent":
            def change():
                for _ in range(300):
                    if list((project/"work/mesh-precheck").glob(".pending-*")):
                        with (project/src["rel_path"]).open("ab") as stream:
                            stream.write(b" ")
                        return
                    time.sleep(.02)
            thread = threading.Thread(target=change)
            thread.start()
        response = invoke(cmd, project, *options, expected=(2,))
        if key == "concurrent":
            thread.join()
            assert response["reason"] == "concurrent_input_change", response
        assert not list((project/"work/mesh-precheck").glob("*/volume.msh"))

    source = original/"inputs/geometry/rect.step"
    for name in ("candidate", "point", "face_id", "normal", "collision", "nonfinite", "duplicate"):
        choice = read(original/"choice.json")
        if name == "candidate":
            choice["candidate_id"] = "f"*64
        elif name == "point":
            choice["candidate_point_m"] = [1, 2, 3]
        elif name == "face_id":
            choice["ports"]["port0"]["selector"] = {"id": "1:2"}
        elif name == "normal":
            choice["ports"]["port0"]["selector"]["normal"] = [1, 0, 0]
        elif name == "collision":
            choice["wall"] = "WATER"
        elif name == "nonfinite":
            choice["candidate_point_m"][0] = float("inf")
        path = original/(name+".json")
        save(path, choice)
        if name == "duplicate":
            path.write_text('{"fluid":"shadow",'+path.read_text()[1:])
        invoke("domain-draft", source, "--project", original, "--selection", path, expected=(2,))

    old = set((original/"work/mesh-precheck").iterdir())
    for key, recipe in (("budget", dict(max_cells=5)), ("timeout", dict(timeout_s=.05)),
                        ("size", dict(max_size_m=1e-8)), ("over", dict(max_total_cells=350001))):
        save(original/(key+".json"), dict(mode="auto", **recipe))
        data = invoke(cmd, original, *options[:-1], key+".json", expected=(2,))
        if key == "timeout":
            assert data["reason"] == "offline_process_timeout"
    cfg = original/"missing.toml"
    cfg.write_text("gmsh_python = 'missing-virtual-python'")
    invoke(cmd, original, *options, "--config-path", cfg, expected=(2,))
    assert old == set((original/"work/mesh-precheck").iterdir())
    conflict = uuid.uuid4()
    existing = original/"work/mesh-precheck"/conflict.hex
    existing.mkdir()
    (existing/"sentinel").write_text("owned")
    with patch.object(uuid, "uuid4", return_value=conflict):
        result = invoke(cmd, original, *options, expected=(2,))
        assert len(result["attempts"]) == 1 and result["attempts"][0]["generated"] > 0
    assert (existing/"sentinel").read_text() == "owned"
    assert not list(existing.glob("*.msh"))
    assert not list(existing.parent.glob(".pending-*"))
    invoke(cmd, original, "--verify", read(original/"result.json")["directory"])
