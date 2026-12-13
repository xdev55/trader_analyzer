/* Token review: synced price / volume / speed / net-flow panes, trader markers, tape and indicators. */
route("token", async (view, parts, query) => {
  const mint = parts[0];
  const [info, tape] = await Promise.all([api(`/api/token/${mint}`), api(`/api/token/${mint}/tape`)]);
  const tok = info.token, trades = info.trades, positions = info.positions;
  const supply = tok.supply || 1e9;
  const N = tape.ts.length;
  const traderTrades = trades.filter((t) => t.side === "buy" || t.side === "sell");

  // forward-filled price and usd/sol per tape row
  const ff = new Array(N), usdPerSol = new Array(N);
  let lastPx = null, lastU = null;
  for (let i = 0; i < N; i++) {
    if (tape.px[i] != null) lastPx = tape.px[i];
    ff[i] = lastPx;
    if (tape.sol[i] > 0 && tape.usd[i] > 0) lastU = tape.usd[i] / tape.sol[i];
    usdPerSol[i] = lastU;
  }
  const firstPx = ff.find((v) => v != null), firstU = usdPerSol.find((v) => v != null) || 0;
  for (let i = 0; i < N && ff[i] == null; i++) ff[i] = firstPx;
  for (let i = 0; i < N && usdPerSol[i] == null; i++) usdPerSol[i] = firstU;

  const wins = (tok.windows || []).length ? tok.windows : (N ? [[tape.ts[0], tape.ts[N - 1]]] : []);
  const sel = { id: query.get("t") ? +query.get("t") : null };
  const st = { unit: "mcap_usd", res: 0, win: 0, padS: 90 };

  view.innerHTML = `
    <div class="controls" style="margin-top:0">
      <a href="#/tokens">← tokens</a>
      ${tok.image ? `<img src="${esc(tok.image)}" width="28" height="28" style="border-radius:6px" onerror="this.remove()">` : ""}
      <b style="font-size:16px">${esc(tok.symbol || short(mint))}</b> <span class="muted">${esc(tok.name || "")}</span>
      <span class="mono small muted">${mint}</span>
      <a href="https://solscan.io/token/${mint}" target="_blank" rel="noopener">solscan</a>
      <a href="https://pump.fun/coin/${mint}" target="_blank" rel="noopener">pump.fun</a>
      <a href="/api/export/tape.csv?mint=${mint}">tape CSV</a>
      ${tok.truncated ? '<span class="badge">tape truncated</span>' : ""}
      ${tok.fetch_done ? "" : '<span class="badge" title="only the trader\'s own trades are shown; no market context or labels">no market tape</span>'}
      <span class="muted small">created ${fmtTime(tok.created_ts)} · ${N} tape trades</span>
    </div>
    <div class="controls">
      <label>window <select id="c-win">${wins.map((w, i) => `<option value="${i}">${fmtTime(w[0]).slice(5)} → ${fmtClock(w[1])}</option>`).join("")}</select></label>
      <label>show <select id="c-unit"><option value="mcap_usd">mcap USD</option><option value="mcap_sol">mcap SOL</option><option value="price_sol">price SOL</option></select></label>
      <label>candle <select id="c-res"><option value="0">auto</option>${[1, 2, 5, 10, 15, 30, 60, 300].map((r) => `<option value="${r}">${r < 60 ? r + "s" : r / 60 + "m"}</option>`).join("")}</select></label>
      <label>zoom ± <select id="c-pad">${[15, 30, 60, 90, 180, 300, 600].map((p) => `<option ${p === 90 ? "selected" : ""}>${p}</option>`).join("")}</select> s</label>
      <button id="c-fit">fit all</button>
      <button id="c-prev" title="previous trader trade (k)">◀ prev</button><button id="c-next" title="next trader trade (j)">next ▶</button>
      <div class="legend">
        <span><span class="sw" style="background:var(--buy)"></span>market buys</span>
        <span><span class="sw" style="background:var(--sell)"></span>market sells</span>
        <span><span class="t-buy">▲ B</span> trader buy</span><span><span class="t-sell">▼ S</span> trader sell</span>
      </div>
    </div>
    <div class="token-layout">
      <div>
        <div class="readout" id="readout">Hover the chart for bucket details. Click a trader trade on the right (or press j / k) to step through entries and exits.</div>
        <div class="pane"><div class="ptitle" id="t-price">Market cap (USD) · trader markers</div><div id="p-price"></div></div>
        <div class="pane"><div class="ptitle">Volume per candle (SOL) — buys up, sells down · others only</div><div id="p-vol"></div></div>
        <div class="pane"><div class="ptitle">Trade speed: trades per candle — buys up, sells down</div><div id="p-spd"></div></div>
        <div class="pane"><div class="ptitle">Cumulative net flow of others (buy − sell SOL)</div><div id="p-net"></div></div>
        <h2>Tape around selection <span class="muted small" id="tape-note"></span></h2>
        <div id="tape"></div>
      </div>
      <div>
        <div class="card"><h3>Positions</h3><div id="positions" class="list"></div></div>
        <div class="card" style="margin-top:10px"><h3>Trader trades (${traderTrades.length})</h3><div id="tlist" class="list"></div></div>
        <div class="card feat" style="margin-top:10px" id="feat"><span class="muted">Select a trade to see its indicators.</span></div>
      </div>
    </div>`;

  const val = (i) => {
    const p = ff[i];
    if (p == null) return null;
    if (st.unit === "price_sol") return p;
    return st.unit === "mcap_sol" ? p * supply : p * supply * usdPerSol[i];
  };
  const fmtVal = (v) => (st.unit === "price_sol" ? (v == null ? "–" : Number(v).toPrecision(4)) : fmtShort(v));

  const chartOpts = (h) => ({
    height: h, autoSize: false, width: $("#p-price").clientWidth,
    layout: { background: { color: css("--surface-1") }, textColor: css("--text-secondary"), fontSize: 11 },
    grid: { vertLines: { color: css("--grid") }, horzLines: { color: css("--grid") } },
    rightPriceScale: { borderColor: css("--border"), minimumWidth: 78 },
    timeScale: { borderColor: css("--border"), timeVisible: true, secondsVisible: true, rightOffset: 4 },
    crosshair: { mode: 0 },
    handleScale: { axisPressedMouseMove: { time: true, price: false } },
  });
  const LC = window.LightweightCharts;
  const panes = {
    price: LC.createChart($("#p-price"), chartOpts(380)),
    vol: LC.createChart($("#p-vol"), chartOpts(150)),
    spd: LC.createChart($("#p-spd"), chartOpts(120)),
    net: LC.createChart($("#p-net"), chartOpts(120)),
  };
  const fmtPrice = { type: "custom", minMove: 1e-12, formatter: (v) => fmtVal(v) };
  const candles = panes.price.addCandlestickSeries({ upColor: css("--buy"), downColor: css("--sell"), borderVisible: false,
    wickUpColor: css("--buy"), wickDownColor: css("--sell"), priceFormat: fmtPrice });
  const quiet = { lastValueVisible: false, priceLineVisible: false };
  candles.applyOptions({ priceLineVisible: false });
  const volB = panes.vol.addHistogramSeries({ ...quiet, color: css("--buy"), priceFormat: { type: "custom", minMove: 0.0001, formatter: (v) => fmtShort(Math.abs(v)) } });
  const volS = panes.vol.addHistogramSeries({ ...quiet, color: css("--sell"), priceFormat: { type: "custom", minMove: 0.0001, formatter: (v) => fmtShort(Math.abs(v)) } });
  const spdB = panes.spd.addHistogramSeries({ ...quiet, color: css("--buy"), priceFormat: { type: "custom", minMove: 1, formatter: (v) => fmtShort(Math.abs(v)) } });
  const spdS = panes.spd.addHistogramSeries({ ...quiet, color: css("--sell"), priceFormat: { type: "custom", minMove: 1, formatter: (v) => fmtShort(Math.abs(v)) } });
  const net = panes.net.addLineSeries({ priceLineVisible: false, color: css("--s1"), lineWidth: 2, priceFormat: { type: "custom", minMove: 0.0001, formatter: fmtShort } });
  let buckets = [], t0 = 0, res = 1, entryLine = null;

  function build() {
    const w = wins[st.win] || [tape.ts[0], tape.ts[N - 1]];
    const span = Math.max(1, w[1] - w[0]);
    res = st.res || [1, 2, 5, 10, 15, 30, 60, 300].find((r) => span / r <= 2500) || 300;
    t0 = Math.floor(w[0] / res) * res;
    const nb = Math.floor((w[1] - t0) / res) + 1;
    buckets = Array.from({ length: nb }, (_, k) => ({ t: t0 + k * res, o: null, h: null, l: null, c: null, bs: 0, ss: 0, bn: 0, sn: 0, tb: [], ts: [], first: -1, last: -1 }));
    let cum = 0;
    const netPts = [];
    let prevClose = null;
    for (let i = 0; i < N; i++) {
      const k = Math.floor((tape.ts[i] - t0) / res);
      if (k < 0 || k >= nb) continue;
      const b = buckets[k];
      if (b.first < 0) b.first = i;
      b.last = i;
      const v = tape.px[i] != null ? val(i) : null;
      if (v != null) {
        if (b.o == null) b.o = prevClose != null ? prevClose : v;
        b.h = Math.max(b.h ?? v, v, b.o); b.l = Math.min(b.l ?? v, v, b.o); b.c = v; prevClose = v;
      }
      if (tape.tr[i]) continue;
      if (tape.side[i] > 0) { b.bs += tape.sol[i]; b.bn++; } else { b.ss += tape.sol[i]; b.sn++; }
    }
    traderTrades.forEach((t) => {
      const k = Math.floor((t.ts - t0) / res);
      if (k >= 0 && k < nb) (t.side === "buy" ? buckets[k].tb : buckets[k].ts).push(t);
    });
    const cd = [], vb = [], vs = [], sb = [], ss = [];
    buckets.forEach((b) => {
      cum += b.bs - b.ss;
      netPts.push({ time: b.t, value: cum });
      cd.push(b.o == null ? { time: b.t } : { time: b.t, open: b.o, high: b.h, low: b.l, close: b.c });
      vb.push({ time: b.t, value: b.bs }); vs.push({ time: b.t, value: -b.ss });
      sb.push({ time: b.t, value: b.bn }); ss.push({ time: b.t, value: -b.sn });
    });
    candles.setData(cd); volB.setData(vb); volS.setData(vs); spdB.setData(sb); spdS.setData(ss); net.setData(netPts);
    drawMarkers();
    $("#t-price").textContent = { mcap_usd: "Market cap (USD)", mcap_sol: "Market cap (SOL)", price_sol: "Price (SOL)" }[st.unit] + ` · ${res < 60 ? res + "s" : res / 60 + "m"} candles · trader markers`;
    drawEntryLine();
  }

  function drawMarkers() {
    const m = [];
    buckets.forEach((b) => {
      const mark = (list, side) => {
        if (!list.length) return;
        const solSum = list.reduce((a, t) => a + (t.sol || 0), 0);
        const isSel = list.some((t) => t.id === sel.id);
        m.push({ time: b.t, position: side === "buy" ? "belowBar" : "aboveBar",
          color: side === "buy" ? css("--t-buy") : css("--t-sell"),
          shape: side === "buy" ? "arrowUp" : "arrowDown",
          size: isSel ? 2 : 1,
          text: `${side === "buy" ? "B" : "S"}${list.length > 1 ? "×" + list.length : ""} ${fmtShort(solSum)}` });
      };
      mark(b.tb, "buy"); mark(b.ts, "sell");
    });
    candles.setMarkers(m);
  }

  function drawEntryLine() {
    if (entryLine) { candles.removePriceLine(entryLine); entryLine = null; }
    const f = trades.find((t) => t.id === sel.id);
    if (!f || f.position_id == null) return;
    const p = positions.find((x) => x.id === f.position_id);
    if (!p || !p.avg_entry) return;
    const i = tapeIndexAt(p.first_buy || f.ts);
    let v = p.avg_entry;
    if (st.unit !== "price_sol") v *= supply * (st.unit === "mcap_usd" ? usdPerSol[i] || 0 : 1);
    entryLine = candles.createPriceLine({ price: v, color: css("--t-buy"), lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "avg entry" });
  }

  function tapeIndexAt(ts) { let lo = 0, hi = N - 1; while (lo < hi) { const m = (lo + hi) >> 1; if (tape.ts[m] < ts) lo = m + 1; else hi = m; } return lo; }

  // ---- sync panes (same bucket grid -> same logical indexes)
  let syncing = false;
  const all = Object.values(panes);
  all.forEach((c) => c.timeScale().subscribeVisibleLogicalRangeChange((r) => {
    if (syncing || !r) return;
    syncing = true;
    all.forEach((o) => o !== c && o.timeScale().setVisibleLogicalRange(r));
    syncing = false;
  }));
  const seriesOf = new Map([[panes.price, candles], [panes.vol, volB], [panes.spd, spdB], [panes.net, net]]);
  all.forEach((c) => c.subscribeCrosshairMove((p) => {
    if (syncing) return;
    syncing = true;
    all.forEach((o) => {
      if (o === c) return;
      if (p.time == null) o.clearCrosshairPosition();
      else o.setCrosshairPosition(0, p.time, seriesOf.get(o));
    });
    syncing = false;
    readout(p.time);
  }));

  function readout(time) {
    if (time == null) return;
    const k = Math.round((time - t0) / res), b = buckets[k];
    if (!b) return;
    const tr = [...b.tb.map((t) => `<span class="t-buy">BUY ${fmtShort(t.sol)}</span>`), ...b.ts.map((t) => `<span class="t-sell">SELL ${fmtShort(t.sol)}</span>`)].join(" ");
    $("#readout").innerHTML = `<b>${fmtTime(b.t)}</b> · O <b>${fmtVal(b.o)}</b> H <b>${fmtVal(b.h)}</b> L <b>${fmtVal(b.l)}</b> C <b>${fmtVal(b.c)}</b>
      · <span class="side-buy">buys ${b.bn} / ${fmtShort(b.bs)} SOL</span> · <span class="side-sell">sells ${b.sn} / ${fmtShort(b.ss)} SOL</span>
      · net <b>${fmtShort(b.bs - b.ss)}</b> · ${((b.bn + b.sn) / res).toFixed(2)} tps ${tr ? " · trader: " + tr : ""}`;
  }

  function focus(ts) {
    const from = (ts - st.padS - t0) / res, to = (ts + st.padS - t0) / res;
    panes.price.timeScale().setVisibleLogicalRange({ from, to });
  }

  // ---- lists
  function renderPositions() {
    $("#positions").innerHTML = positions.map((p) => `<div class="row" data-p="${p.id}" style="grid-template-columns: 1fr auto auto">
      <span>${fmtClock(p.open_ts)} · ${p.buys}B/${p.sells}S · ${fmtDur(p.hold_s)} ${p.partial ? '<span class="badge">partial</span>' : ""}${!p.closed ? '<span class="badge">open</span>' : ""}</span>
      <span class="muted">${esc(p.entry_label || "")} → ${esc(p.exit_label || "")}</span>
      <span class="${signCls(p.pnl_sol)}">${p.pnl_sol != null ? fmtShort(p.pnl_sol) + " · " + fmtPct(p.pnl_pct, 0) : "–"}</span></div>`).join("") || '<span class="muted">none</span>';
    $("#positions").querySelectorAll(".row").forEach((r) => r.addEventListener("click", () => {
      const p = positions.find((x) => x.id === +r.dataset.p);
      const first = traderTrades.find((t) => t.position_id === p.id);
      if (first) select(first.id);
      const end = p.close_ts || p.open_ts;
      const pad = Math.max(30, (end - p.open_ts) * 0.3);
      panes.price.timeScale().setVisibleLogicalRange({ from: (p.open_ts - pad - t0) / res, to: (end + pad - t0) / res });
    }));
  }
  function renderList() {
    $("#tlist").innerHTML = traderTrades.map((t) => `<div class="row ${t.id === sel.id ? "sel" : ""}" data-id="${t.id}">
      <span class="mono">${fmtClock(t.ts)}</span><span class="${t.side === "buy" ? "t-buy" : "t-sell"}">${t.side.toUpperCase()}</span>
      <span>${fmtShort(t.sol)} SOL · ${st.unit === "mcap_sol" ? fmtShort(t.mcap_sol) + " SOL" : "$" + fmtShort(t.mcap_usd)}</span>
      <span class="muted">${esc(t.entry_label || t.exit_label || "")}${t.pnl_at_sell != null ? ` <span class="${signCls(t.pnl_at_sell)}">${fmtPct(t.pnl_at_sell, 0)}</span>` : ""}</span></div>`).join("");
    $("#tlist").querySelectorAll(".row").forEach((r) => r.addEventListener("click", () => select(+r.dataset.id)));
    const s = $("#tlist .row.sel");
    if (s) s.scrollIntoView({ block: "nearest" });
  }

  function select(id) {
    sel.id = id;
    const f = trades.find((t) => t.id === id);
    if (!f) return;
    history.replaceState(null, "", `#/token/${mint}?t=${id}`);
    focus(f.ts);
    drawMarkers();
    drawEntryLine();
    renderList();
    renderFeatures(f);
    renderTape(f);
  }

  function renderFeatures(f) {
    const looks = [5, 15, 30, 60, 120, 300].filter((w) => f["chg_" + w] !== undefined);
    const fw = [5, 15, 30, 60, 120, 300].filter((w) => f["f_chg_" + w] !== undefined);
    const p = (v) => `<span class="${signCls(v)}">${fmtPct(v)}</span>`;
    const r = (v) => (v == null ? "–" : (v * 100).toFixed(0) + "%");
    const pos = positions.find((x) => x.id === f.position_id);
    const label = f.entry_label || f.exit_label;
    $("#feat").innerHTML = `
      <h3><span class="${f.side === "buy" ? "t-buy" : "t-sell"}">${f.side.toUpperCase()}${f.scale_in ? " (scale-in)" : ""}</span> ${fmtTime(f.ts)}
        ${label ? `<span class="badge" title="${esc(LABEL_HELP[label] || "")}">${label}</span>` : ""}</h3>
      <div class="kv">
        <div>Size</div><div>${fmtShort(f.sol)} SOL · $${fmtShort(f.usd)} · ${fmtShort(f.tokens)} tokens</div>
        <div>Market cap</div><div>${fmtShort(f.mcap_sol)} SOL · $${fmtShort(f.mcap_usd)}</div>
        <div>Token age</div><div>${fmtDur(f.age_s)}</div>
        <div>vs ATH${f.ath_true ? "" : " (in window)"}</div><div>${p(f.dd_ath)}</div>
        <div>Venue · fee</div><div>${esc(f.venue)} · ${fmtShort(f.fee_sol)} SOL</div>
        ${f.side === "sell" ? `<div>PnL at this sell</div><div>${p(f.pnl_at_sell)}</div>
          <div>Peak since entry</div><div>${p(f.peak_gain)} · now ${p(f.dd_from_peak)} from peak</div>
          <div>Since first buy</div><div>${fmtDur(f.since_entry_s)} · sold ${r(f.frac_sold)} of bag</div>` : ""}
        ${pos ? `<div>Position</div><div>${pos.buys}B/${pos.sells}S · ${fmtDur(pos.hold_s)} · <span class="${signCls(pos.pnl_sol)}">${fmtShort(pos.pnl_sol)} SOL (${fmtPct(pos.pnl_pct, 0)})</span></div>` : ""}
        <div><a href="https://solscan.io/tx/${f.sig}" target="_blank" rel="noopener">tx</a></div><div class="mono small">${short(f.sig)}</div>
      </div>
      <h4>Trigger (last trade by others)</h4>
      <div class="kv">
        <div>Previous trade</div><div>${f.prev_side ? `<span class="${f.prev_side === "buy" ? "side-buy" : "side-sell"}">${f.prev_side}</span> ${fmtShort(f.prev_sol)} SOL` : "–"}</div>
        <div>Gap</div><div>${f.prev_gap_s ?? "–"}s · ${f.prev_slot_gap ?? "–"} slots · ${f.same_slot_before ?? 0} earlier in same slot</div>
        <div>Streak before</div><div>${f.prev_streak != null ? Math.abs(f.prev_streak) + " " + (f.prev_streak > 0 ? "buys" : "sells") : "–"}</div>
        <div>Largest in last 5s</div><div><span class="side-buy">buy ${fmtShort(f.max_buy_5)}</span> · <span class="side-sell">sell ${fmtShort(f.max_sell_5)}</span></div>
      </div>
      <h4>Before the trade (others' flow)</h4>
      <div class="tw"><table><thead><tr><th class="l">window</th><th>Δ price</th><th>vs high</th><th>depth</th><th>rebound</th><th>buy SOL</th><th>sell SOL</th><th>buy%</th><th>B/S n</th><th>tps</th><th>buyers</th></tr></thead><tbody>
      ${looks.map((w) => `<tr><td class="l">${w}s</td><td>${p(f["chg_" + w])}</td><td>${p(f["dd_hi_" + w])}</td><td>${p(f["depth_" + w])}</td><td>${p(f["rebound_" + w])}</td>
        <td>${fmtShort(f["buy_sol_" + w])}</td><td>${fmtShort(f["sell_sol_" + w])}</td><td>${r(f["buy_ratio_" + w])}</td><td>${f["buys_" + w]}/${f["sells_" + w]}</td><td>${fmtShort(f["tps_" + w])}</td><td>${f["uniq_buyers_" + w]}</td></tr>`).join("")}
      </tbody></table></div>
      <h4>After the trade (vs its price)</h4>
      <div class="tw"><table><thead><tr><th class="l">window</th><th>Δ at end</th><th>max</th><th>min</th><th>buy SOL</th><th>sell SOL</th></tr></thead><tbody>
      ${fw.map((w) => `<tr><td class="l">+${w}s${f["f_complete_" + w] === false ? "*" : ""}</td><td>${p(f["f_chg_" + w])}</td><td>${p(f["f_max_" + w])}</td><td>${p(f["f_min_" + w])}</td><td>${fmtShort(f["f_buy_sol_" + w])}</td><td>${fmtShort(f["f_sell_sol_" + w])}</td></tr>`).join("")}
      </tbody></table></div>
      <div class="muted small" style="margin-top:6px">depth = drop from the window high to the low after it · rebound = move off that low · * window runs past the fetched tape</div>`;
  }

  function renderTape(f) {
    const span = Math.max(30, Math.min(st.padS, 120));
    const a = tapeIndexAt(f.ts - span), rows = [];
    for (let i = a; i < N && tape.ts[i] <= f.ts + span; i++) rows.push(i);
    $("#tape-note").textContent = `±${span}s of ${fmtTime(f.ts)} · ${rows.length} trades`;
    const owners = tape.owners;
    $("#tape").innerHTML = `<div class="tablewrap" style="max-height:420px"><table><thead><tr><th class="l">time</th><th>Δt</th><th>slot</th><th class="l">side</th><th>SOL</th><th>tokens</th><th>${st.unit === "price_sol" ? "price" : "mcap"}</th><th class="l">wallet</th><th class="l">venue</th><th class="l">tx</th></tr></thead><tbody>
      ${rows.map((i) => {
        const isT = tape.tr[i], isSel = tape.sig[i] === f.sig;
        return `<tr class="${isT ? "trader" + (tape.side[i] < 0 ? " sellrow" : "") : ""} ${isSel ? "sel" : ""}">
          <td class="l mono">${fmtClock(tape.ts[i])}</td><td>${tape.ts[i] - f.ts >= 0 ? "+" : ""}${tape.ts[i] - f.ts}s</td><td class="muted">${tape.slot[i] - f.slot}</td>
          <td class="l ${isT ? (tape.side[i] > 0 ? "t-buy" : "t-sell") : tape.side[i] > 0 ? "side-buy" : "side-sell"}">${isT ? "TRADER " : ""}${tape.side[i] > 0 ? "buy" : "sell"}</td>
          <td>${fmtShort(tape.sol[i])}</td><td>${fmtShort(tape.tok[i])}</td><td>${fmtVal(val(i))}</td>
          <td class="l mono small">${short(owners[tape.o[i]])}</td><td class="l muted">${esc(tape.venue[i])}</td>
          <td class="l"><a class="mono small" href="https://solscan.io/tx/${tape.sig[i]}" target="_blank" rel="noopener">${tape.sig[i].slice(0, 6)}</a></td></tr>`;
      }).join("")}</tbody></table></div><div class="muted small" style="margin-top:4px">slot column = slots relative to the selected trade</div>`;
  }

  // ---- controls
  $("#c-unit").addEventListener("change", (e) => { st.unit = e.target.value; build(); renderList(); const f = trades.find((t) => t.id === sel.id); if (f) renderTape(f); });
  $("#c-res").addEventListener("change", (e) => { st.res = +e.target.value; const r = panes.price.timeScale().getVisibleRange(); build(); if (r) panes.price.timeScale().setVisibleRange(r); });
  $("#c-win").addEventListener("change", (e) => { st.win = +e.target.value; build(); panes.price.timeScale().fitContent(); });
  $("#c-pad").addEventListener("change", (e) => { st.padS = +e.target.value; const f = trades.find((t) => t.id === sel.id); if (f) { focus(f.ts); renderTape(f); } });
  $("#c-fit").addEventListener("click", () => panes.price.timeScale().fitContent());
  const step = (d) => {
    const i = traderTrades.findIndex((t) => t.id === sel.id);
    const n = traderTrades[Math.max(0, Math.min(traderTrades.length - 1, i < 0 ? 0 : i + d))];
    if (n) {
      const wi = wins.findIndex((w) => n.ts >= w[0] && n.ts <= w[1]);
      if (wi >= 0 && wi !== st.win) { st.win = wi; $("#c-win").value = wi; build(); }
      select(n.id);
    }
  };
  $("#c-prev").addEventListener("click", () => step(-1));
  $("#c-next").addEventListener("click", () => step(1));
  const onKey = (e) => { if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return; if (e.key === "j") step(1); if (e.key === "k") step(-1); };
  document.addEventListener("keydown", onKey);
  const onResize = () => all.forEach((c) => c.applyOptions({ width: $("#p-price").clientWidth }));
  addEventListener("resize", onResize);
  App.cleanup = () => { document.removeEventListener("keydown", onKey); removeEventListener("resize", onResize); all.forEach((c) => c.remove()); };

  // initial window: the one holding the selected trade
  const init = trades.find((t) => t.id === sel.id);
  if (init) { const wi = wins.findIndex((w) => init.ts >= w[0] && init.ts <= w[1]); if (wi >= 0) { st.win = wi; $("#c-win").value = wi; } }
  build();
  renderPositions();
  renderList();
  if (init) select(init.id); else panes.price.timeScale().fitContent();
});
