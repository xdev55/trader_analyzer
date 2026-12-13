/* Router, shared data cache, Overview / Tokens / Trades views. */
const { fmtShort, fmtPct, css } = window.Charts;
const App = { cache: {}, labels: null };

async function getJSON(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
}
/** Cached GET for data that only changes when the analysis is re-run. */
async function api(path) {
  if (!App.cache[path]) App.cache[path] = getJSON(path).catch((e) => { delete App.cache[path]; throw e; });
  return App.cache[path];
}
const qs = (o) => Object.entries(o).filter(([, v]) => v !== "" && v != null).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
function debounce(fn, ms = 250) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const short = (a) => (a ? a.slice(0, 4) + "…" + a.slice(-4) : "");
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toISOString().replace("T", " ").slice(0, 19) : "–");
const fmtClock = (ts) => (ts ? new Date(ts * 1000).toISOString().slice(11, 19) : "–");
function fmtDur(s) {
  if (s == null || !isFinite(s)) return "–";
  if (s < 60) return Math.round(s) + "s";
  if (s < 3600) return (s / 60).toFixed(s < 600 ? 1 : 0) + "m";
  if (s < 86400) return (s / 3600).toFixed(1) + "h";
  return (s / 86400).toFixed(1) + "d";
}
const signCls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
function quantile(arr, q) {
  const s = arr.filter((v) => v != null && isFinite(v)).sort((a, b) => a - b);
  if (!s.length) return null;
  const p = (s.length - 1) * q, lo = Math.floor(p), hi = Math.ceil(p);
  return s[lo] + (s[hi] - s[lo]) * (p - lo);
}
const median = (a) => quantile(a, 0.5);

/* ---------------- labels (mirror of tradescope/analyze.py) ---------------- */
const ENTRY_LABELS = ["snipe", "breakout", "momentum", "dip", "dip_bounce", "bounce", "flat"];
const EXIT_LABELS = ["take_profit", "trailing", "stop_loss", "sell_pressure", "into_strength", "time"];
const LABEL_HELP = {
  snipe: "token younger than snipe_age at entry",
  breakout: "price at the lookback high and up ≥ breakout_change over the window",
  momentum: "price at the lookback high and up ≥ momentum_change",
  dip: "price fell ≥ dip_depth from the window high and has not rebounded",
  dip_bounce: "fell ≥ dip_depth from the high, then rebounded ≥ bounce_min before the buy",
  bounce: "rebounded ≥ bounce_min off the low after the high, without a deep dip",
  flat: "none of the above (ranging)",
  take_profit: "sold at ≥ take_profit gain while near the post-entry peak",
  trailing: "sold after giving back ≥ trail_from_peak from the post-entry peak",
  stop_loss: "sold at ≤ −stop_loss",
  sell_pressure: "others' sells ≥ pressure_ratio × buys in the last pressure_window seconds",
  into_strength: "others' buys ≥ pressure_ratio × sells: sold into buyers",
  time: "none of the above",
};
function entryLabel(f, L) {
  const w = L.window;
  if (f.age_s != null && f.age_s <= L.snipe_age) return "snipe";
  // hi_ratio_W = last price before the trade / W-second high (computed on the server)
  const hr = f["hi_ratio_" + w], chg = f["chg_" + w] || 0, depth = f["depth_" + w] || 0, reb = f["rebound_" + w] || 0;
  if (hr != null && hr >= L.near_high) {
    if (chg >= L.breakout_change) return "breakout";
    if (chg >= L.momentum_change) return "momentum";
  }
  if (depth <= -L.dip_depth) return reb >= L.bounce_min ? "dip_bounce" : "dip";
  if (reb >= L.bounce_min) return "bounce";
  return "flat";
}
function exitLabel(f, L) {
  const pw = L.pressure_window, bs = f["buy_sol_" + pw] || 0, ss = f["sell_sol_" + pw] || 0;
  if (f.pnl_at_sell != null && f.pnl_at_sell <= -L.stop_loss) return "stop_loss";
  if (f.dd_from_peak != null && f.dd_from_peak <= -L.trail_from_peak && (f.peak_gain || 0) >= L.trail_from_peak) return "trailing";
  if (f.pnl_at_sell != null && f.pnl_at_sell >= L.take_profit) return "take_profit";
  if (ss > 0 && ss >= L.pressure_ratio * bs) return "sell_pressure";
  if (bs > 0 && bs >= L.pressure_ratio * ss) return "into_strength";
  return "time";
}
const LABEL_COLORS = {};
[...ENTRY_LABELS].forEach((l, i) => (LABEL_COLORS[l] = `var(--s${i + 1})`));
[...EXIT_LABELS].forEach((l, i) => (LABEL_COLORS[l] = `var(--s${i + 1})`));
const lc = (l) => css(LABEL_COLORS[l]?.slice(4, -1) || "--s8");

/* ---------------- router ---------------- */
const routes = {};
function route(name, fn) { routes[name] = fn; }
async function render() {
  const hash = location.hash.slice(2) || "overview";
  const [path, query] = hash.split("?");
  const parts = path.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === parts[0] || (parts[0] === "token" && a.dataset.nav === "tokens")));
  const view = $("#view");
  if (App.cleanup) { try { App.cleanup(); } catch (_) {} App.cleanup = null; }
  view.innerHTML = '<div class="loading">Loading…</div>';
  try {
    const fn = routes[parts[0]] || routes.overview;
    await fn(view, parts.slice(1), new URLSearchParams(query || ""));
  } catch (e) {
    view.innerHTML = `<div class="card">Error: ${esc(e.message)}<br><span class="muted">Has the pipeline run? <span class="mono">python -m tradescope run</span></span></div>`;
    console.error(e);
  }
}
addEventListener("hashchange", render);

async function boot() {
  const s = await api("/api/summary");
  App.labels = Object.assign({}, s.labels);
  App.summary = s.summary;
  $("#wallet").textContent = s.summary.wallet || "";
  const w = s.summary.window || {};
  if (w.start) $("#window").textContent = `${fmtTime(w.start)} → ${fmtTime(w.end)} UTC${w.sample ? " (sample)" : ""}`;
  render();
}

/* ---------------- shared bits ---------------- */
function kpi(label, value, sub) { return `<div class="kpi"><div class="l">${label}</div><div class="v">${value}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`; }

function binCounts(values, edges) {
  const counts = new Array(edges.length - 1).fill(0);
  values.forEach((v) => {
    if (v == null || !isFinite(v)) return;
    for (let i = 0; i < edges.length - 1; i++) if (v >= edges[i] && (v < edges[i + 1] || i === edges.length - 2)) { counts[i]++; break; }
  });
  return counts;
}
const HOLD_EDGES = [0, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1800, 3600, 1e12];
const HOLD_LABELS = ["<2s", "2-5s", "5-10s", "10-20s", "20-30s", "30-60s", "1-2m", "2-5m", "5-10m", "10-30m", "30-60m", ">1h"];
const PNL_EDGES = [-1, -0.5, -0.3, -0.2, -0.1, -0.05, 0, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 1e9];
const PNL_LABELS = ["<-50%", "-50…-30", "-30…-20", "-20…-10", "-10…-5", "-5…0", "0…5", "5…10", "10…20", "20…30", "30…50", "50…100", ">100%"];
function logEdges(lo, hi, perDecade = 2) {
  const out = [0]; let v = lo;
  while (v < hi) { out.push(v); v *= Math.pow(10, 1 / perDecade); }
  out.push(1e15); return out;
}
const edgeLabels = (edges, f = fmtShort) => edges.slice(0, -1).map((e, i) => (i === edges.length - 2 ? `>${f(e)}` : `${f(e)}`));

/* ---------------- Overview (aggregated on the server) ---------------- */
const AGE_LABELS = ["<5s", "5-10s", "10-20s", "20-30s", "30-60s", "1-2m", "2-5m", "5-10m", "10-30m", "30-60m", "1-6h", "6-24h", ">1d"];
const EFF_LABELS = ["<-1", "-1…-.5", "-.5…0", "0….25", ".25….5", ".5….75", ".75….9", ".9…1"];
const COUNT_LABELS = ["1", "2", "3", "4", "5", "6-7", "8-10", "11-15", "16+"];

route("overview", async (view) => {
  const O = await api("/api/overview");
  const S = O.summary;
  view.innerHTML = `
    <div class="kpis">
      ${kpi("Tokens traded", fmtShort(S.tokens ?? 0), `${fmtShort(S.tokens_fetched ?? 0)} with market tape${S.tokens_truncated ? `, ${S.tokens_truncated} truncated` : ""}`)}
      ${kpi("Positions", fmtShort(S.positions ?? 0), `${fmtShort(S.closed_positions)} closed · ${fmtShort(S.open_positions)} open · ${fmtShort(S.partial_positions)} partial`)}
      ${kpi("Buys / sells", `${fmtShort(S.buys)} / ${fmtShort(S.sells)}`, `${(S.sells / Math.max(1, S.closed_positions)).toFixed(1)} sells per closed position`)}
      ${kpi("Bought", `${fmtShort(S.sol_bought)} SOL`, `$${fmtShort(S.usd_bought)}`)}
      ${kpi("Sold", `${fmtShort(S.sol_sold)} SOL`, `$${fmtShort(S.usd_sold)}`)}
      ${kpi("Realized PnL", `<span class="${signCls(S.pnl_sol)}">${fmtShort(S.pnl_sol)} SOL</span>`, `$${fmtShort(S.pnl_usd)} · closed positions only`)}
      ${kpi("Win rate", fmtPct(S.win_rate, 1).replace("+", ""), `${fmtShort(O.wins)} of ${fmtShort(O.closed)}`)}
      ${kpi("Median hold", fmtDur(S.median_hold_s), `first sell after ${fmtDur(O.median_first_sell_s)} (median)`)}
      ${kpi("Median buy", `${fmtShort(O.median_buy_sol)} SOL`, `p90 ${fmtShort(O.p90_buy_sol)} SOL`)}
      ${kpi("Fees paid", `${fmtShort(S.fees_sol)} SOL`, "network + priority")}
      ${kpi("Market trades", fmtShort(S.market_trades), "others' swaps in the windows")}
    </div>
    <h2>Activity and results</h2>
    <div class="grid g2">
      <div class="card"><h3>Realized PnL per day (SOL)</h3><div id="c-daily"></div></div>
      <div class="card"><h3>Trades per hour of day (UTC)</h3><div class="chart-legend"><span><span class="sw" style="background:var(--t-buy)"></span>buys</span><span><span class="sw" style="background:var(--t-sell)"></span>sells</span></div><div id="c-hour"></div></div>
    </div>
    <h2>How it enters and exits</h2>
    <div class="desc">Labels need the market around the trade, so they cover only the ${fmtShort(O.positions_with_tape)} positions in tokens with a complete market tape.</div>
    <div class="grid g2">
      <div class="card"><h3>Entry type (first buy of each position)</h3><div class="desc">Rule-based labels from the lookback window. Tune them on the Strategy page.</div><div id="c-entry"></div></div>
      <div class="card"><h3>Exit trigger (first sell of each position)</h3><div class="desc">What the market looked like when it started selling.</div><div id="c-exit"></div></div>
    </div>
    <h2>Distributions</h2>
    <div class="grid g3">
      <div class="card"><h3>Hold time (first buy → flat)</h3><div id="c-hold"></div></div>
      <div class="card"><h3>Position PnL %</h3><div id="c-pnl"></div></div>
      <div class="card"><h3>Buy size (SOL)</h3><div id="c-buy"></div></div>
      <div class="card"><h3>Entry market cap (USD)</h3><div id="c-mcap"></div></div>
      <div class="card"><h3>Token age at entry</h3><div id="c-age"></div></div>
      <div class="card"><h3>Exit efficiency</h3><div class="desc">(avg exit − entry) / (peak − entry). 1 = sold the top. Tokens with tape only.</div><div id="c-eff"></div></div>
      <div class="card"><h3>Buys per position (scale-in)</h3><div id="c-nb"></div></div>
      <div class="card"><h3>Sells per position (exit chunking)</h3><div id="c-ns"></div></div>
      <div class="card"><h3>Sell span (first → last sell)</h3><div id="c-span"></div></div>
    </div>`;

  Charts.bars($("#c-daily"), O.daily_pnl.map((d) => ({ label: d.day.slice(5), value: d.pnl_sol,
    color: d.pnl_sol >= 0 ? css("--s1") : css("--s2"), tip: `<b>${d.day}</b><br>PnL ${fmtShort(d.pnl_sol)} SOL` })));
  Charts.grouped($("#c-hour"), [...Array(24).keys()].map((h) => String(h).padStart(2, "0")),
    [{ name: "buys", color: css("--t-buy"), counts: O.hour_buys }, { name: "sells", color: css("--t-sell"), counts: O.hour_sells }]);
  const labelBars = (rows) => rows.map((r) => ({ label: r.label, value: r.n, color: lc(r.label),
    tip: `<b>${r.label}</b> — ${LABEL_HELP[r.label]}<br>positions: <b>${fmtShort(r.n)}</b><br>win rate: <b>${fmtPct(r.win_rate).replace("+", "")}</b><br>PnL: <b>${fmtShort(r.pnl_sol)} SOL</b><br>median PnL: <b>${fmtPct(r.median_pnl_pct)}</b>` }));
  Charts.bars($("#c-entry"), labelBars(O.entry_labels), { rotate: false });
  Charts.bars($("#c-exit"), labelBars(O.exit_labels), { rotate: false });
  const H = O.hist;
  const hist = (id, h, labels, color, opt) => Charts.bars($(id), h.counts.map((c, i) => ({ label: labels[i], value: c,
    color: typeof color === "function" ? color(i) : color, tip: `<b>${labels[i]}</b><br>${fmtShort(c)}` })), opt);
  hist("#c-hold", H.hold, HOLD_LABELS, css("--s1"));
  hist("#c-pnl", H.pnl, PNL_LABELS, (i) => (H.pnl.edges[i] >= 0 ? css("--s1") : css("--s2")), { rotate: true });
  hist("#c-buy", H.buy, edgeLabels(H.buy.edges), css("--t-buy"));
  hist("#c-mcap", H.mcap, edgeLabels(H.mcap.edges), css("--s3"));
  hist("#c-age", H.age, AGE_LABELS, css("--s4"));
  hist("#c-eff", H.eff, EFF_LABELS, css("--s7"));
  hist("#c-nb", H.nb, COUNT_LABELS, css("--t-buy"));
  hist("#c-ns", H.ns, COUNT_LABELS, css("--t-sell"));
  hist("#c-span", H.span, HOLD_LABELS, css("--t-sell"));
});

/* ---------------- Tokens ---------------- */
/** Table whose sorting, filtering and paging happen on the server. load({sort, dir, offset, limit}) -> {total, rows} */
function serverTable(container, columns, load, opt = {}) {
  const st = { sort: opt.sort || columns[0].key, dir: opt.dir || -1, offset: 0, limit: opt.limit || 200 };
  let seq = 0;
  async function draw() {
    const my = ++seq;
    container.style.opacity = 0.6;
    let res;
    try { res = await load({ ...st }); } finally { if (my === seq) container.style.opacity = 1; }
    if (my !== seq) return; // a newer request replaced this one
    const { total, rows } = res;
    const a = total ? st.offset + 1 : 0, b = Math.min(total, st.offset + rows.length);
    container.innerHTML = `<div class="tablewrap"><table><thead><tr>${columns.map((c) => `<th class="${c.l ? "l" : ""}" data-k="${c.key}" ${c.nosort ? 'style="cursor:default"' : ""}>${c.label}${c.key === st.sort ? (st.dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r, i) => `<tr data-i="${i}" style="cursor:${opt.onRow ? "pointer" : "default"}">${columns.map((c) => `<td class="${c.l ? "l" : ""}">${c.fmt ? c.fmt(r[c.key], r) : esc(r[c.key])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
      <div class="pager muted small"><button data-p="first" ${st.offset ? "" : "disabled"}>«</button><button data-p="prev" ${st.offset ? "" : "disabled"}>‹ prev</button>
        <span>rows ${fmtShort(a)}–${fmtShort(b)} of ${total.toLocaleString()}</span>
        <button data-p="next" ${b < total ? "" : "disabled"}>next ›</button></div>`;
    container.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
      const c = columns.find((x) => x.key === th.dataset.k); if (c.nosort) return;
      if (c.key === st.sort) st.dir = -st.dir; else { st.sort = c.key; st.dir = -1; }
      st.offset = 0; draw();
    }));
    if (opt.onRow) container.querySelectorAll("tbody tr").forEach((tr) => tr.addEventListener("click", () => opt.onRow(rows[+tr.dataset.i])));
    container.querySelectorAll("[data-p]").forEach((btn) => btn.addEventListener("click", () => {
      const p = btn.dataset.p;
      st.offset = p === "first" ? 0 : p === "prev" ? Math.max(0, st.offset - st.limit) : st.offset + st.limit;
      draw();
    }));
  }
  draw().catch((e) => (container.innerHTML = `<div class="card">Error: ${esc(e.message)}</div>`));
  return { reload() { st.offset = 0; return draw(); } };
}

route("tokens", async (view) => {
  view.innerHTML = `<div class="controls"><input id="q" placeholder="filter symbol / mint" style="width:260px">
    <label>market tape <select id="tape"><option value="">all</option><option value="1">fetched</option><option value="0">not fetched</option></select></label>
    <a href="/api/export/tokens.csv">export CSV</a></div><div id="tbl"></div>`;
  const cols = [
    { key: "symbol", label: "Token", l: true, fmt: (v, r) => `<b>${esc(v || short(r.mint))}</b> <span class="muted mono small">${short(r.mint)}</span>${r.truncated ? ' <span class="badge" title="tape capped by max_pages_per_slice">trunc</span>' : ""}${!r.fetched ? ' <span class="badge" title="market tape not fetched">no tape</span>' : ""}` },
    { key: "first_ts", label: "First trade (UTC)", fmt: fmtTime },
    { key: "first_age_s", label: "Age at 1st", fmt: fmtDur },
    { key: "positions", label: "Pos" }, { key: "buys", label: "Buys" }, { key: "sells", label: "Sells" },
    { key: "sol_in", label: "SOL in", fmt: fmtShort }, { key: "sol_out", label: "SOL out", fmt: fmtShort },
    { key: "pnl_sol", label: "PnL SOL", fmt: (v) => `<span class="${signCls(v)}">${fmtShort(v)}</span>` },
    { key: "market_trades", label: "Tape trades", fmt: fmtShort },
    { key: "entry_labels", label: "Entry types", l: true, fmt: (v) => Object.entries(v || {}).map(([k, n]) => `<span class="badge">${k} ${n}</span>`).join(" ") },
  ];
  const t = serverTable($("#tbl"), cols, (st) => getJSON(`/api/tokens?${qs({ ...st, q: $("#q").value, tape: $("#tape").value })}`),
    { sort: "first_ts", dir: -1, onRow: (r) => (location.hash = `#/token/${r.mint}`) });
  $("#q").addEventListener("input", debounce(() => t.reload()));
  $("#tape").addEventListener("change", () => t.reload());
});

/* ---------------- Trades explorer (paged on the server) ---------------- */
route("trades", async (view) => {
  view.innerHTML = `<div class="controls">
    <label>side <select id="f-side"><option value="">all</option><option>buy</option><option>sell</option><option value="first">position entries</option><option value="exit">exit triggers</option></select></label>
    <label>label <select id="f-label"><option value="">all</option>${[...ENTRY_LABELS, ...EXIT_LABELS].map((l) => `<option>${l}</option>`).join("")}</select></label>
    <label>market tape <select id="f-tape"><option value="">all</option><option value="1">fetched</option><option value="0">not fetched</option></select></label>
    <label>token <input id="f-q" placeholder="symbol / mint"></label>
    <label>min SOL <input id="f-min" type="number" step="0.01" value="0"></label>
    <a href="/api/export/trader_trades.csv">export all features (CSV)</a></div><div id="tbl"></div>`;
  const pct = (v) => `<span class="${signCls(v)}">${fmtPct(v)}</span>`;
  const cols = [
    { key: "ts", label: "Time (UTC)", l: true, fmt: fmtTime },
    { key: "symbol", label: "Token", l: true, fmt: (v, r) => `<b>${esc(v)}</b>${r.tape ? "" : ' <span class="badge" title="market tape not fetched">no tape</span>'}` },
    { key: "side", label: "Side", fmt: (v, r) => `<span class="${v === "buy" ? "t-buy" : "t-sell"}">${v}${r.scale_in ? "+" : ""}</span>` },
    { key: "sol", label: "SOL", fmt: fmtShort }, { key: "mcap_usd", label: "Mcap $", fmt: fmtShort },
    { key: "age_s", label: "Age", fmt: fmtDur },
    { key: "label", label: "Label", fmt: (v, r) => esc(r.entry_label || r.exit_label || "") },
    { key: "chg_15", label: "Δ15s", fmt: pct }, { key: "chg_60", label: "Δ60s", fmt: pct },
    { key: "dd_hi_60", label: "vs hi60", fmt: pct }, { key: "rebound_60", label: "rebound60", fmt: pct },
    { key: "buy_ratio_15", label: "buy% 15s", fmt: (v) => (v == null ? "–" : (v * 100).toFixed(0) + "%") },
    { key: "tps_15", label: "tps15", fmt: fmtShort },
    { key: "prev_sol", label: "Trigger", fmt: (v, r) => (r.prev_side ? `<span class="${r.prev_side === "buy" ? "side-buy" : "side-sell"}">${r.prev_side}</span> ${fmtShort(v)} · ${r.prev_slot_gap}sl` : "–") },
    { key: "pnl_at_sell", label: "PnL@sell", fmt: pct },
    { key: "f_chg_30", label: "+30s after", fmt: pct },
  ];
  const filters = () => ({ side: $("#f-side").value, label: $("#f-label").value, tape: $("#f-tape").value, q: $("#f-q").value, min: +$("#f-min").value || "" });
  const t = serverTable($("#tbl"), cols, (st) => getJSON(`/api/trades?${qs({ ...st, ...filters() })}`),
    { sort: "ts", dir: -1, onRow: (r) => (location.hash = `#/token/${r.mint}?t=${r.id}`) });
  ["#f-side", "#f-label", "#f-tape"].forEach((s) => $(s).addEventListener("change", () => t.reload()));
  ["#f-q", "#f-min"].forEach((s) => $(s).addEventListener("input", debounce(() => t.reload())));
});

boot();
