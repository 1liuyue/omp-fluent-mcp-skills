"""Keep line-oriented solver transcripts out of the stdio protocol at shutdown."""
from __future__ import annotations

import sys
from typing import Any


def run_stdio(server: Any) -> None:
    """Flush print callbacks while the MCP transport still diverts fd 1.

    The SDK writes JSON on its own stream and temporarily directs fd 1 to
    stderr. A block-buffered sys.stdout may otherwise flush a transcript
    line after fd 1 has been restored to the client's pipe.
    """
    stream = sys.stdout
    configure = getattr(stream, "reconfigure", None)
    if not callable(configure) or getattr(stream, "line_buffering", True):
        server.run(transport="stdio")
        return

    configure(line_buffering=True)
    try:
        server.run(transport="stdio")
    finally:
        if not stream.closed:
            configure(line_buffering=False)
