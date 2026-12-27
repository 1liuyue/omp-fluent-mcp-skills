"""Offline transfer evidence, shared by the custodian, evaluator and scorer."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import PureWindowsPath

from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_json_field")
        obj[key] = value
    return obj


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite_json_number")
    return value


def parse(data):
    return json.loads(data, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)


def save_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)


def batch(manifest):
    data = manifest.read_bytes()
    items = parse(data)
    if (not isinstance(items, list) or not items
            or any(not isinstance(i, dict) or set(i) != {"id", "path", "kind", "group"}
                   or not all(isinstance(v, str) and v.strip() for v in i.values())
                   or i["kind"] not in ("spec", "pair") or PureWindowsPath(i["path"]).anchor
                   or ".." in PureWindowsPath(i["path"]).parts for i in items)
            or len({i["id"] for i in items}) != len(items)):
        raise ValueError("invalid_or_duplicate_inputs")
    return hashlib.sha256(data).hexdigest(), items


def paths(root, item):
    path = resolve_confined_path(root / item["path"], [root], must_exist=True)
    if item["kind"] == "spec":
        return [path]
    if not path.name.endswith(".dat.h5"):
        raise ValueError("invalid_data_filename")
    case = resolve_confined_path(path.with_name(path.name[:-7] + ".cas.h5"), [root], must_exist=False)
    return [case, path] if case.is_file() else [path]


def _inventory(root, items):
    values = {}
    identities = set()
    for item in items:
        files = paths(root, item)
        if item["kind"] == "spec":
            data = files[0].read_bytes()
            value = hashlib.sha256(data).hexdigest()
            try:
                identity = digest(parse(data))
            except ValueError:
                # Invalid JSON can itself be an explicit negative control.
                identity = value
        else:
            hashes = [sha256_file(f) for f in files]
            identity = value = digest(hashes) if len(hashes) > 1 else hashes[0]
        if identity in identities:
            raise ValueError("duplicate_or_unidentified_input")
        identities.add(identity)
        values[item["id"]] = value
    return values, digest(sorted(identities))


def fingerprints(root, items):
    return _inventory(root, items)[0]


def seal(manifest, answers, *, root=None):
    """Run separately by the input owner. Keep answers outside the evaluation directory."""
    checksum, items = batch(manifest)
    if not isinstance(answers, dict) or answers.keys() != {i['id'] for i in items}:
        raise ValueError("answer_coverage_mismatch")
    for item in items:
        validate_answer(item["kind"], answers[item["id"]])
    inputs = fingerprints((root or manifest.parent).resolve(), items)
    return dict(manifest_sha256=checksum, inputs=inputs, answer_sha256=digest(answers))


def _layout(items):
    return digest([[i["id"], i["kind"], i["group"]] for i in items])


def _is_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def receipts(folder):
    start = parse((folder / "started.json").read_bytes())
    frozen = parse((folder / "freeze.json").read_bytes())
    complete = parse((folder / "completed.json").read_bytes())
    rows = [parse(line) for line in (folder / "attempts.jsonl").read_bytes().splitlines()]
    if not all(isinstance(v, dict) for v in (start, frozen, complete)):
        raise ValueError("incomplete_or_changed_attempts")
    # The first unsealed format recorded input hashes on the rows only.
    legacy = not {"inputs", "seal_sha256", "answer_sha256", "layout_sha256"}.intersection(start)
    if (set(frozen) != {"code_sha256", "scope", "live_solve"}
            or not _is_digest(frozen["code_sha256"]) or frozen["scope"] != "offline" or frozen["live_solve"] is not False
            or not _is_digest(start.get("manifest_sha256")) or not rows
            or not all(isinstance(r, dict) and ("kind" not in r if legacy else r.get("kind") in ("spec", "pair"))
                       and all(isinstance(r.get(k), str) and r[k].strip() for k in ("id", "group", "outcome"))
                       and _is_digest(r.get("input_sha256")) for r in rows)
            or len({r["id"] for r in rows}) != len(rows)
            or start.get("live_solve") is not False or not all(start.get(k) == v for k, v in frozen.items())
            or digest(complete) != digest(dict(start, results_sha256=digest(rows)))
            or start.get("first_attempt") is not ("retest_of" not in start)
            or ("retest_of" in start and not _is_digest(start["retest_of"]))
            or ("layout_sha256" in start and start["layout_sha256"] != _layout(rows))
            or (not legacy and start.get("inputs") != {r["id"]: r["input_sha256"] for r in rows})):
        raise ValueError("incomplete_or_changed_attempts")
    if "seal_sha256" in start or "answer_sha256" in start:
        locked = dict(manifest_sha256=start["manifest_sha256"], inputs=start["inputs"],
                      answer_sha256=start.get("answer_sha256"))
        if not _is_digest(locked["answer_sha256"]) or start.get("seal_sha256") != digest(locked):
            raise ValueError("commitment_mismatch")
    return complete, rows


def prepare_attempt(folder, frozen, manifest, root, retest_of, commitment):
    checksum, items = batch(manifest)
    if any((folder / name).exists() for name in ("started.json", "attempts.jsonl", "completed.json", "score.json")):
        raise FileExistsError("attempt_already_started")
    inputs, cohort = _inventory(root, items)
    attempt = dict(frozen, manifest_sha256=checksum, first_attempt=retest_of is None, inputs=inputs,
                   layout_sha256=_layout(items))
    if commitment is not None:
        if not isinstance(commitment, dict) or set(commitment) != {"inputs", "manifest_sha256", "answer_sha256"}:
            raise ValueError("invalid_commitment")
        if not _is_digest(commitment["answer_sha256"]):
            raise ValueError("invalid_commitment")
        if commitment["manifest_sha256"] != checksum or commitment["inputs"] != inputs:
            raise ValueError("changed_sealed_inputs")
        attempt.update(seal_sha256=digest(commitment), answer_sha256=commitment["answer_sha256"])
    if retest_of is not None:
        previous, rows = receipts(retest_of)
        if previous["manifest_sha256"] != checksum:
            raise ValueError("retest_manifest_changed")
        if ([(i["id"], i["group"]) for i in items] != [(r["id"], r["group"]) for r in rows]
                or ("kind" in rows[0] and _layout(rows) != _layout(items))):
            raise ValueError("retest_manifest_changed")
        if inputs != {r["id"]: r.get("input_sha256") for r in rows}:
            raise ValueError("retest_inputs_changed")
        if previous.get("seal_sha256") != attempt.get("seal_sha256"):
            raise ValueError("retest_commitment_changed")
        attempt.update(retest_of=digest(previous))
    elif commitment is not None:
        # A shared evaluation directory records the first attempt even after interruption.
        save_new(folder.parent / ("first-" + cohort + ".json"), attempt)
    save_new(folder / "started.json", attempt)
    return attempt, items


def validate_answer(kind, expected):
    if isinstance(expected, dict) and set(expected) == {"reject"} and isinstance(expected["reject"], str) and expected["reject"].strip():
        return
    if kind == "spec" and expected in ("compiled", "mesh_required"):
        return
    if (kind == "pair" and isinstance(expected, dict)
            and set(expected) in ({"dimension", "phase_count"}, {"dimension", "phase_count", "unverified_fields"})
            and type(expected["dimension"]) is int and expected["dimension"] in (2, 3)
            and type(expected["phase_count"]) is int and expected["phase_count"] > 0
            and isinstance(expected.get("unverified_fields", []), list)
            and all(isinstance(v, str) and v.strip() for v in expected.get("unverified_fields", []))
            and len(set(expected.get("unverified_fields", []))) == len(expected.get("unverified_fields", []))):
        return
    raise ValueError("invalid_expected_outcome")


def score(folder, answers, *, seal_sha256=None):
    complete, rows = receipts(folder)
    if not isinstance(answers, dict) or answers.keys() != {r["id"] for r in rows}:
        raise ValueError("incomplete_or_changed_attempts")
    sealed = "seal_sha256" in complete
    if sealed or seal_sha256 is not None:
        actual = digest(dict(manifest_sha256=complete["manifest_sha256"], inputs=complete.get("inputs"),
                             answer_sha256=digest(answers)))
        if actual != complete.get("seal_sha256") or actual != seal_sha256 or digest(answers) != complete["answer_sha256"]:
            raise ValueError("commitment_mismatch")
    groups, seen = {}, set()
    for row in rows:
        if not row.get("input_sha256") or row["input_sha256"] in seen:
            raise ValueError("duplicate_or_unidentified_input")
        seen.add(row["input_sha256"])
        expected = answers[row["id"]]
        validate_answer(row.get("kind", "spec"), expected)
        counts = groups.setdefault(row["group"], dict(accepted=0, partial=0, correct_rejections=0,
                                                       false_accepts=0, errors=0))
        outcome = row["outcome"]
        key = "errors"
        if expected == "compiled":
            if outcome == expected:
                key = "accepted"
        elif expected == "mesh_required":
            if outcome == expected:
                key = "partial"
            elif outcome == "compiled":
                key = "false_accepts"
        elif "reject" in expected:
            if outcome in ("compiled", "fields_valid"):
                key = "false_accepts"
            elif outcome == "rejected" and row.get("reason") == expected["reject"]:
                key = "correct_rejections"
        else:
            missing = sorted(expected.get("unverified_fields", []))
            matches = all(type(row.get(k)) is int and row[k] == expected[k] for k in ("dimension", "phase_count"))
            if outcome == "fields_valid" and (missing or not matches):
                key = "false_accepts"
            elif matches and sorted(row.get("unverified_fields", [])) == missing:
                if outcome == "partial" and missing:
                    key = "partial"
                elif outcome == "fields_valid" and not missing:
                    key = "accepted"
        counts[key] += 1
    return dict(scope="offline_transfer" if any(r.get("kind") == "pair" for r in rows) else "offline_spec",
                live_solve=False, first_attempt=complete["first_attempt"], sealed=sealed,
                groups=groups, answer_sha256=digest(answers), results_sha256=complete["results_sha256"],
                passed=all(not (g["errors"] or g["false_accepts"]) for g in groups.values()))
