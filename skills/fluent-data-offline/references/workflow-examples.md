# Read-only MCP examples

Use the declared SI inputs and check actual tools/list before calling. No example grants permission to change solver state. The assertions below are offline contract tests.

## uncertainty

两次压差读数 1、3 Pa，没有其他不确定度分量，取 k=2。

```json
{
  "tool": "cfd_audit_run",
  "arguments": {
    "action": "estimate_uncertainty",
    "params": {
      "values": [
        1,
        3
      ],
      "unit": "Pa",
      "independent_standard_components": []
    }
  }
}
```

## resume

对比入口速度 2 到 3 的设置变化，不得重置场或写入。

```json
{
  "tool": "cfd_preflight",
  "arguments": {
    "action": "compare_setup",
    "params": {
      "before": {
        "velocity": 2
      },
      "after": {
        "velocity": 3
      }
    }
  }
}
```
