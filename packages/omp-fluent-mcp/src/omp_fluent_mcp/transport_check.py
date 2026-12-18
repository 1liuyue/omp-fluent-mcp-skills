"""Run a solver-free handshake against the same executable published to clients."""
import asyncio
import json
import time

from ._resources import data_file
from .tool_profiles import visible_names


async def probe(entry, toolkit=False, timeout=30):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = entry["env"]
    params = StdioServerParameters(command=entry["command"], args=entry.get("args", []), env=env)
    start = time.perf_counter()
    async with asyncio.timeout(timeout), stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            names = []
            cursor = None
            for _ in range(100):
                page = await client.list_tools(cursor=cursor) if cursor else await client.list_tools()
                names.extend(t.name for t in page.tools)
                cursor = page.model_dump(by_alias=True).get("nextCursor")
                if not cursor:
                    break
            else:
                raise RuntimeError("tools/list pagination limit")
            if toolkit:
                from pyfluent_mcp_compat.tool_registry import toolkit_exposed_names
                expected = toolkit_exposed_names()
            else:
                policy = await client.read_resource("omp://policy")
                active = json.loads(policy.contents[0].text)
                if (active["policy_mode"] != env["OMP_FLUENT_POLICY"] or
                        active["tool_profile"] != env["OMP_FLUENT_TOOL_PROFILE"]):
                    raise RuntimeError("policy mismatch")
                inventory = json.loads(data_file("expected-tools.json").read_bytes())["tool_names"]
                expected = visible_names(inventory, active["policy_mode"], active["tool_profile"])
            ok = set(names) == set(expected) and len(names) == len(expected)
            return dict(name="mcp_handshake", status="OK" if ok else "FAIL",
                        missing=sorted(set(expected)-set(names)), extra=sorted(set(names)-set(expected)),
                        duration_s=round(time.perf_counter()-start, 3), count=len(names))
