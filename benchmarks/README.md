# Local benchmarks

Run in the repository root. Use the same power profile, CPU and input digests for comparisons.

```powershell
.\.venv\Scripts\python.exe benchmarks\measure.py --handshake
.\.venv\Scripts\python.exe benchmarks\prompts\check.py
```

Use --case and --data for explicit read-only HDF5 inputs. The file route rechecks both digests. Cold startup and cached file access differ. The array comparison isolates Python list conversion on an identical array. Peak bytes are Python allocations, not total process RSS. Compare a saved JSON baseline with --compare and a chosen --max-slowdown on a stable host. Do not turn noisy hosted timings into solver speed claims.

The prompt runner replays documented requests through real stdio and validates input schemas and expected outcomes. It does not invoke or grade an LLM by default. Supply --trace file.json with a map from scenario id to a list of objects with tool, arguments and result fields. Any forbidden or unexpected call fails that scenario. Collect actual model, wall time, token counts and unsuccessful trials separately from the client logs.
