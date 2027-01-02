"""Local evidence snapshots and supervised offline CAD/mesh processes."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

from ..jobs.supervision import check_budget, resource_limits, slot_requirements, workstation_slot
from ..security import build_minimal_env, resolve_confined_path
from ..security.paths import file_stamp
from ..store import sha256_file
from .features import _domain_fields


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def encode(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, indent=2).encode()


def digest(data):
    return sha256(encode(data)).hexdigest()


def decode(raw):
    data = json.loads(raw, object_pairs_hook=_domain_fields)
    encode(data)
    require(isinstance(data, dict), "expected_json_object")
    return data


def write(path, data):
    with path.open("xb") as stream:
        stream.write(encode(data))


class Project:
    def __init__(self, root):
        absolute = Path(root).absolute()
        self.root = resolve_confined_path(absolute, [absolute.parent], must_exist=True)
        self.observed = {}
        spec = self.read("project.json")
        self.manifest = self.read("inputs/input_manifest.json")
        require(spec["project_slug"] == self.manifest["project_slug"] == self.root.name
                and self.manifest["schema_version"] == 1, "project_mismatch")
        self.limits = dict(resource_limits(spec))
        for k in ("max_cores", "max_ram_gb", "max_wall_seconds", "max_cells", "max_total_cells", "min_free_disk_gb"):
            if k in self.limits:
                types = (int, float) if k in ("max_ram_gb", "min_free_disk_gb", "max_wall_seconds") else (int,)
                require(type(self.limits[k]) in types and self.limits[k] > 0, "invalid_project_budget")
        self.start = time.monotonic()

    def path(self, name):
        path = Path(name)
        require(".." not in path.parts, "invalid_relative_path")
        return resolve_confined_path(self.root / path, [self.root])

    def relative(self, path):
        return path.relative_to(self.root).as_posix()

    def observe(self, name):
        path = self.path(name)
        stamp = file_stamp(path, exclusive=True)
        current = stamp, sha256_file(path)
        require(self.observed.setdefault(path, current) == current, "concurrent_input_change")
        return current[1]

    def read(self, name):
        expected = self.observe(name)
        raw = self.path(name).read_bytes()
        require(sha256(raw).hexdigest() == expected, "concurrent_input_change")
        return decode(raw)

    def registered(self, name, origin):
        path = self.path(name)
        require(path.is_relative_to(self.root / "inputs/geometry")
                and path.suffix.lower() in (".step", ".stp"), "expected_registered_step")
        entries = [e for e in self.manifest["entries"] if e["rel_path"] == self.relative(path)]
        require(len(entries) == 1, "unregistered_or_duplicate_input")
        entry = entries[0]
        require(entry["category"] == "geometry" and entry["source_type"] == origin
                and self.observe(path) == entry["sha256"] and path.stat().st_size == entry["size_bytes"],
                "changed_geometry_input")
        return entry

    def unchanged(self):
        for path in tuple(self.observed):
            self.observe(path)

    def guard(self, admission=False):
        elapsed = time.monotonic() - self.start
        require(elapsed < 600, "precheck_timeout")
        check_budget(self.root, self.limits, elapsed, admission=admission)

    def slot(self):
        self.guard(True)
        return workstation_slot(**slot_requirements(dict(resource_limits=self.limits), cores=1))

    def run(self, argv, env, timeout):
        self.unchanged()
        self.guard()
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="omp-offline-") as home:
            settings = dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "FREECAD_USER_HOME",
                                      "TEMP", "TMP"), home)
            settings.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", **env)
            with subprocess.Popen(argv, cwd=home, env=build_minimal_env(extra=settings),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                try:
                    while True:
                        try:
                            remaining = timeout - (time.monotonic() - started)
                            out, err = proc.communicate(timeout=max(.001, min(.2, remaining)))
                            break
                        except subprocess.TimeoutExpired:
                            self.guard()
                            require(time.monotonic() - started < timeout, "offline_process_timeout")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
        self.guard()
        self.unchanged()
        require(time.monotonic() - started < timeout, "offline_process_timeout")
        require(not proc.returncode, f"offline_worker_exit:{proc.returncode}")
        return out, err

    @contextmanager
    def stage(self, area):
        parent = self.path("work/" + area)
        parent.mkdir(exist_ok=True)
        target = self.path(parent / uuid.uuid4().hex)
        stage = Path(tempfile.mkdtemp(dir=parent, prefix=".pending-"))
        try:
            yield stage, target
            files = {p.name: self.observe(p) for p in stage.iterdir()}
            if area == "mesh-precheck":
                require(self.read(stage/"manifest.json")["sha256"] ==
                        {k: v for k, v in files.items() if k != "manifest.json"}, "changed_staged_files")
            else:
                check = self.read(stage/"dimension-check.json")
                require(check["draft_sha256"] == files["domain.step"]
                        and check["evidence_sha256"] == files["domain-evidence.json"], "changed_staged_draft")
            self.guard()
            self.unchanged()
            self.path(target).mkdir()
            created = []
            try:
                # Only the last file signals completion. Never replace an existing target.
                for name in sorted(files, key=lambda n: n in ("manifest.json", "dimension-check.json")):
                    if name == "manifest.json":
                        self.unchanged()
                    with self.path(target / name).open("xb") as stream:
                        created.append(name)
                        stream.write((stage / name).read_bytes())
                    require(self.observe(target / name) == files[name], "publication_mismatch")
                self.unchanged()
            except BaseException:
                for name in reversed(created):
                    self.path(target / name).unlink(missing_ok=True)
                if not any(target.iterdir()):
                    target.rmdir()
                raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
