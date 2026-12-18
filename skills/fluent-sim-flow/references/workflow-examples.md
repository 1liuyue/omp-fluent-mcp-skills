# Read-only MCP examples

Use the declared SI inputs and check actual tools/list before calling. No example grants permission to change solver state. The assertions below are offline contract tests.

## physics

用 SI 单位核算水在 10 mm 圆管以 0.05 m/s 流动的 Re。ρ=1000 kg/m³，μ=0.001 Pa·s。

```json
{
  "tool": "cfd_preflight",
  "arguments": {
    "action": "operating_scales",
    "params": {
      "rho": 1000,
      "velocity": 0.05,
      "diameter": 0.01,
      "mu": 0.001,
      "area": 0.0000785398163397
    }
  }
}
```

## study

规划速度 1、2 m/s 与温度 300、310 K 的全因子试验，不启动求解器。

```json
{
  "tool": "cfd_preflight",
  "arguments": {
    "action": "plan_parameter_study",
    "params": {
      "parameters": {
        "velocity_m_s": [
          1,
          2
        ],
        "temperature_K": [
          300,
          310
        ]
      }
    }
  }
}
```

## recovery

发现负体积，请给恢复建议，禁止继续迭代。

```json
{
  "tool": "cfd_audit_run",
  "arguments": {
    "action": "explain_failure",
    "params": {
      "symptom": "negative_cell_volume"
    }
  }
}
```

## unknown

四个样本窗口只收到空列表，报告收敛证据缺口。

```json
{
  "tool": "cfd_audit_run",
  "arguments": {
    "action": "get_simulation_health",
    "params": {
      "criteria": {
        "residuals": {
          "continuity": 0.001
        },
        "monitors": {
          "dp": 0.01
        },
        "window": 4,
        "windows": 1,
        "mass_relative_error": 0.001
      },
      "iteration": 90,
      "samples": []
    }
  }
}
```
