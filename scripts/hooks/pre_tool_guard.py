"""PreToolUse command hook for JSON-speaking agent hosts."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from omp_fluent_mcp.cli_v5 import add_hook_options, hook_check


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    add_hook_options(parser)
    sys.exit(hook_check(parser.parse_args(), lambda obj: print(json.dumps(obj))))
