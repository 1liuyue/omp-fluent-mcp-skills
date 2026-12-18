"""Run synthetic and analytical CFD acceptance examples without a solver license."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import sys
from datetime import datetime
from pathlib import Path

from omp_platform.workflow.actions import AUDIT, PREFLIGHT

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def solve_channel(n, gap, gradient, mu):
    """Cell-centred finite volumes, no slip at both half-cell wall faces."""
    if type(n) is not int or not 3 <= n <= 4096 or min(gap, gradient, mu) <= 0:
        raise ValueError("invalid channel grid or scales")
    # -mu * u'' = gradient. At a wall use an antisymmetric ghost cell.
    rhs = [gradient*(gap/n)**2/mu] * n
    diagonal = [3.] + [2.]*(n-2) + [3.]
    for i in range(1, n):
        diagonal[i] -= 1/diagonal[i-1]
        rhs[i] += rhs[i-1]/diagonal[i-1]
    speed = [0.] * n
    speed[-1] = rhs[-1]/diagonal[-1]
    for i in reversed(range(n-1)):
        speed[i] = (rhs[i]+speed[i+1])/diagonal[i]
    return speed


def channel(spec):
    """Fully developed periodic parallel plates, invariant in x on n by n cells."""
    h, u, length, mu = (spec[k] for k in ("gap_m", "mean_m_s", "length_m", "mu_Pa_s"))
    dp = 12*mu*u*length/h**2
    grids = []
    for n in spec["strips"]:
        speeds = solve_channel(n, h, dp/length, mu)
        # Check discrete momentum closure, not just the reference integral.
        ghost = [-speeds[0], *speeds, -speeds[-1]]
        defect = max(abs(mu*(2*ghost[i]-ghost[i-1]-ghost[i+1])/(h/n)**2 - dp/length)
                     for i in range(1,n+1))
        if defect > 1e-8*dp/length:
            raise ValueError("unbalanced channel momentum")
        grids.append(dict(id=f"n{n}", cells=n*n, fixed_setup=spec, converged=True,
                          metrics={"mean":dict(unit="m/s", value=sum(speeds)/n)}))
    return "grid_study", dict(runs=grids, metric="mean", unit="m/s", dim=2), {"dp_Pa":dp}


def pipe(spec):
    """Hagen-Poiseuille reference for a circular tube."""
    d = spec["diameter"]
    velocity = spec["velocity"]
    params = dict(rho=spec["rho"], velocity=velocity, diameter=d, mu=spec["mu"],
                  area=math.pi*d*d/4, sound_speed=spec["sound_speed"])
    return "operating_scales", params, {"dp_Pa":32*spec["mu"]*spec["length"]*velocity/d**2}


def thermal(spec):
    """Series thermal resistance, two slabs and two convective films."""
    resistance = sum(d/k for d,k in spec["layers_m_W_mK"]) + 1/spec["hot_h"] + 1/spec["cold_h"]
    power = spec["area_m2"]*(spec["hot_K"]-spec["cold_K"])/resistance
    params = history(spec, power)
    params["criteria"]["energy_relative_error"] = .001
    for row in params["samples"]:
        row.update(energy_in_W=power, energy_out_W=-power)
    return "get_simulation_health", params, {"power_W":power}


def history(spec, value):
    return dict(criteria=dict(residuals={"continuity":.001,"x-velocity":1e-5},
                              monitors={"observable":.01}, mass_relative_error=.001, window=3, windows=2),
                iteration=6, samples=[dict(iteration=i, residuals={"continuity":.0002,"x-velocity":1e-6},
                                           monitors={"observable":value}, mass_in_kg_s=1., mass_out_kg_s=-1.)
                                      for i in range(1,7)])


def invalid(spec):
    params = history(spec, 1.)
    del params["samples"][-1]["residuals"]["x-velocity"]
    return "get_simulation_health", params, {}


def traverse(spec):
    """Synthetic axial velocities over full annuli with known face areas."""
    areas = [math.pi*(b*b-a*a) for a,b in zip(spec["radii_m"],spec["radii_m"][1:])]
    axial = spec["axial_m_s"]
    if len(areas) != len(axial) or any(a <= 0 for a in areas):
        raise ValueError("annulus geometry")
    q = sum(a*v for a,v in zip(areas,axial))
    params = dict(values=spec["replicates_m3_s"], unit="m3/s",
                  independent_standard_components=spec["components_m3_s"])
    return "estimate_uncertainty", params, dict(volume_m3_s=q, area_mean_m_s=q/sum(areas),
                                               point_mean_m_s=sum(axial)/len(axial))


def transient(spec):
    """Implicit Euler decay and a refusal to apply the steady convergence gate."""
    error = []
    for n in spec["steps"]:
        ratio = (1 + spec["end_s"] / (spec["tau_s"]*n))**(-n)
        error.append(abs(ratio-math.exp(-spec["end_s"]/spec["tau_s"])))
    if not all(x>y for x,y in zip(error,error[1:])):
        raise ValueError("time refinement failed")
    return "get_simulation_health", dict(history(spec, ratio), time_model="transient"), {"abs_error":error[-1]}


BUILD = dict(channel=channel, pipe=pipe, thermal=thermal, missing=invalid, traverse=traverse, transient=transient)


def jobs():
    for path in sorted(CASES.glob("*.json")):
        case = read(path)
        action, params, metrics = BUILD[case["type"]](case["input"])
        tool = "cfd_preflight" if action in PREFLIGHT else "cfd_audit_run"
        yield path, case, tool, action, params, metrics


def verify(case, result, metrics):
    if result.get("status") != "ok" or not case["expected"]:
        raise ValueError(f"unusable response for {case['type']}")
    values = {}
    for key, expected in case["expected"].items():
        actual = dict(result, reference=metrics)
        for part in key.split("."):
            actual = actual[part]
        if isinstance(expected, str):
            ok = actual == expected
        else:
            ok = type(actual) in (int,float) and math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-10)
        if not ok:
            raise ValueError(f"{key}: {actual!r} != {expected!r}")
        values[key] = actual
    return values


async def run(client=None):
    cases = list(jobs())
    if sorted(case["type"] for _,case,*_ in cases) != sorted(BUILD):
        raise ValueError("missing or duplicated acceptance case")
    results = []
    for path, case, tool, action, params, metrics in cases:
        if client is None:
            result = (PREFLIGHT if action in PREFLIGHT else AUDIT)[action](**params)
        else:
            reply = await client.call_tool(tool, {"action":action,"params":params})
            wire = reply.model_dump(by_alias=True)
            if wire.get("isError"):
                raise RuntimeError(f"{tool}.{action} failed")
            result = wire.get("structuredContent") or json.loads(reply.content[0].text)
        values = verify(case, result, metrics)
        results.append(dict(case=path.name, sha256=sha(path), size_bytes=path.stat().st_size,
                            mtime_ns=path.stat().st_mtime_ns, tool=tool, action=action, values=values))
        print(path.stem, json.dumps(values, sort_keys=True))
    return results


async def stdio(server):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    module = "toolkit_server" if server=="toolkit" else "server"
    args = ["-m", "pyfluent_mcp_compat."+module]
    if server=="compat":
        args.extend(["--policy", "standard", "--tool-profile", "offline"])
    params = StdioServerParameters(command=sys.executable, args=args, env={"PYTHONUTF8":"1"})
    async with asyncio.timeout(90), stdio_client(params) as (r,w), ClientSession(r,w) as client:
        await client.initialize()
        tools = {tool.name for tool in (await client.list_tools()).tools}
        if not {"cfd_preflight","cfd_audit_run"} <= tools or "apply_cfd_transaction" in tools:
            raise ValueError("unexpected offline tool visibility")
        return await run(client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", choices=["local", "toolkit", "compat"], default="local")
    parser.add_argument("--record", action="store_true")
    opt = parser.parse_args()
    results = asyncio.run(run() if opt.server=="local" else stdio(opt.server))
    if opt.record:
        from omp_fluent_mcp import __version__
        directory = ROOT.parent / "projects" / "sandbox" / "runs"
        directory /= "demo-"+opt.server+"-"+datetime.now().strftime("%m%d-%H%M%S")
        directory.mkdir(parents=True, exist_ok=False)
        target = directory / "verification.json"
        data = dict(scope="offline numerical references and synthetic telemetry", profile=opt.server,
                    solver_started=False, version=__version__, settings_diff=[], output=str(target),
                    sources=str(CASES), results=results)
        target.write_text(json.dumps(data,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        print(target)
    print("Offline references checked. No live solve or physical approval.")


if __name__ == "__main__":
    main()
