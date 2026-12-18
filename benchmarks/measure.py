"""Local comparisons. All workloads use synthetic data unless --case is supplied."""
import argparse
import asyncio
import hashlib
import importlib.metadata as metadata
import json
import platform
from pathlib import Path
from statistics import median
import tempfile
import time
import tracemalloc

import numpy as np

from pyfluent_mcp_compat.serialization import finite_stats, sample_rows
from omp_platform.convergence_verdict import _read_transcript


def measure(fn, repeats):
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        times.append(1000*(time.perf_counter()-start))
    tracemalloc.start()
    try:
        fn()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return dict(first_ms=times[0], median_ms=median(times), python_peak_bytes=peak)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=200000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--case", type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--handshake", action="store_true")
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--max-slowdown", type=float, default=2.0)
    args = parser.parse_args()
    if not 8 <= args.rows <= 1000000 or not 1 <= args.repeat <= 100:
        parser.error("use 8..1000000 rows and 1..100 repeats")
    if args.data and not args.case:
        parser.error("--data requires --case")
    a = np.arange(args.rows*3, dtype=float).reshape(-1,3)
    result = dict(python=platform.python_version(), system=platform.system(), processor=platform.processor(),
                  rows=args.rows, repeats=args.repeat, numpy=np.__version__,
                  pyfluent=metadata.version("ansys-fluent-core"), measurements={})
    rows = result["measurements"]
    if sample_rows(a.tolist(),8) != sample_rows(a,8):
        raise RuntimeError("sample mismatch")
    rows["full_list"] = measure(lambda: sample_rows(a.tolist(),8),args.repeat)
    rows["bounded"] = measure(lambda: sample_rows(a,8),args.repeat)
    rows["strided_stats"] = measure(lambda: finite_stats(a[:,1]),args.repeat)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d)/"sample.trn"
        path.write_bytes(b"x"*8_000_000 + "迭代".encode("gbk"))
        rows["tail"] = measure(lambda:_read_transcript(path,8000000),args.repeat)
        def hash_file():
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
        rows["digest"] = measure(hash_file,args.repeat)
    if args.handshake:
        from omp_fluent_mcp.setup_cli import build_mcp_config
        from omp_fluent_mcp.transport_check import probe
        for server in ("pyfluent-compat","toolkit"):
            entry = next(iter(build_mcp_config(server=server)["mcpServers"].values()))
            check = asyncio.run(probe(entry, toolkit=server=="toolkit"))
            if check["status"]!="OK":
                raise RuntimeError(check)
            result[server]=check
    if args.case:
        from pyfluent_mcp_compat.adapter_file import inspect_saved_case_tool
        def inspect(mode):
            report = asyncio.run(inspect_saved_case_tool(None, case_file=str(args.case),
                                 data_file=str(args.data) if args.data else None, metadata_only=mode))
            if report["status"] != "ok" or not report.get("inputs_unchanged"):
                raise RuntimeError(report.get("error_code", "inspection failed"))
            result["input_digests"] = [report["case_sha256"], report["data_sha256"]]
        for mode in (True,False):
            rows["metadata" if mode else "file_session"] = measure(lambda: inspect(mode),args.repeat)
    print(json.dumps(result,indent=2,allow_nan=False))
    if args.compare:
        old = json.loads(args.compare.read_bytes())
        if any(result.get(k)!=old.get(k) for k in ("python","numpy","pyfluent","processor","rows","input_digests")):
            parser.error("incomparable benchmark inputs")
        for key, value in rows.items():
            if value["median_ms"] > args.max_slowdown*old["measurements"][key]["median_ms"]:
                raise SystemExit(f"regression: {key}")


if __name__ == "__main__":
    main()
