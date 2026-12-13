/* Small dependency-free SVG charts: bars, grouped histogram, scatter, event-study bands, flow bars. */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const tipEl = () => document.getElementById("tip");

  function showTip(evt, html) {
    const t = tipEl();
    t.innerHTML = html;
    t.hidden = false;
    const pad = 14, w = t.offsetWidth, h = t.offsetHeight;
    let x = evt.clientX + pad, y = evt.clientY + pad;
    if (x + w > innerWidth - 4) x = evt.clientX - w - pad;
    if (y + h > innerHeight - 4) y = evt.clientY - h - pad;
    t.style.left = x + "px"; t.style.top = y + "px";
  }
  function hideTip() { tipEl().hidden = true; }

  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }

  function svgFor(container, height) {
    container.innerHTML = "";
    const width = Math.max(260, container.clientWidth || 400);
    const svg = el("svg", { width, height, viewBox: `0 0 ${width} ${height}` }, container);
    return { svg, width, height };
  }

  function niceTicks(lo, hi, n = 5) {
    if (!isFinite(lo) || !isFinite(hi)) return [0];
    if (lo === hi) { hi = lo + 1; }
    const span = hi - lo, step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || mag * 10;
    const out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-12; v += step) out.push(+v.toFixed(12));
    return out;
  }

  // Rounded-top bar path anchored at baseline (4px data-end radius).
  function barPath(x, y0, w, y1, r = 4) {
    const top = Math.min(y0, y1), bot = Math.max(y0, y1), h = bot - top;
    r = Math.min(r, w / 2, h);
    if (y1 <= y0) // grows up
      return `M${x},${bot}V${top + r}Q${x},${top} ${x + r},${top}H${x + w - r}Q${x + w},${top} ${x + w},${top + r}V${bot}Z`;
    return `M${x},${top}V${bot - r}Q${x},${bot} ${x + r},${bot}H${x + w - r}Q${x + w},${bot} ${x + w},${bot - r}V${top}Z`;
  }

  /** Vertical bars. items: [{label, value, color?, tip?}] */
  function bars(container, items, opt = {}) {
    const H = opt.height || 220, m = { l: 48, r: 10, t: 10, b: opt.rotate ? 58 : 30 };
    const { svg, width } = svgFor(container, H);
    if (!items.length) { el("text", { x: 10, y: 20 }, svg).textContent = "no data"; return; }
    const vals = items.map((d) => d.value || 0);
    const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    const ticks = niceTicks(lo, hi, 4);
    const y0 = Math.min(lo, ticks[0]), y1 = Math.max(hi, ticks[ticks.length - 1]);
    const sy = (v) => m.t + (H - m.t - m.b) * (1 - (v - y0) / (y1 - y0 || 1));
    const bw = (width - m.l - m.r) / items.length;
    const g = el("g", { class: "axis" }, svg);
    ticks.forEach((t) => {
      el("line", { x1: m.l, x2: width - m.r, y1: sy(t), y2: sy(t) }, g);
      el("text", { x: m.l - 6, y: sy(t) + 4, "text-anchor": "end" }, svg).textContent = (opt.yfmt || fmtShort)(t);
    });
    el("line", { x1: m.l, x2: width - m.r, y1: sy(0), y2: sy(0), class: "zero" }, svg);
    const every = Math.ceil(items.length / Math.max(1, Math.floor((width - m.l) / (opt.rotate ? 18 : 46))));
    items.forEach((d, i) => {
      const x = m.l + i * bw + 1, w = Math.max(1, bw - 2);
      const color = d.color || opt.color || css("--s1");
      const p = el("path", { d: barPath(x, sy(0), w, sy(d.value || 0)), fill: color }, svg);
      const hit = el("rect", { x: m.l + i * bw, y: m.t, width: bw, height: H - m.t - m.b, fill: "transparent" }, svg);
      hit.addEventListener("mousemove", (e) => { p.setAttribute("opacity", 0.8); showTip(e, d.tip || `<b>${d.label}</b><br>${(opt.vfmt || fmtShort)(d.value)}`); });
      hit.addEventListener("mouseleave", () => { p.removeAttribute("opacity"); hideTip(); });
      if (opt.onClick) hit.addEventListener("click", () => opt.onClick(d));
      if (i % every === 0) {
        const tx = m.l + i * bw + bw / 2, ty = H - m.b + 14;
        const t = el("text", { x: tx, y: ty, "text-anchor": opt.rotate ? "end" : "middle",
          transform: opt.rotate ? `rotate(-40 ${tx} ${ty})` : "" }, svg);
        t.textContent = d.label;
      }
    });
  }

  /** Grouped histogram of pre-binned counts. groups: [{name, color, counts[]}], labels: bin labels */
  function grouped(container, labels, groups, opt = {}) {
    const H = opt.height || 220, m = { l: 44, r: 10, t: 10, b: 34 };
    const { svg, width } = svgFor(container, H);
    const max = Math.max(1, ...groups.flatMap((g) => g.counts));
    const ticks = niceTicks(0, max, 4);
    const top = Math.max(max, ticks[ticks.length - 1]);
    const sy = (v) => m.t + (H - m.t - m.b) * (1 - v / top);
    const bw = (width - m.l - m.r) / labels.length;
    const gw = (bw - 4) / groups.length;
    const ga = el("g", { class: "axis" }, svg);
    ticks.forEach((t) => {
      el("line", { x1: m.l, x2: width - m.r, y1: sy(t), y2: sy(t) }, ga);
      el("text", { x: m.l - 6, y: sy(t) + 4, "text-anchor": "end" }, svg).textContent = fmtShort(t);
    });
    const every = Math.ceil(labels.length / Math.max(1, Math.floor((width - m.l) / 46)));
    labels.forEach((lab, i) => {
      const parts = [];
      groups.forEach((g, k) => {
        const x = m.l + i * bw + 2 + k * gw;
        if (g.counts[i] > 0) el("path", { d: barPath(x + 1, sy(0), Math.max(1, gw - 2), sy(g.counts[i])), fill: g.color }, svg);
        parts.push(`<span class="sw" style="background:${g.color}"></span>${g.name}: <b>${g.counts[i]}</b>`);
      });
      const hit = el("rect", { x: m.l + i * bw, y: m.t, width: bw, height: H - m.t - m.b, fill: "transparent" }, svg);
      hit.addEventListener("mousemove", (e) => showTip(e, `<b>${lab}</b><br>${parts.join("<br>")}`));
      hit.addEventListener("mouseleave", hideTip);
      if (i % every === 0) el("text", { x: m.l + i * bw + bw / 2, y: H - m.b + 14, "text-anchor": "middle" }, svg).textContent = lab;
    });
    el("line", { x1: m.l, x2: width - m.r, y1: sy(0), y2: sy(0), class: "zero" }, svg);
  }

  /** points: [{x, y, color, tip, onClick}] */
  function scatter(container, points, opt = {}) {
    const H = opt.height || 320, m = { l: 54, r: 14, t: 10, b: 36 };
    const { svg, width } = svgFor(container, H);
    const pts = points.filter((p) => isFinite(p.x) && isFinite(p.y));
    if (!pts.length) { el("text", { x: 10, y: 20 }, svg).textContent = "no data"; return; }
    const q = (arr, f) => { const s = [...arr].sort((a, b) => a - b); return s[Math.max(0, Math.min(s.length - 1, Math.floor(f * (s.length - 1))))]; };
    // clip to the 1st–99th percentile so a few outliers do not flatten the cloud
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    let x0 = q(xs, 0.01), x1 = q(xs, 0.99), y0 = q(ys, 0.01), y1 = q(ys, 0.99);
    if (x0 === x1) { x0 -= 1; x1 += 1; } if (y0 === y1) { y0 -= 1; y1 += 1; }
    const sx = (v) => m.l + (width - m.l - m.r) * (Math.min(x1, Math.max(x0, v)) - x0) / (x1 - x0);
    const sy = (v) => m.t + (H - m.t - m.b) * (1 - (Math.min(y1, Math.max(y0, v)) - y0) / (y1 - y0));
    const ga = el("g", { class: "axis" }, svg);
    niceTicks(y0, y1, 5).forEach((t) => {
      el("line", { x1: m.l, x2: width - m.r, y1: sy(t), y2: sy(t) }, ga);
      el("text", { x: m.l - 6, y: sy(t) + 4, "text-anchor": "end" }, svg).textContent = (opt.yfmt || fmtShort)(t);
    });
    niceTicks(x0, x1, 6).forEach((t) => {
      el("line", { x1: sx(t), x2: sx(t), y1: m.t, y2: H - m.b }, ga);
      el("text", { x: sx(t), y: H - m.b + 14, "text-anchor": "middle" }, svg).textContent = (opt.xfmt || fmtShort)(t);
    });
    if (x0 < 0 && x1 > 0) el("line", { x1: sx(0), x2: sx(0), y1: m.t, y2: H - m.b, class: "zero" }, svg);
    if (y0 < 0 && y1 > 0) el("line", { x1: m.l, x2: width - m.r, y1: sy(0), y2: sy(0), class: "zero" }, svg);
    el("text", { x: width - m.r, y: H - 4, "text-anchor": "end" }, svg).textContent = opt.xLabel || "";
    el("text", { x: 4, y: 10 }, svg).textContent = opt.yLabel || "";
    pts.forEach((p) => {
      const c = el("circle", { cx: sx(p.x), cy: sy(p.y), r: 4, fill: p.color, "fill-opacity": 0.75, stroke: css("--surface-1"), "stroke-width": 1 }, svg);
      c.addEventListener("mousemove", (e) => { c.setAttribute("r", 6); showTip(e, p.tip || `${p.x}, ${p.y}`); });
      c.addEventListener("mouseleave", () => { c.setAttribute("r", 4); hideTip(); });
      if (p.onClick) { c.style.cursor = "pointer"; c.addEventListener("click", p.onClick); }
    });
  }

  /** Event-study lines: xs (seconds), series [{name, color, med[], lo[], hi[], n}] */
  function bands(container, xs, series, opt = {}) {
    const H = opt.height || 280, m = { l: 52, r: 12, t: 10, b: 30 };
    const { svg, width } = svgFor(container, H);
    const all = series.flatMap((s) => [...s.med, ...(opt.noBand ? [] : [...s.lo, ...s.hi])]).filter((v) => v != null && isFinite(v));
    if (!all.length) { el("text", { x: 10, y: 20 }, svg).textContent = "no data"; return; }
    let y0 = Math.min(0, ...all), y1 = Math.max(0, ...all);
    const pad = (y1 - y0) * 0.06; y0 -= pad; y1 += pad;
    const sx = (v) => m.l + (width - m.l - m.r) * (v - xs[0]) / (xs[xs.length - 1] - xs[0]);
    const sy = (v) => m.t + (H - m.t - m.b) * (1 - (v - y0) / (y1 - y0));
    const ga = el("g", { class: "axis" }, svg);
    niceTicks(y0, y1, 5).forEach((t) => {
      el("line", { x1: m.l, x2: width - m.r, y1: sy(t), y2: sy(t) }, ga);
      el("text", { x: m.l - 6, y: sy(t) + 4, "text-anchor": "end" }, svg).textContent = (opt.yfmt || fmtPct)(t);
    });
    xs.forEach((x) => {
      if (x % 30 === 0) el("text", { x: sx(x), y: H - m.b + 14, "text-anchor": "middle" }, svg).textContent = (x > 0 ? "+" : "") + x + "s";
    });
    el("line", { x1: m.l, x2: width - m.r, y1: sy(0), y2: sy(0), class: "zero" }, svg);
    el("line", { x1: sx(0), x2: sx(0), y1: m.t, y2: H - m.b, stroke: css("--text-secondary"), "stroke-dasharray": "3 3" }, svg);
    el("text", { x: sx(0) + 4, y: m.t + 10 }, svg).textContent = opt.zeroLabel || "trade";
    series.forEach((s) => {
      if (!opt.noBand) {
        let d = "", back = "";
        xs.forEach((x, i) => { if (s.hi[i] != null) d += (d ? "L" : "M") + sx(x) + "," + sy(s.hi[i]); });
        for (let i = xs.length - 1; i >= 0; i--) if (s.lo[i] != null) back += "L" + sx(xs[i]) + "," + sy(s.lo[i]);
        if (d) el("path", { d: d + back + "Z", fill: s.color, "fill-opacity": 0.13 }, svg);
      }
      let d = "";
      xs.forEach((x, i) => { if (s.med[i] != null) d += (d ? "L" : "M") + sx(x) + "," + sy(s.med[i]); });
      el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2 }, svg);
    });
    // crosshair
    const cross = el("line", { y1: m.t, y2: H - m.b, stroke: css("--text-secondary"), opacity: 0 }, svg);
    const hit = el("rect", { x: m.l, y: m.t, width: width - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }, svg);
    hit.addEventListener("mousemove", (e) => {
      const r = svg.getBoundingClientRect();
      const px = e.clientX - r.left;
      let i = Math.round((px - m.l) / (width - m.l - m.r) * (xs.length - 1));
      i = Math.max(0, Math.min(xs.length - 1, i));
      cross.setAttribute("x1", sx(xs[i])); cross.setAttribute("x2", sx(xs[i])); cross.setAttribute("opacity", 0.6);
      showTip(e, `<b>${xs[i] > 0 ? "+" : ""}${xs[i]}s</b><br>` + series.map((s) =>
        `<span class="sw" style="background:${s.color}"></span>${s.name}: <b>${fmtPct(s.med[i])}</b>` +
        (opt.noBand ? "" : ` <span class="muted">(${fmtPct(s.lo[i])} … ${fmtPct(s.hi[i])})</span>`)).join("<br>"));
    });
    hit.addEventListener("mouseleave", () => { cross.setAttribute("opacity", 0); hideTip(); });
  }

  /** Diverging buy(up)/sell(down) bars per bucket. xs = bucket starts (s) */
  function flow(container, xs, buy, sell, opt = {}) {
    const H = opt.height || 160, m = { l: 52, r: 12, t: 8, b: 26 };
    const { svg, width } = svgFor(container, H);
    const hi = Math.max(1e-9, ...buy, ...sell);
    const sy = (v) => m.t + (H - m.t - m.b) * (0.5 - v / (2 * hi));
    const step = xs.length > 1 ? xs[1] - xs[0] : 5;
    const span0 = xs[0], span1 = xs[xs.length - 1] + step;
    const sx = (v) => m.l + (width - m.l - m.r) * (v - span0) / (span1 - span0);
    const bw = (width - m.l - m.r) / xs.length;
    el("line", { x1: m.l, x2: width - m.r, y1: sy(0), y2: sy(0), class: "zero" }, svg);
    [hi, -hi].forEach((t) => el("text", { x: m.l - 6, y: sy(t) + 4, "text-anchor": "end" }, svg).textContent = fmtShort(Math.abs(t)));
    xs.forEach((x, i) => {
      const X = sx(x) + 1, w = Math.max(1, bw - 2);
      if (buy[i] > 0) el("path", { d: barPath(X, sy(0), w, sy(buy[i])), fill: css("--buy") }, svg);
      if (sell[i] > 0) el("path", { d: barPath(X, sy(0), w, sy(-sell[i])), fill: css("--sell") }, svg);
      const hit = el("rect", { x: sx(x), y: m.t, width: bw, height: H - m.t - m.b, fill: "transparent" }, svg);
      hit.addEventListener("mousemove", (e) => showTip(e, `<b>${x >= 0 ? "+" : ""}${x}s … ${x + step}s</b><br>` +
        `<span class="sw" style="background:${css("--buy")}"></span>buy SOL: <b>${fmtShort(buy[i])}</b><br>` +
        `<span class="sw" style="background:${css("--sell")}"></span>sell SOL: <b>${fmtShort(sell[i])}</b>` +
        (opt.counts ? `<br>trades: <b>${fmtShort(opt.counts[i])}</b>` : "")));
      hit.addEventListener("mouseleave", hideTip);
      if (x % 30 === 0) el("text", { x: sx(x), y: H - 8, "text-anchor": "middle" }, svg).textContent = (x > 0 ? "+" : "") + x + "s";
    });
    el("line", { x1: sx(0), x2: sx(0), y1: m.t, y2: H - m.b, stroke: css("--text-secondary"), "stroke-dasharray": "3 3" }, svg);
  }

  function fmtShort(v) {
    if (v == null || !isFinite(v)) return "–";
    const a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toFixed(1) + "B";
    if (a >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (a >= 1e4) return (v / 1e3).toFixed(0) + "k";
    if (a >= 1e3) return (v / 1e3).toFixed(1) + "k";
    if (a >= 100) return v.toFixed(0);
    if (a >= 1) return v.toFixed(2).replace(/\.?0+$/, "");
    if (a === 0) return "0";
    if (a >= 0.001) return v.toFixed(3).replace(/\.?0+$/, "");
    return v.toPrecision(2);
  }
  function fmtPct(v, d = 1) { return v == null || !isFinite(v) ? "–" : (v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%"; }

  window.Charts = { bars, grouped, scatter, bands, flow, showTip, hideTip, fmtShort, fmtPct, css };
})();
