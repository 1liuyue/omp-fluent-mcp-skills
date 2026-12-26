# PyFluent 官方案例专属提示词库

[返回 Demo 演示中心](../README.md) · [通用 Prompt 库](../../docs/prompts/README.md) · [首页](../../README.md)

这里收录 OMP Fluent 迁移的官方 PyFluent 案例自然语言驱动提示词，可直接复制到连接了 `omp-fluent` MCP 的 AI 客户端中执行。

---

<a id="offline"></a>
## 0. 一键零许可离线验收（全部 6 个「基础流场、传热与混合」官方案例）

```text
请执行 `python demo/run_pyfluent_demos.py --offline`，核对「基础流场、传热与混合」类别全部 6 个 1:1 官方 PyFluent 案例（01-mixing-elbow 至 06-exhaust-system-ftm）的离线治理汇总 `demo/.runs/pyfluent-demos/offline_summary.json`，向我汇报每个案例的官方规格路由、L2/L3 编译操作清单、Sobol 采样预览、记忆召回与 600 dpi 图件 QC 结论。
```

---

## 一、基础流场、传热与混合（`basic-flow-heat-mixing/`）

<a id="case-01"></a>
### 1. PyFluent 01 · Mixing Elbow 湍流混合与传热

见 [01-mixing-elbow/prompt.md](../basic-flow-heat-mixing/01-mixing-elbow/prompt.md)。

<a id="case-02"></a>
### 2. PyFluent 02 · 翅片管流固共轭传热（CHT）

见 [02-conjugate-heat-transfer/prompt.md](../basic-flow-heat-mixing/02-conjugate-heat-transfer/prompt.md)。

<a id="case-03"></a>
<a id="preview"></a>
### 3. PyFluent 03 · 静态混合器参数研究与零求解矩阵预览

见 [03-parametric-static-mixer/prompt.md](../basic-flow-heat-mixing/03-parametric-static-mixer/prompt.md)。

<a id="case-04"></a>
<a id="memory-recall"></a>
### 4. PyFluent 04 · 组分输运与 2D 轴对称燃烧

见 [04-species-transport/prompt.md](../basic-flow-heat-mixing/04-species-transport/prompt.md)。

<a id="case-05"></a>
### 5. PyFluent 05 · 催化转化器多孔介质流动

见 [05-catalytic-converter/prompt.md](../basic-flow-heat-mixing/05-catalytic-converter/prompt.md)。

<a id="case-06"></a>
<a id="walkthrough"></a>
### 6. PyFluent 06 · 排气歧管容错网格（FTM）端到端演练

见 [06-exhaust-system-ftm/prompt.md](../basic-flow-heat-mixing/06-exhaust-system-ftm/prompt.md)。

## 外气动、可压缩流与瞬态

- [07 · Ahmed Body 外气动与车身测力](../aero-compressible-transient/07-ahmed-body/prompt.md)
- [08 · 跨声速外流与激波定位](../aero-compressible-transient/08-external-compressible-flow/prompt.md)
- [09 · 喷管稳态建场与瞬态背压](../aero-compressible-transient/09-transient-compressible-nozzle/prompt.md)
