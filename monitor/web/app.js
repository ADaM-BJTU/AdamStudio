/**
 * 协同进化全自动观测台前端：按后端只读接口声明渲染四层观测视图，不写死任何评测名、框架名或模型名。
 *
 * 状态集中在 state 对象中：
 * - benchmark / minK / experiment 控制向后端 /api/evolution 请求的聚合范围；
 * - layerFilter / funnelFilter / quadrantFilter / subsetFilter / search / sortBy 在前端实时过滤与排序分支表；
 * - autoPoll 开启时每 15 秒静默拉取最新快照，对话框打开期间不打断用户正在查看的详情。
 */

const state = {
  benchmarks: [],
  activeRuns: [],
  benchmark: '',
  minK: 3,
  experiment: '',
  snapshot: null,
  activeTab: 'matrix',
  layerFilter: 'all',
  funnelFilter: 'all',
  quadrantFilter: 'all',
  subsetFilter: 'all',
  search: '',
  sortBy: 'verified_drop',
  inboxExpanded: false,
  autoPoll: true,
  loading: false,
};

const QUADRANT_META = {
  universal_hard: { label: '普适困难', cls: 'pill-red', desc: '参评模型族均出现无噪有效掉分' },
  model_specific: { label: '模型特定盲区', cls: 'pill-accent', desc: '部分模型显著掉分，其余模型保留率 ≥95%' },
  pending_recheck: { label: '单次掉分待复核', cls: 'pill-amber', desc: '已观测到掉分，但无噪试次数尚未达到复核门槛 k' },
  inverted_gain: { label: '反常涨分倒挂', cls: 'pill-purple', desc: '分支均分反超同模基线 >5pp，需排查基线噪声或反向提示' },
  cliff_zero: { label: '全灭疑似死题', cls: 'pill-coral', desc: '多模型最高分均为 0%，建议抽检环境与隐式契约' },
  saturated_easy: { label: '无区分度饱和', cls: 'pill-green', desc: '各模型保留率高，未形成明显掉分压测' },
  unpaired_or_noisy: { label: '缺无噪基线配对', cls: 'pill-ink', desc: '仅有分支或基线单侧数据，或试次均被硬噪声拦截' },
  unevaluated: { label: '尚未评测', cls: 'pill-ink', desc: '仅在题包目录物化，尚无对应试次输出' },
};

const ACCEPT_META = {
  dual_passed: { label: '正+反双测通过', cls: 'pill-green' },
  single_passed: { label: '单侧验收通过', cls: 'pill-amber' },
  failed: { label: '验收未通过', cls: 'pill-red' },
  unverified: { label: '未跑验收', cls: 'pill-ink' },
};

/** 转义 HTML 文本节点与属性值，防止题面或分支标识中的特殊字符破坏 DOM。 */
function esc(val) {
  if (val === null || val === undefined) return '';
  return String(val)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

const pct = (v, digits = 1) => (typeof v === 'number' && Number.isFinite(v) ? `${(v * 100).toFixed(digits)}%` : '—');
const pp = (v, digits = 1) => {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  const num = v * 100;
  return `${num > 0 ? '+' : ''}${num.toFixed(digits)}pp`;
};
const fmtTokens = (v) => {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
  return String(Math.round(v));
};
const fmtUsd = (v) => (typeof v === 'number' && Number.isFinite(v) ? `$${v.toFixed(v < 0.01 ? 4 : 3)}` : '—');

async function fetchJson(url, opts) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `请求失败 (HTTP ${res.status})`);
  return data;
}

async function init() {
  bindEvents();
  try {
    const overview = await fetchJson('/api/overview');
    state.benchmarks = overview.benchmarks || [];
    state.activeRuns = overview.active_runs || [];
    state.benchmark = overview.default_benchmark || (state.benchmarks[0]?.benchmark ?? '');
    renderBenchmarkOptions();
    renderActiveRunsBanner();
    if (state.benchmark) {
      await loadEvolution();
    }
  } catch (err) {
    document.getElementById('alerts-strip').innerHTML =
      `<div class="inbox-bar"><span class="pill pill-red">加载失败</span><span>${esc(err.message)}</span></div>`;
  }

  setInterval(async () => {
    if (!state.autoPoll || state.loading || document.hidden) return;
    try {
      const ov = await fetchJson('/api/overview');
      state.activeRuns = ov.active_runs || [];
      renderActiveRunsBanner();
      if (state.benchmark) await loadEvolution(true);
    } catch {
      // 后台静默同步失败时不打断当前视图。
    }
  }, 15000);
}

function bindEvents() {
  document.getElementById('benchmark-select').addEventListener('change', async (e) => {
    state.benchmark = e.target.value;
    state.experiment = '';
    resetLocalFilters(false);
    await loadEvolution();
  });

  document.getElementById('experiment-select').addEventListener('change', async (e) => {
    state.experiment = e.target.value;
    await loadEvolution();
  });

  document.querySelectorAll('.segmented button[data-k]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const nextK = Number(btn.dataset.k);
      if (nextK === state.minK) return;
      state.minK = nextK;
      document.querySelectorAll('.segmented button[data-k]').forEach((b) => b.classList.toggle('active', Number(b.dataset.k) === nextK));
      await loadEvolution();
    });
  });

  const pollBtn = document.getElementById('auto-poll-btn');
  pollBtn.addEventListener('click', () => {
    state.autoPoll = !state.autoPoll;
    pollBtn.classList.toggle('active', state.autoPoll);
  });

  document.getElementById('refresh-btn').addEventListener('click', async () => {
    const btn = document.getElementById('refresh-btn');
    btn.disabled = true;
    btn.textContent = '扫描中…';
    try {
      await fetchJson('/api/refresh', { method: 'POST' });
      await loadEvolution();
    } finally {
      btn.disabled = false;
      btn.textContent = '强制重扫';
    }
  });

  document.querySelectorAll('.tab-btn[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  document.getElementById('quadrant-filter').addEventListener('change', (e) => {
    state.quadrantFilter = e.target.value;
    renderWorkbench();
  });
  document.getElementById('subset-filter').addEventListener('change', (e) => {
    state.subsetFilter = e.target.value;
    renderWorkbench();
  });
  document.getElementById('sort-select').addEventListener('change', (e) => {
    state.sortBy = e.target.value;
    renderWorkbench();
  });
  document.getElementById('search-input').addEventListener('input', (e) => {
    state.search = e.target.value.trim().toLowerCase();
    renderWorkbench();
  });
  document.getElementById('reset-filter-btn').addEventListener('click', () => {
    resetLocalFilters(true);
  });

  const dialog = document.getElementById('branch-modal');
  document.getElementById('modal-close-btn').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) dialog.close();
  });
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll('.tab-btn[data-tab]').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('tab-panel-matrix').classList.toggle('hidden', tab !== 'matrix');
  document.getElementById('tab-panel-web').classList.toggle('hidden', tab !== 'web');
  document.getElementById('tab-panel-timeline').classList.toggle('hidden', tab !== 'timeline');
  document.getElementById('matrix-filters').classList.toggle('hidden', tab === 'timeline');
}

function resetLocalFilters(rerender = true) {
  state.layerFilter = 'all';
  state.funnelFilter = 'all';
  state.quadrantFilter = 'all';
  state.subsetFilter = 'all';
  state.search = '';
  document.getElementById('quadrant-filter').value = 'all';
  document.getElementById('subset-filter').value = 'all';
  document.getElementById('search-input').value = '';
  if (rerender && state.snapshot) {
    renderFunnel();
    renderLayerStrip();
    renderWorkbench();
  }
}

function renderBenchmarkOptions() {
  const sel = document.getElementById('benchmark-select');
  sel.innerHTML = state.benchmarks
    .map((b) => `<option value="${esc(b.benchmark)}" ${b.benchmark === state.benchmark ? 'selected' : ''}>${esc(b.label)} (${b.branch_count} 分支 / ${b.task_count} 题)</option>`)
    .join('');
}

function renderActiveRunsBanner() {
  const el = document.getElementById('active-runs-banner');
  if (!state.activeRuns.length) {
    el.classList.add('hidden');
    return;
  }
  el.classList.remove('hidden');
  el.innerHTML = `<strong>实时运行中 (${state.activeRuns.length})：</strong>` +
    state.activeRuns
      .slice(0, 4)
      .map((r) => `<span><code>${esc(r.benchmark)}</code> · ${esc(r.label || r.id)} (${r.done ?? 0}/${r.total ?? '?'} 完赛, 活跃 ${r.active ?? 0})</span>`)
      .join(' · ');
}

async function loadEvolution(silent = false) {
  if (!state.benchmark) return;
  state.loading = true;
  try {
    const params = new URLSearchParams({ benchmark: state.benchmark, min_k: String(state.minK) });
    if (state.experiment) params.set('experiment', state.experiment);
    const snap = await fetchJson(`/api/evolution?${params.toString()}`);
    state.snapshot = snap;
    if (!silent || !state.experiment) updateExperimentSelector(snap);
    updateSubsetSelector(snap);
    renderAll();
  } finally {
    state.loading = false;
  }
}

function updateExperimentSelector(snap) {
  // 限定单批次时保留原下拉列表以便用户切回全部历史。
  const sel = document.getElementById('experiment-select');
  if (state.experiment && sel.options.length > 1) {
    sel.value = state.experiment;
    return;
  }
  const opts = [`<option value="">全部历史汇总 (${snap.experiments.length} 批次)</option>`];
  for (const ex of snap.experiments) {
    const tag = ex.is_replay ? '[Replay重评] ' : '';
    opts.push(`<option value="${esc(ex.experiment)}" ${ex.experiment === state.experiment ? 'selected' : ''}>${esc(tag + ex.experiment)} (${ex.clean_trials}/${ex.total_trials})</option>`);
  }
  sel.innerHTML = opts.join('');
}

function updateSubsetSelector(snap) {
  const subsets = [...new Set(snap.branches.map((b) => b.subset).filter(Boolean))].sort();
  const sel = document.getElementById('subset-filter');
  if (!subsets.length) {
    sel.classList.add('hidden');
    state.subsetFilter = 'all';
    return;
  }
  sel.classList.remove('hidden');
  const cur = subsets.includes(state.subsetFilter) ? state.subsetFilter : 'all';
  state.subsetFilter = cur;
  sel.innerHTML = `<option value="all">全部子赛道 (${subsets.length})</option>` +
    subsets.map((s) => `<option value="${esc(s)}" ${s === cur ? 'selected' : ''}>子赛道：${esc(s)}</option>`).join('');
}

function renderAll() {
  if (!state.snapshot) return;
  renderAlertsInbox();
  renderFunnel();
  renderNoisePanel();
  renderModelLedgers();
  renderLayerStrip();
  renderWorkbench();
}

function renderAlertsInbox() {
  const snap = state.snapshot;
  const alerts = snap.alerts || [];
  const wrap = document.getElementById('alerts-strip');
  if (!alerts.length) {
    wrap.innerHTML = `<div class="inbox-bar clean"><div class="inbox-chips"><span class="pill pill-green">熔断巡检全部正常</span><span class="card-sub">当前范围内未触发跨层违规、验收失败、死题或评审剧烈抖动告警</span></div></div>`;
    return;
  }

  const byKind = {};
  for (const a of alerts) {
    byKind[a.kind] = byKind[a.kind] || { count: 0, severity: a.severity, title: a.title };
    byKind[a.kind].count += 1;
  }

  const chipMap = {
    noise_spike: { filter: null, text: '环境噪声率超警戒' },
    multi_layer_violation: { filter: 'multi_layer', text: '跨层混改违规' },
    acceptance_failed: { filter: null, text: '双测验收未过' },
    judge_volatility: { filter: 'judge_volatile', text: 'LLM Judge 波动 >15pp' },
    cliff_zero: { filter: 'cliff_zero', text: '多模全灭疑似死题' },
    inverted_gain: { filter: 'inverted_gain', text: '困难分支反常倒挂' },
  };

  const chipsHtml = Object.entries(byKind)
    .map(([kind, info]) => {
      const meta = chipMap[kind] || { filter: null, text: info.title };
      const cls = info.severity === 'error' ? 'err' : 'warn';
      return `<button type="button" class="alert-chip ${cls}" data-alert-kind="${esc(kind)}" data-qfilter="${esc(meta.filter || '')}">
        <span>${esc(meta.text)}</span><strong>${info.count}</strong>
      </button>`;
    })
    .join('');

  const drawerHtml = state.inboxExpanded
    ? `<div class="inbox-drawer">
        ${alerts
          .map(
            (a) => `<div class="inbox-item">
              <div class="inbox-item-head">
                <span class="${a.severity === 'error' ? 'pill pill-red' : 'pill pill-amber'}">${esc(a.title)}</span>
                ${a.branch_id ? `<button type="button" class="btn-link" data-open-branch="${esc(a.branch_id)}">查看取证 →</button>` : ''}
              </div>
              ${a.branch_id ? `<code>${esc(a.branch_id)}</code>` : ''}
              <span class="card-sub">${esc(a.detail)}</span>
            </div>`
          )
          .join('')}
      </div>`
    : '';

  wrap.innerHTML = `
    <div class="inbox-bar">
      <div class="inbox-chips">
        <strong style="font-size:12.5px;">自动熔断与人工抽检收件箱 (${alerts.length})：</strong>
        ${chipsHtml}
      </div>
      <button type="button" class="btn-link" id="toggle-inbox-btn">${state.inboxExpanded ? '收起明细 ▲' : '展开待抽检清单 ▼'}</button>
    </div>
    ${drawerHtml}
  `;

  document.getElementById('toggle-inbox-btn')?.addEventListener('click', () => {
    state.inboxExpanded = !state.inboxExpanded;
    renderAlertsInbox();
  });
  wrap.querySelectorAll('[data-qfilter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const qf = btn.dataset.qfilter;
      if (qf === 'multi_layer') {
        state.layerFilter = 'multi_layer';
        switchTab('matrix');
        renderLayerStrip();
        renderWorkbench();
      } else if (qf) {
        state.quadrantFilter = qf;
        document.getElementById('quadrant-filter').value = qf;
        switchTab('matrix');
        renderWorkbench();
      } else {
        state.inboxExpanded = true;
        renderAlertsInbox();
      }
    });
  });
  wrap.querySelectorAll('[data-open-branch]').forEach((btn) => {
    btn.addEventListener('click', () => openBranchModal(btn.dataset.openBranch));
  });
}

function renderFunnel() {
  const f = state.snapshot.funnel;
  const total = Math.max(1, f.total_branches);
  const convText = f.candidate_drop_k1 > 0
    ? `初筛掉分 ${f.candidate_drop_k1} → k≥${state.minK} 复核入库 ${f.verified_drop_min_k}`
    : `已入库真实困难分支 ${f.verified_drop_min_k}`;
  document.getElementById('funnel-badge').textContent = convText;

  const stages = [
    { id: 'all', num: 1, label: '候选分支总量', count: f.total_branches, base: total, color: '#646670' },
    { id: 'single_layer', num: 2, label: '单分支单层合规', count: f.single_layer_compliant, base: total, color: '#3b5bdb' },
    { id: 'dual_accepted', num: 3, label: '正反例双测验收通过', count: f.dual_acceptance_passed, base: total, color: '#1d7452' },
    { id: 'paired_clean', num: 4, label: '零异常无噪配对完赛', count: f.evaluated_clean_paired, base: total, color: '#248277' },
    { id: 'drop_k1', num: 5, label: '单次有效掉分候选 (k≥1)', count: f.candidate_drop_k1, base: Math.max(1, f.evaluated_clean_paired), color: '#d97706' },
    { id: 'drop_verified', num: 6, label: `复核确认困难分支 (k≥${state.minK})`, count: f.verified_drop_min_k, base: Math.max(1, f.evaluated_clean_paired), color: '#b42d3b' },
  ];

  const container = document.getElementById('funnel-container');
  container.innerHTML = stages
    .map((s) => {
      const widthPct = Math.min(100, Math.max(s.count > 0 ? 4 : 0, (s.count / total) * 100));
      const ratioPct = ((s.count / s.base) * 100).toFixed(0);
      const selected = state.funnelFilter === s.id && s.id !== 'all';
      return `<div class="funnel-row ${selected ? 'selected' : ''}" data-fstage="${esc(s.id)}">
        <div class="funnel-label"><span class="funnel-step-num">${s.num}</span><span>${esc(s.label)}</span></div>
        <div class="funnel-track"><div class="funnel-fill" style="width:${widthPct}%; background:${s.color};"></div></div>
        <div class="funnel-stat"><strong>${s.count}</strong><small>(${ratioPct}%)</small></div>
      </div>`;
    })
    .join('');

  container.querySelectorAll('.funnel-row').forEach((row) => {
    row.addEventListener('click', () => {
      const stage = row.dataset.fstage;
      state.funnelFilter = state.funnelFilter === stage ? 'all' : stage;
      switchTab('matrix');
      renderFunnel();
      renderWorkbench();
    });
  });
}

function renderNoisePanel() {
  const t = state.snapshot.totals;
  const total = t.scanned_trials || 0;
  const cleanPct = total > 0 ? (t.clean_trials / total) * 100 : 100;
  const noisyPct = 100 - cleanPct;

  const badge = document.getElementById('clean-rate-badge');
  badge.textContent = `无噪有效试次 ${t.clean_trials} / ${total} (${cleanPct.toFixed(1)}%)`;
  badge.className = `pill ${cleanPct >= 85 ? 'pill-green' : 'pill-amber'}`;

  document.getElementById('noise-health-bar').innerHTML = `
    <div class="health-bar">
      <div class="health-clean" style="width:${cleanPct}%"></div>
      <div class="health-noisy" style="width:${noisyPct}%"></div>
    </div>
    <div class="health-legend">
      <span>● 零异常无噪试次：<strong>${t.clean_trials}</strong></span>
      <span>● 已剥离硬噪声/异常：<strong>${t.noisy_trials}</strong>（不计入掉分）</span>
      <span>● 原提交离线重评 (Replay)：<strong>${t.replay_trials}</strong></span>
    </div>
  `;

  const items = state.snapshot.noise_breakdown || [];
  const listEl = document.getElementById('noise-list');
  if (!items.length) {
    listEl.innerHTML = `<div class="card-sub">当前范围内未检测到任何环境或评分噪声试次。</div>`;
    return;
  }
  listEl.innerHTML = items
    .map(
      (n) => `<div class="noise-item ${n.severity}">
        <div>
          <div style="font-weight:600;">${esc(n.label)}</div>
          <small style="color:var(--muted);font-size:11px;">${n.severity === 'hard' ? '硬噪声 · 已剥离' : '软告警 · 保留成绩待查'}</small>
        </div>
        <span class="noise-count">${n.count}</span>
      </div>`
    )
    .join('');
}

function renderModelLedgers() {
  const snap = state.snapshot;
  document.getElementById('scan-meta').textContent =
    `快照更新于 ${snap.observed_at.replace('T', ' ')} · 扫描耗时 ${snap.elapsed_ms} ms`;

  const ledgers = snap.model_ledgers || [];
  const grid = document.getElementById('model-ledger-grid');
  if (!ledgers.length) {
    grid.innerHTML = `<div class="card empty-state">当前评测范围尚无已完成 Base↔Branch 配对的模型试次记录。</div>`;
    return;
  }

  grid.innerHTML = ledgers
    .map((m) => {
      const dropCls = m.paired_drop < -0.001 ? 'pill-red' : m.paired_drop > 0.01 ? 'pill-purple' : 'pill-ink';
      const toolInflation =
        m.avg_tool_calls && m.base_avg_tool_calls
          ? `${(m.avg_tool_calls / Math.max(1, m.base_avg_tool_calls)).toFixed(2)}x 基线`
          : '配对工具均值';
      const scissorGap = ((m.branch_pass_at_k - m.branch_pass_hat_k) * 100).toFixed(1);
      return `<article class="ledger-card">
        <div class="ledger-head">
          <div>
            <div class="ledger-model-name">${esc(m.model_family)}</div>
            <div class="ledger-channels">${m.channels.length} 个渠道已归一 · 框架：${esc(m.harnesses.join(', '))}</div>
          </div>
          <span class="pill ${dropCls}">${pp(m.paired_drop)}</span>
        </div>

        <div class="metrics-6">
          <div class="m-box">
            <span class="m-label">① 均分 (Mean)</span>
            <span class="m-val">${pct(m.branch_mean)}</span>
            <span class="m-sub">Base ${pct(m.base_mean)} (${m.verified_branch_count || m.paired_branch_count} 分支)</span>
          </div>
          <div class="m-box">
            <span class="m-label">② 配对降幅 (Δ)</span>
            <span class="m-val" style="color:${m.paired_drop < 0 ? 'var(--red)' : 'var(--ink)'}">${pp(m.paired_drop)}</span>
            <span class="m-sub">Max ${pct(m.base_max)} → ${pct(m.branch_max)}</span>
          </div>
          <div class="m-box">
            <span class="m-label">③ 得分保留率</span>
            <span class="m-val">${pct(m.retention)}</span>
            <span class="m-sub">口径 ${esc(m.pool_mode)}</span>
          </div>
          <div class="m-box">
            <span class="m-label">④ 稳定性 Pass^${state.minK}</span>
            <span class="m-val">${pct(m.branch_pass_hat_k)}</span>
            <span class="m-sub">Base ${pct(m.base_pass_hat_k)}</span>
          </div>
          <div class="m-box">
            <span class="m-label">⑤ 平均 Token / 成本</span>
            <span class="m-val">${fmtTokens(m.avg_tokens)}</span>
            <span class="m-sub">输出 ${fmtTokens(m.avg_output_tokens)} · ${fmtUsd(m.avg_cost_usd)}</span>
          </div>
          <div class="m-box">
            <span class="m-label">⑥ 平均工具调用</span>
            <span class="m-val">${m.avg_tool_calls ?? '—'}</span>
            <span class="m-sub">${esc(toolInflation)}</span>
          </div>
        </div>

        <div class="scissor-block">
          <div class="scissor-row">
            <span style="font-weight:600;color:var(--muted);">Pass@${state.minK} (上限)</span>
            <div class="dual-bar">
              <div class="dual-bar-base" style="width:${(m.base_pass_at_k * 100).toFixed(1)}%"></div>
              <div class="dual-bar-branch" style="width:${(m.branch_pass_at_k * 100).toFixed(1)}%;background:#2b4acb;"></div>
            </div>
            <span style="text-align:right;">${pct(m.base_pass_at_k, 0)} → <strong>${pct(m.branch_pass_at_k, 0)}</strong></span>
          </div>
          <div class="scissor-row">
            <span style="font-weight:600;color:var(--muted);">Pass^${state.minK} (稳态)</span>
            <div class="dual-bar">
              <div class="dual-bar-base" style="width:${(m.base_pass_hat_k * 100).toFixed(1)}%"></div>
              <div class="dual-bar-branch" style="width:${(m.branch_pass_hat_k * 100).toFixed(1)}%;background:#1d7452;"></div>
            </div>
            <span style="text-align:right;">${pct(m.base_pass_hat_k, 0)} → <strong>${pct(m.branch_pass_hat_k, 0)}</strong></span>
          </div>
          <div style="font-size:11px;color:var(--subtle);text-align:right;">
            上限与稳态剪刀差：<strong>${scissorGap}pp</strong>（剪刀差越大代表靠随机采样撞大运，尚未稳定掌握）
          </div>
        </div>
      </article>`;
    })
    .join('');
}

function renderLayerStrip() {
  const layers = state.snapshot.layer_summary || [];
  const totalBranches = state.snapshot.funnel.total_branches;
  const totalVerified = state.snapshot.funnel.verified_drop_min_k;
  const strip = document.getElementById('layer-strip');

  const allCard = `<button type="button" class="layer-card ${state.layerFilter === 'all' ? 'active' : ''}" data-layer="all">
    <div class="layer-card-top">
      <span>全部环境层</span>
      <span class="pill pill-ink">${totalBranches} 分支</span>
    </div>
    <div class="layer-card-metrics">
      <span>已配对 ${state.snapshot.funnel.evaluated_clean_paired}</span>
      <span>复核掉分 <strong>${totalVerified}</strong></span>
    </div>
  </button>`;

  const cards = layers
    .map(
      (l) => `<button type="button" class="layer-card ${state.layerFilter === l.layer ? 'active' : ''}" data-layer="${esc(l.layer)}">
        <div class="layer-card-top">
          <span>${esc(l.label)}</span>
          <span class="pill ${l.layer === 'multi_layer' ? 'pill-red' : 'pill-ink'}">${l.total_branches} 分支</span>
        </div>
        <div class="layer-card-metrics">
          <span>已测 ${l.evaluated_branches}</span>
          <span>复核掉分 <strong>${l.verified_drops}</strong></span>
          <span>Δ ${pp(l.avg_paired_drop)}</span>
          <span>保留 ${pct(l.avg_retention)}</span>
        </div>
      </button>`
    )
    .join('');

  strip.innerHTML = allCard + cards;
  strip.querySelectorAll('.layer-card').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.layer;
      state.layerFilter = state.layerFilter === target ? 'all' : target;
      renderLayerStrip();
      renderWorkbench();
    });
  });
}

function filterAndSortBranches() {
  const rows = state.snapshot.branches || [];
  const filtered = rows.filter((r) => {
    if (state.layerFilter !== 'all' && r.layer !== state.layerFilter) return false;
    if (state.subsetFilter !== 'all' && r.subset !== state.subsetFilter) return false;

    if (state.funnelFilter === 'single_layer' && !r.single_layer_valid) return false;
    if (state.funnelFilter === 'dual_accepted' && r.acceptance.status !== 'dual_passed') return false;
    if (state.funnelFilter === 'paired_clean' && r.paired_models <= 0) return false;
    if (state.funnelFilter === 'drop_k1' && r.dropping_models_k1 <= 0) return false;
    if (state.funnelFilter === 'drop_verified' && r.dropping_models_verified <= 0) return false;

    if (state.quadrantFilter === 'verified_drop' && r.dropping_models_verified <= 0) return false;
    else if (state.quadrantFilter === 'judge_volatile' && r.max_llm_judge_spread <= 0.15) return false;
    else if (!['all', 'verified_drop', 'judge_volatile'].includes(state.quadrantFilter) && r.quadrant !== state.quadrantFilter) {
      return false;
    }

    if (state.search) {
      const dims = (r.changed_dims || []).map((d) => `${d.name}=${d.after}`).join(' ');
      const hay = `${r.branch_id} ${r.alias || ''} ${r.task_id} ${r.task_title} ${dims}`.toLowerCase();
      if (!hay.includes(state.search)) return false;
    }
    return true;
  });

  const sorted = [...filtered];
  sorted.sort((a, b) => {
    if (state.sortBy === 'drop_asc') {
      return (a.avg_paired_drop ?? 99) - (b.avg_paired_drop ?? 99);
    }
    if (state.sortBy === 'retention_asc') {
      return (a.avg_retention ?? 99) - (b.avg_retention ?? 99);
    }
    if (state.sortBy === 'judge_spread_desc') {
      return (b.max_llm_judge_spread ?? 0) - (a.max_llm_judge_spread ?? 0);
    }
    if (state.sortBy === 'tokens_desc') {
      return (b.avg_tokens ?? -1) - (a.avg_tokens ?? -1);
    }
    if (state.sortBy === 'tools_desc') {
      return (b.avg_tool_calls ?? -1) - (a.avg_tool_calls ?? -1);
    }
    // 默认：复核掉分优先 + 配对模型多 + 降幅最大
    const rank = (x) => (x.dropping_models_verified > 0 ? 0 : x.dropping_models_k1 > 0 ? 1 : x.paired_models > 0 ? 2 : 3);
    if (rank(a) !== rank(b)) return rank(a) - rank(b);
    if (b.paired_models !== a.paired_models) return b.paired_models - a.paired_models;
    return (a.avg_paired_drop ?? 99) - (b.avg_paired_drop ?? 99);
  });

  const hasFilter =
    state.layerFilter !== 'all' ||
    state.funnelFilter !== 'all' ||
    state.quadrantFilter !== 'all' ||
    state.subsetFilter !== 'all' ||
    Boolean(state.search);
  document.getElementById('reset-filter-btn').classList.toggle('hidden', !hasFilter);

  return sorted;
}

function renderWorkbench() {
  const rows = filterAndSortBranches();
  renderMatrixTable(rows);
  renderWebTable(rows);
  renderTimelineTable();
}

function renderMatrixTable(rows) {
  const models = (state.snapshot.model_families || []).slice(0, 4);
  const thead = document.getElementById('matrix-thead');
  const tbody = document.getElementById('matrix-tbody');

  thead.innerHTML = `<tr>
    <th>分支 / 题目 / 改动维度 (${rows.length})</th>
    <th>改动环境层</th>
    <th>双测验收门禁</th>
    <th>交叉验证象限</th>
    ${models.map((m) => `<th>${esc(m)}<br/><small style="font-weight:500;">Base → 分支 (Δ / 保留率)</small></th>`).join('')}
    <th>平均 Token / 工具</th>
  </tr>`;

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="${5 + models.length}" class="empty-state">当前筛选条件下没有匹配的分支记录。</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((r) => {
      const qmeta = QUADRANT_META[r.quadrant] || { label: r.quadrant, cls: 'pill-ink', desc: '' };
      const ameta = ACCEPT_META[r.acceptance.status] || ACCEPT_META.unverified;
      const dimsText = (r.changed_dims || []).map((d) => `${d.name}: ${d.after}`).join(', ');
      const layerCls = !r.single_layer_valid ? 'pill-red' : r.layer === 'interaction' ? 'pill-accent' : r.layer === 'feedback' ? 'pill-amber' : 'pill-ink';

      const modelCols = models
        .map((mfam) => {
          const cell = r.models[mfam];
          if (!cell) return `<td class="model-cell"><span style="color:var(--subtle);">—</span></td>`;
          const d = cell.paired_drop;
          const dCls = d === null ? 'delta-flat' : d < -0.0001 ? 'delta-neg' : d > 0.05 ? 'delta-pos' : 'delta-flat';
          const dots = (cell.scores || [])
            .map((s) => {
              const cls = s >= 0.999 ? 'full' : s <= 0.001 ? 'zero' : 'part';
              return `<span class="t-dot ${cls}">${(s * 100).toFixed(0)}</span>`;
            })
            .join('');
          const hatBadge = cell.pass_hat_k ? `<span class="t-dot full" title="Pass^${state.minK} 达成">Pass^${state.minK}✓</span>` : '';
          const noisyNote = cell.noisy_count > 0 ? ` · <span style="color:var(--red);">剥离噪声 ${cell.noisy_count}</span>` : '';
          return `<td class="model-cell">
            <div class="score-pair">
              <span style="color:var(--muted);font-weight:500;">${pct(cell.base_mean)} →</span>
              <span>${pct(cell.mean_score)}</span>
              ${d !== null ? `<span class="delta-tag ${dCls}">${pp(d)}</span>` : ''}
            </div>
            <div class="trial-dots">${dots}${hatBadge}</div>
            <div class="cell-meta">
              保留 ${pct(cell.retention)} · k=${cell.k}${noisyNote}
            </div>
          </td>`;
        })
        .join('');

      const spreadWarn =
        r.max_llm_judge_spread > 0.15
          ? `<div style="margin-top:4px;"><span class="pill pill-amber">Judge波动 ${(r.max_llm_judge_spread * 100).toFixed(0)}pp</span></div>`
          : '';

      return `<tr class="clickable-row" data-branch="${esc(r.branch_id)}">
        <td class="branch-title-cell">
          <div class="branch-id-line">
            ${r.alias ? `<span class="alias-tag">${esc(r.alias)}</span>` : ''}
            <span>${esc(r.branch_id)}</span>
          </div>
          <div class="task-subline">
            ${r.subset ? `[${esc(r.subset)}] ` : ''}${esc(r.task_title)} · 兼容等级 <strong>${esc(r.grading_compatibility)}</strong>
          </div>
          ${dimsText ? `<div class="dim-change-line">${esc(dimsText)}</div>` : ''}
        </td>
        <td><span class="pill ${layerCls}">${esc(r.layer_label)}</span></td>
        <td>
          <span class="pill ${ameta.cls}">${esc(ameta.label)}</span>
          <div class="cell-meta">
            正例:${r.acceptance.positive_ok === true ? '✓' : r.acceptance.positive_ok === false ? '✗' : '—'}
            反例:${r.acceptance.negative_ok === true ? '✓' : r.acceptance.negative_ok === false ? '✗' : '—'}
            隔离:${r.acceptance.isolation_ok === true ? '✓' : '—'}
          </div>
        </td>
        <td>
          <span class="pill ${qmeta.cls}" title="${esc(qmeta.desc)}">${esc(qmeta.label)}</span>
          ${spreadWarn}
        </td>
        ${modelCols}
        <td>
          <div style="font-weight:650;">${fmtTokens(r.avg_tokens)} tok</div>
          <div class="cell-meta">${r.avg_tool_calls ?? '—'} 次工具调用</div>
        </td>
      </tr>`;
    })
    .join('');

  tbody.querySelectorAll('tr[data-branch]').forEach((tr) => {
    tr.addEventListener('click', () => openBranchModal(tr.dataset.branch));
  });
}

function renderMeterCell(rate) {
  if (typeof rate !== 'number' || !Number.isFinite(rate)) {
    return `<td class="layer-meter"><span style="color:var(--subtle);">无此层检查项</span></td>`;
  }
  const color = rate >= 0.85 ? '#1d7452' : rate >= 0.5 ? '#d97706' : '#b42d3b';
  return `<td class="layer-meter">
    <div class="meter-head"><span>${pct(rate)}</span></div>
    <div class="meter-bar"><div class="meter-fill" style="width:${(rate * 100).toFixed(1)}%;background:${color};"></div></div>
  </td>`;
}

function renderWebTable(filteredRows) {
  const webRows = filteredRows.filter((r) => Object.keys(r.web_layers || {}).length > 0);
  document.getElementById('web-count-badge').textContent = String(webRows.length);
  const tbody = document.getElementById('web-tbody');
  if (!webRows.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="empty-state">当前评测或筛选范围内没有包含 Web Playwright 分层取证 (eval-report.json) 的分支。</td></tr>`;
    return;
  }

  tbody.innerHTML = webRows
    .map((r) => {
      const wl = r.web_layers || {};
      const jm = r.judge_means || {};
      const spreadCls = r.max_llm_judge_spread > 0.15 ? 'pill-amber' : 'pill-green';
      return `<tr class="clickable-row" data-branch="${esc(r.branch_id)}">
        <td class="branch-title-cell">
          <div class="branch-id-line">
            ${r.alias ? `<span class="alias-tag">${esc(r.alias)}</span>` : ''}
            <span>${esc(r.branch_id)}</span>
          </div>
          <div class="task-subline">${esc(r.task_title)}</div>
        </td>
        <td><span class="pill pill-ink">${esc(r.layer_label)}</span></td>
        ${renderMeterCell(wl.time_and_state)}
        ${renderMeterCell(wl.dynamic_matrix)}
        ${renderMeterCell(wl.interaction_output)}
        ${renderMeterCell(wl.visual_responsive)}
        <td><strong>${pct(jm.rule)}</strong></td>
        <td><strong>${pct(jm.llm)}</strong>${jm.vlm !== undefined ? `<div class="cell-meta">VLM ${pct(jm.vlm)}</div>` : ''}</td>
        <td><span class="pill ${spreadCls}">${(r.max_llm_judge_spread * 100).toFixed(1)}pp</span></td>
      </tr>`;
    })
    .join('');

  tbody.querySelectorAll('tr[data-branch]').forEach((tr) => {
    tr.addEventListener('click', () => openBranchModal(tr.dataset.branch));
  });
}

function renderTimelineTable() {
  const exps = state.snapshot.experiments || [];
  document.getElementById('exp-count-badge').textContent = String(exps.length);
  const tbody = document.getElementById('timeline-tbody');
  if (!exps.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="empty-state">当前评测 output/ 下暂无试次批次记录。</td></tr>`;
    return;
  }

  tbody.innerHTML = exps
    .map((ex) => {
      const isCur = state.experiment === ex.experiment;
      return `<tr>
        <td><code>${esc(ex.experiment)}</code></td>
        <td>${ex.is_replay ? '<span class="pill pill-purple">Replay 离线重评</span>' : '<span class="pill pill-ink">原生执行批次</span>'}</td>
        <td>${esc(ex.models.join(', '))}</td>
        <td><strong>${ex.clean_trials}</strong> / ${ex.total_trials}</td>
        <td>${ex.noisy_trials > 0 ? `<span class="pill pill-red">${ex.noisy_trials} 条已剥离</span>` : '<span class="pill pill-green">0 噪声</span>'}</td>
        <td><strong>${pct(ex.mean_score)}</strong></td>
        <td>${fmtTokens(ex.total_tokens)}</td>
        <td>${fmtUsd(ex.cost_usd)}</td>
        <td style="color:var(--muted);">${esc(ex.latest_at ? ex.latest_at.replace('T', ' ') : '—')}</td>
        <td>
          <button type="button" class="btn-link" data-scope-exp="${esc(isCur ? '' : ex.experiment)}">
            ${isCur ? '退出限定 (回全量)' : '限定此批次 →'}
          </button>
        </td>
      </tr>`;
    })
    .join('');

  tbody.querySelectorAll('[data-scope-exp]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      state.experiment = btn.dataset.scopeExp;
      document.getElementById('experiment-select').value = state.experiment;
      switchTab('matrix');
      await loadEvolution();
    });
  });
}

async function openBranchModal(branchId) {
  const dialog = document.getElementById('branch-modal');
  const titleWrap = document.getElementById('modal-title-wrap');
  const body = document.getElementById('modal-body');

  titleWrap.innerHTML = `<h2>正在加载分支取证详情…</h2><p class="card-sub"><code>${esc(branchId)}</code></p>`;
  body.innerHTML = `<div class="empty-state">读取正反例验收报告与逐试次指标中…</div>`;
  if (!dialog.open) dialog.showModal();

  try {
    const params = new URLSearchParams({
      benchmark: state.benchmark,
      branch_id: branchId,
      min_k: String(state.minK),
    });
    const detail = await fetchJson(`/api/branch?${params.toString()}`);
    const b = detail.branch;
    const acc = detail.acceptance_detail;
    const qmeta = QUADRANT_META[b.quadrant] || { label: b.quadrant, cls: 'pill-ink' };

    titleWrap.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        ${b.alias ? `<span class="alias-tag">${esc(b.alias)}</span>` : ''}
        <h2>${esc(b.branch_id)}</h2>
        <span class="pill pill-ink">改动层：${esc(b.layer_label)}</span>
        <span class="pill ${qmeta.cls}">${esc(qmeta.label)}</span>
      </div>
      <p class="card-sub">所属原题：<code>${esc(b.task_id)}</code> · ${esc(b.task_title)} · 评分兼容等级 <strong>${esc(b.grading_compatibility)}</strong> (${b.comparable_to_parent ? '可直接与父基线比总分' : '扩展判分项，按共有检查ID与新增检查拆分对照'})</p>
    `;

    const dimsHtml = (b.changed_dims || []).length
      ? b.changed_dims
          .map(
            (d) => `<div class="check-row">
              <span><code>${esc(d.name)}</code> <small class="pill pill-ink">${esc(d.layer)}</small></span>
              <span><code>${esc(JSON.stringify(d.before))}</code> → <strong><code>${esc(JSON.stringify(d.after))}</code></strong></span>
            </div>`
          )
          .join('')
      : `<div class="card-sub">未记录相对原题的参数差异。</div>`;

    const accChecksHtml = (acc.checks || []).length
      ? acc.checks
          .map((c) => {
            const ktag =
              c.kind === 'positive'
                ? '<span class="pill pill-green">正例 Oracle</span>'
                : c.kind === 'negative'
                ? '<span class="pill pill-accent">反例 Start/Edge</span>'
                : '<span class="pill pill-ink">隔离与确定性</span>';
            return `<div class="check-row">
              <div>${ktag} <code>${esc(c.name)}</code><div style="font-size:11px;color:var(--muted);">${esc(c.detail)}</div></div>
              <span class="pill ${c.passed ? 'pill-green' : 'pill-red'}">${c.skipped ? '跳过' : c.passed ? '通过' : '失败'}</span>
            </div>`;
          })
          .join('')
      : `<div class="card-sub">尚未生成 acceptance.json 验收记录。</div>`;

    const modelBlocks = Object.entries(b.models || {})
      .map(([mfam, cell]) => {
        const commonInfo =
          cell.common_retention !== null || cell.added_pass_rate !== null
            ? ` · 共有检查保留率 <strong>${pct(cell.common_retention)}</strong> · 新增检查通过率 <strong>${pct(cell.added_pass_rate)}</strong>`
            : '';
        const trialsRows = (cell.trials || [])
          .map(
            (t, idx) => `<tr>
              <td>#${idx + 1}</td>
              <td><code>${esc(t.exp_group)}</code>${t.is_replay ? ' <span class="pill pill-purple">Replay</span>' : ''}</td>
              <td><code>${esc(t.raw_model)}</code><div class="cell-meta">${esc(t.harness)}</div></td>
              <td><strong>${pct(t.reward)}</strong>${t.tests_total ? `<div class="cell-meta">${t.tests_passed}/${t.tests_total} 项</div>` : ''}</td>
              <td>
                ${t.is_clean ? '<span class="pill pill-green">无噪有效</span>' : t.hard_noise.map((n) => `<span class="pill pill-red">${esc(n)}</span>`).join(' ')}
                ${(t.soft_warnings || []).map((w) => `<span class="pill pill-amber">${esc(w)}</span>`).join(' ')}
              </td>
              <td>${fmtTokens(t.total_tokens)}<div class="cell-meta">入:${fmtTokens(t.uncached_input_tokens)} 缓:${fmtTokens(t.cache_read_tokens)} 出:${fmtTokens(t.output_tokens)}</div></td>
              <td>${fmtUsd(t.cost_usd)}</td>
              <td>${t.tool_calls} 次 / ${t.steps} 步</td>
              <td>${t.elapsed_sec !== null ? `${t.elapsed_sec}s` : '—'}</td>
            </tr>`
          )
          .join('');

        return `<div class="sub-card">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
            <h3>模型族：${esc(mfam)}（无噪试次 k=${cell.k}，剥离硬噪声 ${cell.noisy_count}）</h3>
            <div>
              Base <strong>${pct(cell.base_mean)}</strong> → 分支 <strong>${pct(cell.mean_score)}</strong>
              · Δ <strong>${pp(cell.paired_drop)}</strong>
              · 总分保留率 <strong>${pct(cell.retention)}</strong>${commonInfo}
              · Pass^${state.minK} <strong>${cell.pass_hat_k ? '达成' : '未达成'}</strong>
            </div>
          </div>
          <div class="table-scroll" style="max-height:260px;">
            <table class="data-table">
              <thead>
                <tr>
                  <th>轮次</th>
                  <th>所属批次</th>
                  <th>实际模型渠道 / 框架</th>
                  <th>得分 (细项)</th>
                  <th>噪声与门禁诊断</th>
                  <th>正交 Token 拆解</th>
                  <th>成本</th>
                  <th>工具 / 步数</th>
                  <th>耗时</th>
                </tr>
              </thead>
              <tbody>${trialsRows}</tbody>
            </table>
          </div>
        </div>`;
      })
      .join('');

    body.innerHTML = `
      <div class="detail-grid-2">
        <div class="sub-card">
          <h3>单分支环境参数修改清单</h3>
          ${dimsHtml}
        </div>
        <div class="sub-card">
          <h3>正反例双测验收明细 (${esc(acc.method || '未记录')})</h3>
          ${accChecksHtml}
        </div>
      </div>
      ${modelBlocks || '<div class="empty-state">该分支暂无已采集的模型试次记录。</div>'}
    `;
  } catch (err) {
    body.innerHTML = `<div class="empty-state" style="color:var(--red);">加载失败：${esc(err.message)}</div>`;
  }
}

init();
