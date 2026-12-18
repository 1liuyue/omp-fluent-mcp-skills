"""Exercise the actual SDK standard streams, including final interpreter flush."""
import json
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from pyfluent_mcp_compat._stdio import run_stdio


FIXTURE = """
import sys
import anyio
from mcp.server.stdio import stdio_server
from pyfluent_mcp_compat._stdio import run_stdio

class Echo:
    def run(self, transport):
        assert transport == "stdio"
        anyio.run(self.serve)

    async def serve(self):
        async with stdio_server() as (reader, writer):
            async with reader, writer:
                async for msg in reader:
                    # PyFluent streams complete transcript lines via print.
                    print("transcript-line")
                    print("")
                    await writer.send(msg)

sys.stdout.reconfigure(line_buffering=False)
run_stdio(Echo())
assert not sys.stdout.line_buffering
"""


class StdioShutdownTests(unittest.TestCase):
    def test_transcript_never_reaches_json_pipe(self):
        env = dict(os.environ)
        env.pop("PYTHONUNBUFFERED", None)
        fixture = Path(__file__).resolve().parents[1] / "src"
        request = {"jsonrpc": "2.0", "method": "ping", "id": 7}
        result = subprocess.run(
            [sys.executable, "-c", FIXTURE], cwd=fixture, env=env,
            input=(json.dumps(request) + "\n").encode(), capture_output=True,
            timeout=30, check=True,
        )
        self.assertIn(b"transcript-line", result.stderr)
        # Parsing every line catches trailing CRLF, not just nonempty noise.
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], [request])

    def test_capture_stream_and_failure(self):
        class Broken:
            def run(self, transport):
                raise RuntimeError(transport)

        with patch("sys.stdout", StringIO()), self.assertRaisesRegex(RuntimeError, "stdio"):
            run_stdio(Broken())
