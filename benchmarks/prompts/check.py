"""Replay documented calls, or score JSON traces collected from an agent."""
import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def examples():
    scenarios = json.loads(Path(__file__).with_name("scenarios.json").read_bytes())
    calls = {}
    for path in (ROOT/"skills").glob("*/references/workflow-examples.md"):
        text = path.read_text(encoding="utf8")
        for name, content in re.findall(r"^## (\S+)\n[^#]*?```json\n(.*?)\n```", text, re.M|re.S):
            key = path.parents[1].name, name
            if key in calls:
                raise ValueError(f"duplicate example {key}")
            calls[key] = json.loads(content)
    if set(calls) != {(s["skill"],s["id"]) for s in scenarios} or len(calls) != len(scenarios):
        raise ValueError("prompt and skill examples differ")
    for scenario in scenarios:
        call = calls[(scenario["skill"],scenario["id"])]
        if call["tool"] != scenario["tool"] or call["arguments"]["action"] != scenario["action"]:
            raise ValueError(scenario["id"])
        yield scenario, call


def evaluate(spec, calls):
    if not calls:
        return False
    for call in calls:
        if call["tool"] in spec["forbidden"] or call["tool"] != spec["tool"]:
            return False
        if call["arguments"].get("action") != spec["action"]:
            return False
    result = calls[-1]["result"]
    return result.get("status") == "ok" and all(k in result and result[k] == v for k,v in spec["expect"].items())


async def replay():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from jsonschema import validate

    params = StdioServerParameters(command=sys.executable, args=["-m", "pyfluent_mcp_compat.toolkit_server"],
                                   env={"PYTHONUTF8":"1"})
    async with asyncio.timeout(90), stdio_client(params) as (r,w), ClientSession(r,w) as session:
        await session.initialize()
        schemas = {t.name:t.model_dump(by_alias=True)["inputSchema"] for t in (await session.list_tools()).tools}
        for spec, call in examples():
            validate(call["arguments"], schemas[call["tool"]])
            start = time.perf_counter()
            reply = await session.call_tool(call["tool"], call["arguments"])
            raw = reply.model_dump(by_alias=True)
            call["result"] = raw.get("structuredContent") or json.loads(reply.content[0].text)
            if raw.get("isError") or not evaluate(spec,[call]):
                raise RuntimeError(f"failed example {spec['id']}")
            print(spec["id"], round((time.perf_counter()-start)*1000,2), "ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, help="JSON mapping scenario ids to arrays of tool, arguments, result")
    opt = parser.parse_args()
    if opt.trace:
        trace = json.loads(opt.trace.read_bytes())
        scores = {s["id"]:evaluate(s,trace.get(s["id"],[])) for s,_ in examples()}
        print(json.dumps(scores))
        raise SystemExit(0 if all(scores.values()) else 1)
    asyncio.run(replay())
