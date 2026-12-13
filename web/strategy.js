/* Strategy: live re-labelling, label scorecards, event study, indicator profile, feature explorer, scatter. */
const THRESHOLDS = [
  ["window", "entry lookback (s)", 1, "sel", [5, 15, 30, 60, 120, 300]],
  ["snipe_age", "snipe age ≤ (s)", 1],
  ["near_high", "at-high ≥ × high", 0.01],
  ["breakout_change", "breakout Δ ≥", 0.01],
  ["momentum_change", "momentum Δ ≥", 0.01],
  ["dip_depth", "dip depth ≥", 0.01],
  ["bounce_min", "bounce ≥", 0.01],
  ["take_profit", "take profit ≥", 0.01],
  ["stop_loss", "stop loss ≥", 0.01],
  ["trail_from_peak", "trail from peak ≥", 0.01],
  ["pressure_window", "pressure window (s)", 1, "sel", [5, 15, 30, 60]],
  ["pressure_ratio", "pressure ratio ≥", 0.1],
];

const FEATURES = [
  ["chg_5", "Δ price 5s", "pct"], ["chg_15", "Δ price 15s", "pct"], ["chg_30", "Δ price 30s", "pct"], ["chg_60", "Δ price 60s", "pct"],
  ["chg_120", "Δ price 120s", "pct"], ["chg_300", "Δ price 300s", "pct"],
  ["dd_hi_15", "vs 15s high", "pct"], ["dd_hi_60", "vs 60s high", "pct"], ["dd_hi_300", "vs 300s high", "pct"],
  ["depth_60", "dip depth 60s", "pct"], ["rebound_15", "rebound 15s", "pct"], ["rebound_60", "rebound 60s", "pct"], ["runup_60", "run-up 60s", "pct"],
  ["range_pos_60", "position in 60s range", "num"], ["dd_ath", "vs ATH", "pct"],
  ["buy_sol_5", "buy SOL 5s", "num"], ["sell_sol_5", "sell SOL 5s", "num"], ["net_sol_15", "net SOL 15s", "num"], ["net_sol_60", "net SOL 60s", "num"],
  ["buy_ratio_5", "buy share 5s", "num"], ["buy_ratio_15", "buy share 15s", "num"], ["buy_ratio_60", "buy share 60s", "num"],
  ["tps_5", "trades/s 5s", "num"], ["tps_15", "trades/s 15s", "num"], ["tps_60", "trades/s 60s", "num"],
  ["uniq_buyers_15", "unique buyers 15s", "num"], ["uniq_buyers_60", "unique buyers 60s", "num"],
  ["prev_sol", "trigger trade SOL", "num"], ["prev_slot_gap", "slots since trigger", "num"], ["prev_streak", "streak before (+buys/−sells)", "num"],
  ["max_buy_5", "largest buy 5s", "num"], ["max_sell_5", "largest sell 5s", "num"],
  ["age_s", "token age (s)", "num"], ["mcap_usd", "market cap $", "num"], ["sol", "trade size SOL", "num"],
  ["f_chg_5", "+5s after", "pct"], ["f_chg_30", "+30s after", "pct"], ["f_max_60", "max gain 60s after", "pct"], ["f_min_60", "max loss 60s after", "pct"],
  ["pnl_at_sell", "PnL at sell", "pct"], ["peak_gain", "peak gain before sell", "pct"], ["dd_from_peak", "from peak at sell", "pct"], ["since_entry_s", "seconds since entry", "num"],
];
const featFmt = (k) => ((FEATURES.find((f) => f[0] === k) || [])[2] === "pct" ? (v) => fmtPct(v) : fmtShort);

route("strategy", async (view) => {
  const [trades, positions, paths] = await Promise.all([api("/api/trades"), api("/api/positions"), api("/api/paths")]);
  const L = App.labels;
  const posBy = Object.fromEntries(positions.map((p) => [p.id, p]));
  const entries = trades.filter((t) => t.side === "buy" && t.entry_label && !t.scale_in);
  const firstSell = {};
  trades.forEach((t) => { if (t.side === "sell" && t.position_id != null && t.since_entry_s != null && !firstSell[t.position_id]) firstSell[t.position_id] = t; });
  const exits = Object.values(firstSell);
  const outcome = (t) => { const p = posBy[t.position_id]; return p && p.pnl_sol != null ? (p.pnl_sol > 0 ? "win" : "loss") : null; };

  view.innerHTML = `
    <div class="card"><h3>Label rules</h3>
      <div class="desc">Change a threshold and every chart on this page re-labels instantly. Server defaults come from <span class="mono">config.yaml → labels</span>.</div>
      <div class="thresholds" id="thr"></div>
      <div class="controls"><button id="thr-reset">reset to defaults</button><span class="muted small" id="thr-json"></span></div>
    </div>
    <h2>Label scorecards</h2>
    <div class="grid g2"><div class="card"><h3>Entries</h3><div id="sc-entry"></div></div><div class="card"><h3>Exit triggers</h3><div id="sc-exit"></div></div></div>
    <h2>Event study — what the market did around the trade</h2>
    <div class="card">
      <div class="controls">
        <label>around <select id="ev-kind"><option value="entry">entries (first buy)</option><option value="exit">exit triggers (first sell)</option></select></label>
        <label>split by <select id="ev-group"><option value="all">all (median + IQR band)</option><option value="label">label (top 4)</option><option value="outcome">win vs loss</option></select></label>
        <span class="muted small" id="ev-n"></span>
      </div>
      <div class="desc">Price relative to the last price before the trade, sampled every 5s. Shape left of the line = what it buys/sells into: falling = dip, falling then rising = dip+bounce, rising to highs = breakout/momentum.</div>
      <div class="chart-legend" id="ev-legend"></div>
      <div id="ev-price"></div>
      <h3 style="margin-top:12px">Others' flow per 5s (mean SOL) — buys up, sells down</h3>
      <div id="ev-flow"></div>
    </div>
    <h2>Indicator profile (medians)</h2>
    <div class="card"><div class="desc">The typical market state at the moment it acts. Compare wins with losses to see which conditions it actually profits from.</div><div id="profile"></div></div>
    <h2>Feature explorer</h2>
    <div class="grid g2">
      <div class="card">
        <div class="controls"><label>feature <select id="fx-f">${FEATURES.map((f) => `<option value="${f[0]}" ${f[0] === "chg_60" ? "selected" : ""}>${f[1]}</option>`).join("")}</select></label>
        <label>at <select id="fx-k"><option value="entry">entries</option><option value="exit">exit triggers</option></select></label></div>
        <div class="chart-legend"><span><span class="sw" style="background:var(--s1)"></span>win</span><span><span class="sw" style="background:var(--s2)"></span>loss</span></div>
        <div id="fx"></div><div id="fx-q"></div>
      </div>
      <div class="card">
        <div class="controls"><label>x <select id="sx-x">${FEATURES.map((f) => `<option value="${f[0]}" ${f[0] === "chg_60" ? "selected" : ""}>${f[1]}</option>`).join("")}</select></label>
        <label>y <select id="sx-y">${FEATURES.map((f) => `<option value="${f[0]}" ${f[0] === "rebound_15" ? "selected" : ""}>${f[1]}</option>`).join("")}</select></label>
        <label>at <select id="sx-k"><option value="entry">entries</option><option value="exit">exit triggers</option></select></label></div>
        <div class="chart-legend"><span><span class="sw" style="background:var(--s1)"></span>win</span><span><span class="sw" style="background:var(--s2)"></span>loss</span><span class="muted">click a dot to open it · axes clipped to p1–p99</span></div>
        <div id="sx"></div>
      </div>
    </div>`;

  // ---- threshold editor
  const thr = $("#thr");
  thr.innerHTML = THRESHOLDS.map(([k, label, stepv, kind, opts]) => kind === "sel"
    ? `<label>${label}<select data-k="${k}">${opts.map((o) => `<option ${+L[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select></label>`
    : `<label>${label}<input type="number" data-k="${k}" step="${stepv}" value="${L[k]}"></label>`).join("");
  thr.querySelectorAll("[data-k]").forEach((i) => i.addEventListener("input", () => { L[i.dataset.k] = +i.value; relabel(); }));
  $("#thr-reset").addEventListener("click", async () => { const s = await api("/api/summary"); Object.assign(L, s.labels); render(); });

  function relabel() {
    entries.forEach((t) => (t._lab = entryLabel(t, L)));
    exits.forEach((t) => (t._lab = exitLabel(t, L)));
    $("#thr-json").textContent = "labels: " + JSON.stringify(L);
    scorecards(); eventStudy(); profile();
  }

  function scorecards() {
    const table = (rows, order) => {
      const total = rows.length || 1;
      return `<table><thead><tr><th class="l">label</th><th>n</th><th>share</th><th>win rate</th><th>PnL SOL</th><th>median PnL</th><th>median hold</th><th>+30s after</th></tr></thead><tbody>${order.map((l) => {
        const g = rows.filter((t) => t._lab === l);
        const ps = g.map((t) => posBy[t.position_id]).filter((p) => p && p.pnl_sol != null);
        const wr = ps.length ? ps.filter((p) => p.pnl_sol > 0).length / ps.length : null;
        const pnl = ps.reduce((a, p) => a + p.pnl_sol, 0);
        return `<tr title="${esc(LABEL_HELP[l])}"><td class="l"><span class="sw" style="background:${lc(l)}"></span>${l}</td><td>${g.length}</td><td>${((g.length / total) * 100).toFixed(0)}%</td>
          <td>${wr == null ? "–" : (wr * 100).toFixed(0) + "%"}</td><td class="${signCls(pnl)}">${fmtShort(pnl)}</td>
          <td>${fmtPct(median(ps.map((p) => p.pnl_pct)))}</td><td>${fmtDur(median(ps.map((p) => p.hold_s)))}</td><td>${fmtPct(median(g.map((t) => t.f_chg_30)))}</td></tr>`;
      }).join("")}</tbody></table>`;
    };
    $("#sc-entry").innerHTML = table(entries, ENTRY_LABELS);
    $("#sc-exit").innerHTML = table(exits, EXIT_LABELS);
  }

  // ---- event study
  const byId = Object.fromEntries(trades.map((t) => [t.id, t]));
  const xs = []; for (let o = -paths.span; o <= paths.span; o += paths.step) xs.push(o);
  const fx = xs.slice(0, -1);
  function eventStudy() {
    const kind = $("#ev-kind").value, grp = $("#ev-group").value;
    const rows = paths.rows.filter((r) => r.kind === kind).map((r) => ({ ...r, lab: byId[r.id]?._lab || r.label, out: r.win == null ? null : r.win ? "win" : "loss" }));
    let groups;
    if (grp === "all") groups = [{ name: kind === "entry" ? "all entries" : "all exits", color: css("--s1"), rows }];
    else if (grp === "outcome") groups = [{ name: "win", color: css("--s1"), rows: rows.filter((r) => r.out === "win") }, { name: "loss", color: css("--s2"), rows: rows.filter((r) => r.out === "loss") }];
    else {
      const counts = {}; rows.forEach((r) => (counts[r.lab] = (counts[r.lab] || 0) + 1));
      groups = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 4).map(([l]) => ({ name: l, color: lc(l), rows: rows.filter((r) => r.lab === l) }));
    }
    const series = groups.map((g) => ({
      name: `${g.name} (${g.rows.length})`, color: g.color,
      med: xs.map((_, i) => median(g.rows.map((r) => r.px[i]))),
      lo: xs.map((_, i) => quantile(g.rows.map((r) => r.px[i]), 0.25)),
      hi: xs.map((_, i) => quantile(g.rows.map((r) => r.px[i]), 0.75)),
    }));
    $("#ev-n").textContent = `${rows.length} ${kind === "entry" ? "entries" : "exits"}`;
    $("#ev-legend").innerHTML = series.map((s) => `<span><span class="sw" style="background:${s.color}"></span>${esc(s.name)}</span>`).join("");
    Charts.bands($("#ev-price"), xs, series, { noBand: grp !== "all", zeroLabel: kind });
    const base = groups[0]?.rows || [];
    const mean = (arr) => { const v = arr.filter((x) => x != null); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : 0; };
    Charts.flow($("#ev-flow"), fx, fx.map((_, i) => mean(base.map((r) => r.buy[i]))), fx.map((_, i) => mean(base.map((r) => r.sell[i]))),
      { counts: fx.map((_, i) => mean(base.map((r) => r.n[i]))) });
  }
  $("#ev-kind").addEventListener("change", eventStudy);
  $("#ev-group").addEventListener("change", eventStudy);

  // ---- indicator profile
  function profile() {
    const keys = ["chg_5", "chg_15", "chg_60", "chg_300", "dd_hi_60", "depth_60", "rebound_15", "rebound_60", "range_pos_60", "dd_ath",
      "buy_ratio_5", "buy_ratio_15", "net_sol_15", "tps_15", "uniq_buyers_15", "prev_sol", "prev_slot_gap", "max_buy_5", "max_sell_5", "age_s", "mcap_usd", "sol", "f_chg_30", "f_max_60"];
    const groups = [["entries", entries], ["entry wins", entries.filter((t) => outcome(t) === "win")], ["entry losses", entries.filter((t) => outcome(t) === "loss")],
      ["exit triggers", exits], ["exit wins", exits.filter((t) => outcome(t) === "win")], ["exit losses", exits.filter((t) => outcome(t) === "loss")]];
    $("#profile").innerHTML = `<div class="tablewrap"><table><thead><tr><th class="l">indicator</th>${groups.map(([n, g]) => `<th>${n} (${g.length})</th>`).join("")}</tr></thead><tbody>
      ${keys.map((k) => { const f = featFmt(k); const name = (FEATURES.find((x) => x[0] === k) || [k, k])[1];
        return `<tr><td class="l">${name} <span class="muted mono small">${k}</span></td>${groups.map(([, g]) => `<td>${f(median(g.map((t) => t[k])))}</td>`).join("")}</tr>`; }).join("")}
    </tbody></table></div>`;
  }

  // ---- feature explorer
  function explorer() {
    const k = $("#fx-f").value, rows = $("#fx-k").value === "entry" ? entries : exits;
    const w = rows.filter((t) => outcome(t) === "win").map((t) => t[k]), l = rows.filter((t) => outcome(t) === "loss").map((t) => t[k]);
    const allv = [...w, ...l].filter((v) => v != null && isFinite(v));
    const f = featFmt(k);
    if (!allv.length) { $("#fx").innerHTML = '<span class="muted">no data</span>'; $("#fx-q").innerHTML = ""; return; }
    const lo = quantile(allv, 0.02), hi = quantile(allv, 0.98);
    const nb = 16, edges = [];
    for (let i = 0; i <= nb; i++) edges.push(lo + ((hi - lo) * i) / nb);
    edges[0] = -Infinity; edges[nb] = Infinity;
    const labels = edges.slice(0, -1).map((e, i) => f(i === 0 ? lo : e));
    Charts.grouped($("#fx"), labels, [{ name: "win", color: css("--s1"), counts: binCounts(w, edges) }, { name: "loss", color: css("--s2"), counts: binCounts(l, edges) }]);
    const qs = [0.1, 0.25, 0.5, 0.75, 0.9];
    $("#fx-q").innerHTML = `<table style="margin-top:8px"><thead><tr><th class="l">group</th>${qs.map((q) => `<th>p${q * 100}</th>`).join("")}</tr></thead><tbody>
      ${[["win", w], ["loss", l], ["all", rows.map((t) => t[k])]].map(([n, v]) => `<tr><td class="l">${n} (${v.filter((x) => x != null).length})</td>${qs.map((q) => `<td>${f(quantile(v, q))}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  }
  ["#fx-f", "#fx-k"].forEach((s) => $(s).addEventListener("change", explorer));

  function scatterView() {
    const x = $("#sx-x").value, y = $("#sx-y").value, rows = $("#sx-k").value === "entry" ? entries : exits;
    const fxf = featFmt(x), fyf = featFmt(y);
    Charts.scatter($("#sx"), rows.filter((t) => outcome(t)).map((t) => ({
      x: t[x], y: t[y], color: outcome(t) === "win" ? css("--s1") : css("--s2"),
      tip: `<b>${esc(t.symbol)}</b> ${fmtTime(t.ts)}<br>${x}: <b>${fxf(t[x])}</b><br>${y}: <b>${fyf(t[y])}</b><br>position PnL: <b>${fmtPct(posBy[t.position_id]?.pnl_pct)}</b>`,
      onClick: () => (location.hash = `#/token/${t.mint}?t=${t.id}`),
    })), { xfmt: fxf, yfmt: fyf, xLabel: x, yLabel: y });
  }
  ["#sx-x", "#sx-y", "#sx-k"].forEach((s) => $(s).addEventListener("change", scatterView));

  relabel(); explorer(); scatterView();
});
