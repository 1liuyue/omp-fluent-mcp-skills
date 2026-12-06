const ADAPTIVE_SCENARIO = [
  { step: 1, checkpoint: "ckpt-800", action: "checkpoint_save", detail: "iter 800 保存稳态检查点" },
  { step: 2, checkpoint: "ckpt-800", action: "checkpoint_rollback", detail: "iter 850 连续性震荡 → 回滚 ckpt-800" },
  { step: 3, checkpoint: "ckpt-800", action: "urf_step_down", detail: "单变量降压松弛因子 0.3 → 0.2" },
  { step: 4, checkpoint: "ckpt-800", action: "linear_tol_schedule", detail: "线性求解容差分阶段 1e-2 → 1e-4" },
];

async function fetchJson(url) {
  const resp = await fetch(url, { cache: "no-store" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${url}`);
  return resp.json();
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function renderScenario() {
  const ul = document.getElementById("scenarioList");
  if (!ul) return;
  ul.innerHTML = ADAPTIVE_SCENARIO.map(
    (s) => `<li><strong>#${s.step} [${escapeHtml(s.checkpoint)}]</strong> ${escapeHtml(s.detail)}</li>`
  ).join("");
}

function renderSignoff(detail, signoffResp) {
  const s = (signoffResp && signoffResp.signoff) || detail.signoff || {};
  const banner = document.getElementById("signoffBanner");
  const blockers = s.blockers || [];
  banner.className = blockers.length ? "banner banner-warn" : "banner banner-ok";
  banner.innerHTML = `
    <strong>${escapeHtml(detail.id)}</strong> · 指纹 <code>${escapeHtml(detail.fingerprint)}</code>
    · 人工终审必需：<strong>${s.human_signoff_required ? "YES" : "NO"}</strong>
    ${blockers.length ? ` · 阻塞项 (${blockers.length})：${blockers.map(escapeHtml).join("；")}` : " · 无阻塞项（仍需人工复核后方可 PASS）"}
  `;

  const g = s.gates_summary || {};
  document.getElementById("gatesPanel").innerHTML = `
    <p>总计 <strong>${g.total ?? 0}</strong> | PASS: ${g.pass_count ?? 0} | EVIDENCE-COMPLETE: ${g.evidence_complete_count ?? 0} | FAIL: ${g.fail_count ?? 0} | N/A: ${g.na_count ?? 0}</p>
    <p>未关闭门禁：${(g.open_gates || []).length ? g.open_gates.map(escapeHtml).join(", ") : "无"}</p>
  `;

  const c = s.conservation_summary || {};
  document.getElementById("conservationPanel").innerHTML = `
    <p>通道：<code>${escapeHtml(c.source_channel || "-")}</code> · 精度：<code>${escapeHtml(c.accuracy || c.precision || "-")}</code> · 有限性校验：<strong>${c.finite_ok === false ? "FAIL" : "OK"}</strong></p>
    <p>reported_net: <code>${escapeHtml(c.reported_net ?? "-")}</code> | recomputed_net: <code>${escapeHtml(c.recomputed_net ?? "-")}</code> | 相对偏差: <code>${escapeHtml(c.relative ?? "-")}</code></p>
  `;

  const r = s.recovery_summary || {};
  const events = detail.events || [];
  document.getElementById("recoveryPanel").innerHTML = `
    <p>状态：<code>${escapeHtml(r.latest_state || "NONE")}</code> | 回滚次数：${r.rollback_count ?? 0} | URF 阶梯：${r.urf_step_downs ?? 0} | dt 减半：${r.dt_halvings ?? 0} | 已用步数：${r.attempts_used ?? 0}</p>
    ${events.length ? `<ul>${events.slice(-6).map((e) => `<li>#${e.seq} ${escapeHtml(e.action)} (${escapeHtml(e.before)} → ${escapeHtml(e.after)}) [${escapeHtml(e.checkpoint || "-")}]</li>`).join("")}</ul>` : "<p>无自适应调参事件</p>"}
  `;

  const rv = s.review_summary || {};
  document.getElementById("reviewsPanel").innerHTML = `
    <p>可用：${rv.available ? "是" : "否"} | 哈希链完整：<strong>${rv.chain_intact ? "PASS" : "N/A/BROKEN"}</strong> | 包数：${rv.packet_count ?? 0} | 分歧(dissent)：${rv.dissent_count ?? 0}</p>
    <p>最终 AI 建议：<code>${escapeHtml(rv.final_ai_verdict || "-")}</code> | 审计记录：${rv.has_audit_trail ? "已归档 decision_audit_trail.md" : "无"}</p>
  `;

  const f = s.figure_summary || {};
  const figs = detail.figures || [];
  document.getElementById("figuresPanel").innerHTML = `
    <p>图数：${f.figure_count ?? figs.length} | 出版模式：${f.publication_count ?? 0} | Figure QC：<code>${escapeHtml(f.figure_qc_status || "-")}</code> | Caption QC：<code>${escapeHtml(f.caption_qc_status || "-")}</code></p>
    ${figs.length ? `<div class="fig-grid">${figs.slice(0, 8).map((fig) => `<a class="fig-item" href="${fig.url}" target="_blank"><span>${escapeHtml(fig.name)}</span><small>${escapeHtml(fig.renderer || "-")} · ${fig.effective_dpi_x ?? "-"} DPI</small></a>`).join("")}</div>` : "<p>暂无图像产物</p>"}
  `;
}

async function selectRun(project, runId) {
  const [detail, signoff] = await Promise.all([
    fetchJson(`/api/runs/${encodeURIComponent(project)}/${encodeURIComponent(runId)}`),
    fetchJson(`/api/signoff/${encodeURIComponent(project)}/${encodeURIComponent(runId)}`),
  ]);
  renderSignoff(detail, signoff);
}

async function loadRuns() {
  const listEl = document.getElementById("runList");
  const data = await fetchJson("/api/runs");
  const runs = data.runs || [];
  if (!runs.length) {
    listEl.textContent = "未发现算例运行记录";
    return;
  }
  listEl.innerHTML = runs
    .map(
      (r) => `<button class="run-item" data-project="${escapeHtml(r.project)}" data-run="${escapeHtml(r.run_id)}">
        <strong>${escapeHtml(r.run_id)}</strong>
        <small>${escapeHtml(r.project)} · ${escapeHtml(r.status)} · ${r.has_reviews ? "含审查链" : "无审查链"}</small>
      </button>`
    )
    .join("");
  listEl.querySelectorAll(".run-item").forEach((btn) => {
    btn.addEventListener("click", () => selectRun(btn.dataset.project, btn.dataset.run));
  });
  await selectRun(runs[0].project, runs[0].run_id);
}

document.addEventListener("DOMContentLoaded", () => {
  renderScenario();
  document.getElementById("refreshBtn")?.addEventListener("click", () => loadRuns().catch(console.error));
  document.getElementById("blForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const q = new URLSearchParams(fd).toString();
    const res = await fetchJson(`/api/plan-bl?${q}`);
    document.getElementById("blOut").textContent = JSON.stringify(res, null, 2);
  });
  document.getElementById("diagForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const txt = document.getElementById("diagText").value;
    const res = await fetchJson(`/api/diagnose?text=${encodeURIComponent(txt)}`);
    document.getElementById("diagOut").textContent = JSON.stringify(res, null, 2);
  });
  loadRuns().catch((err) => {
    document.getElementById("runList").textContent = String(err);
  });
});
