/* CostLens charts: small dependency-free SVG renderer. Values arrive as integer cents. */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function s(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs || {}) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function palette() {
    const cs = getComputedStyle(document.documentElement);
    const p = [];
    for (let i = 1; i <= 8; i++) p.push(cs.getPropertyValue("--c" + i).trim() || "#888");
    return { p, other: cs.getPropertyValue("--c-other").trim() || "#aaa" };
  }
  function colorFor(i, key) {
    const pal = palette();
    return key === "Other" ? pal.other : pal.p[i % pal.p.length];
  }
  // The currency charts are drawn in. AWS is always USD; the Azure workspace sets its billing currency (often INR).
  const CURRENCIES = { USD: ["$", "en-US"], INR: ["₹", "en-IN"], EUR: ["€", "en-IE"], GBP: ["£", "en-GB"], JPY: ["¥", "ja-JP"] };
  let unit = CURRENCIES.USD;
  function setCurrency(code) { unit = CURRENCIES[code] || [(code || "USD") + " ", "en-US"]; }
  function money(cents, compact) {
    const v = cents / 100;
    const sign = v < 0 ? "-" : "";
    const a = Math.abs(v), sym = unit[0];
    if (compact) {
      if (unit === CURRENCIES.INR && a >= 1e7) return sign + sym + (a / 1e7).toFixed(a >= 1e8 ? 0 : 1) + "Cr";
      if (unit === CURRENCIES.INR && a >= 1e5) return sign + sym + (a / 1e5).toFixed(a >= 1e6 ? 0 : 1) + "L";
      if (a >= 1e6) return sign + sym + (a / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M";
      if (a >= 1e3) return sign + sym + (a / 1e3).toFixed(a >= 1e4 ? 0 : 1) + "k";
      return sign + sym + (a === 0 ? "0" : a.toFixed(a >= 10 ? 0 : 2));
    }
    return sign + sym + a.toLocaleString(unit[1], { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function bucketLabel(b, long) {
    if (b === "total") return "Total";
    const parts = b.split("-");
    if (parts.length === 2) return MONTHS[+parts[1] - 1] + " " + parts[0];
    const d = +parts[2], m = MONTHS[+parts[1] - 1];
    return long ? d + " " + m + " " + parts[0] : d + " " + m;
  }
  function niceTicks(min, max, count) {
    if (min === max) { max = min + 100; }
    const span = max - min;
    const raw = span / count;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const norm = raw / mag;
    const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v));
    return { lo, hi, ticks };
  }
  function truncate(t, n) { return t.length > n ? t.slice(0, n - 1) + "…" : t; }

  const tip = () => document.getElementById("chartTip");
  function showTip(evt, title, rows, total) {
    const t = tip();
    if (!t) return;
    t.textContent = "";
    const h = document.createElement("div");
    h.className = "tt-h";
    h.textContent = title;
    t.appendChild(h);
    rows.forEach(r => {
      const row = document.createElement("div");
      row.className = "tt-r";
      const l = document.createElement("span");
      const sw = document.createElement("i");
      sw.style.background = r.color;
      l.appendChild(sw);
      l.appendChild(document.createTextNode(truncate(r.name, 30)));
      const v = document.createElement("span");
      v.textContent = money(r.value);
      row.appendChild(l); row.appendChild(v);
      t.appendChild(row);
    });
    if (total !== undefined) {
      const row = document.createElement("div");
      row.className = "tt-r";
      row.style.borderTop = "1px solid rgba(127,127,127,.4)";
      row.style.marginTop = "3px";
      row.style.paddingTop = "3px";
      const l = document.createElement("span"); l.textContent = "Total";
      const v = document.createElement("span"); v.textContent = money(total);
      row.appendChild(l); row.appendChild(v); t.appendChild(row);
    }
    t.hidden = false;
    const x = Math.min(evt.clientX + 14, window.innerWidth - t.offsetWidth - 8);
    const y = Math.min(evt.clientY + 14, window.innerHeight - t.offsetHeight - 8);
    t.style.left = x + "px";
    t.style.top = y + "px";
  }
  function hideTip() { const t = tip(); if (t) t.hidden = true; }

  function axes(svg, W, H, m, scaleY, ticks) {
    const g = s("g", { class: "grid" }, svg);
    ticks.forEach(v => {
      const y = scaleY(v);
      s("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, class: v === 0 ? "zero" : "" }, g);
      const t = s("text", { x: m.l - 8, y: y + 4, "text-anchor": "end" }, svg);
      t.textContent = money(v, true);
    });
  }

  function vertical(container, result, type, options) {
    options = options || {};
    const W = Math.max(320, container.clientWidth || 640), H = 260;
    const m = { l: 56, r: 12, t: 12, b: 26 };
    const buckets = result.buckets;
    const series = type === "bar" && result.series.length > 1
      ? [{ key: "Total", name: "Total", values_cents: result.bucket_totals_cents }]
      : result.series;
    let lo = 0, hi = 0;
    buckets.forEach((_, i) => {
      let pos = 0, neg = 0;
      series.forEach(se => {
        const v = se.values_cents[i];
        if (type === "line") { lo = Math.min(lo, v); hi = Math.max(hi, v); }
        else if (v >= 0) pos += v; else neg += v;
      });
      if (type !== "line") { hi = Math.max(hi, pos); lo = Math.min(lo, neg); }
    });
    const nt = niceTicks(lo, hi, 4);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": result.title || "Cost chart" });
    const sy = v => m.t + (H - m.t - m.b) * (1 - (v - nt.lo) / (nt.hi - nt.lo || 1));
    axes(svg, W, H, m, sy, nt.ticks);
    const n = buckets.length;
    const bw = (W - m.l - m.r) / n;
    const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - m.l) / 64))));
    buckets.forEach((b, i) => {
      if (i % step !== 0) return;
      const t = s("text", { x: m.l + bw * i + bw / 2, y: H - 8, "text-anchor": "middle" }, svg);
      t.textContent = bucketLabel(b);
    });
    const colors = series.map((se, i) => colorFor(i, se.key));
    if (type === "line") {
      series.forEach((se, si) => {
        const pts = se.values_cents.map((v, i) => `${m.l + bw * i + bw / 2},${sy(v)}`).join(" ");
        s("polyline", { points: pts, fill: "none", stroke: colors[si], "stroke-width": 2, "stroke-linejoin": "round" }, svg);
        if (n <= 40) se.values_cents.forEach((v, i) => s("circle", { cx: m.l + bw * i + bw / 2, cy: sy(v), r: 2.5, fill: colors[si] }, svg));
      });
    } else {
      const gap = Math.min(6, bw * 0.22);
      buckets.forEach((_, i) => {
        let pos = 0, neg = 0;
        series.forEach((se, si) => {
          const v = se.values_cents[i];
          if (!v) return;
          let y0, y1;
          if (v >= 0) { y0 = sy(pos); pos += v; y1 = sy(pos); } else { y1 = sy(neg); neg += v; y0 = sy(neg); }
          s("rect", { x: m.l + bw * i + gap / 2, y: Math.min(y0, y1), width: Math.max(1, bw - gap),
                      height: Math.max(0.5, Math.abs(y0 - y1)), fill: colors[si], rx: n > 45 ? 0 : 2 }, svg);
        });
      });
    }
    if (options.usual > 0) {
      // The usual day: the middle of all daily totals.
      const y = sy(options.usual);
      s("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, class: "usual" }, svg);
      const t = s("text", { x: m.l + 4, y: y - 5, class: "usual-label" }, svg);
      t.textContent = "Usual day " + money(options.usual, true);
    }
    const mark = options.mark ? buckets.indexOf(options.mark) : -1;
    if (mark >= 0) {
      const x = m.l + bw * mark + bw / 2, y = sy(result.bucket_totals_cents[mark]);
      const right = x > W - 120;
      const t = s("text", { x: right ? x - bw / 2 - 3 : x + bw / 2 + 3, y: Math.max(m.t + 9, y + 8), "text-anchor": right ? "end" : "start", class: "mark-label" }, svg);
      t.textContent = bucketLabel(options.mark) + " · " + money(result.bucket_totals_cents[mark], true);
    }
    const hover = s("g", {}, svg);
    buckets.forEach((b, i) => {
      const r = s("rect", { x: m.l + bw * i, y: m.t, width: bw, height: H - m.t - m.b, fill: "transparent" }, hover);
      const on = e => {
        const rows = series.map((se, si) => ({ name: se.name, value: se.values_cents[i], color: colors[si] }))
          .filter(x => x.value !== 0);
        showTip(e, bucketLabel(b, true), rows, series.length > 1 ? (result.bucket_totals_cents || [])[i] : undefined);
      };
      r.addEventListener("pointermove", on);
      r.addEventListener("pointerdown", on);
      r.addEventListener("pointerleave", hideTip);
      if (options.onBucket) {
        r.setAttribute("class", "hit");
        r.addEventListener("click", () => { hideTip(); options.onBucket(b); });
      }
    });
    container.appendChild(svg);
    return { colors, series };
  }

  function horizontal(container, rows, opts) {
    // rows: [{name, value, color}] ; opts.diverging for +/- bars around zero
    const W = Math.max(320, container.clientWidth || 640);
    const labelW = Math.min(230, Math.max(110, W * 0.32));
    const rowH = 28, H = rows.length * rowH + 30;
    const m = { l: labelW, r: opts.shares ? 104 : 70, t: 8, b: 22 };
    let lo = 0, hi = 0;
    rows.forEach(r => { lo = Math.min(lo, r.value); hi = Math.max(hi, r.value); });
    const nt = niceTicks(lo, hi, 4);
    const sx = v => m.l + (W - m.l - m.r) * ((v - nt.lo) / (nt.hi - nt.lo || 1));
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "Breakdown chart" });
    const g = s("g", { class: "grid" }, svg);
    nt.ticks.forEach(v => {
      s("line", { x1: sx(v), x2: sx(v), y1: m.t, y2: H - m.b, class: v === 0 ? "zero" : "" }, g);
      const t = s("text", { x: sx(v), y: H - 6, "text-anchor": "middle" }, svg);
      t.textContent = money(v, true);
    });
    rows.forEach((r, i) => {
      const y = m.t + i * rowH;
      const t = s("text", { x: m.l - 10, y: y + rowH / 2 + 4, "text-anchor": "end" }, svg);
      t.textContent = truncate(r.name, Math.floor(labelW / 7));
      const x0 = sx(Math.min(0, r.value)), x1 = sx(Math.max(0, r.value));
      const color = opts.diverging ? (r.value >= 0 ? "var(--up)" : "var(--down)") : r.color;
      const bar = s("rect", { x: x0, y: y + 5, width: Math.max(1, x1 - x0), height: rowH - 10, rx: 3, fill: color }, svg);
      const v = s("text", { x: r.value >= 0 ? x1 + 6 : x0 - 6, y: y + rowH / 2 + 4, "text-anchor": r.value >= 0 ? "start" : "end" }, svg);
      v.textContent = (opts.diverging && r.value > 0 ? "+" : "") + money(r.value, true) + (opts.shares && r.share ? ` · ${Math.round(Number(r.share))}%` : "");
      const on = e => showTip(e, r.name, [{ name: opts.valueLabel || "Cost", value: r.value, color }]);
      bar.addEventListener("pointermove", on);
      bar.addEventListener("pointerdown", on);
      bar.addEventListener("pointerleave", hideTip);
      if (opts.onSelect && opts.canSelect(r.key)) {
        // The whole row opens the item, by mouse, touch or keyboard.
        const hit = s("rect", { x: 0, y, width: W, height: rowH, fill: "transparent", class: "hit", tabindex: 0, role: "button", "aria-label": `Open ${r.name}, ${money(r.value)}` }, svg);
        const open = () => { hideTip(); opts.onSelect(r.key, r.name); };
        hit.addEventListener("pointermove", on);
        hit.addEventListener("pointerleave", hideTip);
        hit.addEventListener("click", open);
        hit.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
      }
    });
    if (opts.onSelect) svg.setAttribute("role", "group");
    container.appendChild(svg);
  }

  // A clickable area that also works from the keyboard.
  function opener(svg, box, label, on, open) {
    const hit = s("rect", Object.assign({ fill: "transparent" }, box, open ? { class: "hit", tabindex: 0, role: "button", "aria-label": label } : {}), svg);
    hit.addEventListener("pointermove", on);
    hit.addEventListener("pointerdown", on);
    hit.addEventListener("pointerleave", hideTip);
    if (open) {
      hit.addEventListener("click", () => { hideTip(); open(); });
      hit.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); hideTip(); open(); } });
    }
  }

  // One row per group, one cell per day. Each row is shaded against its own highest day, so a small service shows its pattern too.
  function heatmap(container, result, opts) {
    const rows = result.series.filter(x => x.values_cents.some(v => v > 0)), n = result.buckets.length;
    const W = Math.max(320, container.clientWidth || 640), left = Math.min(150, W * 0.28), rowH = 26, H = rows.length * rowH + 26, cw = (W - left - 6) / n;
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": (result.title || "Cost") + ", heatmap" });
    const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - left) / 64))));
    result.buckets.forEach((b, i) => { if (i % step === 0) s("text", { x: left + cw * i + cw / 2, y: H - 6, "text-anchor": "middle" }, svg).textContent = bucketLabel(b); });
    rows.forEach((r, j) => {
      const high = Math.max(...r.values_cents), y = j * rowH;
      s("text", { x: left - 8, y: y + rowH / 2 + 4, "text-anchor": "end" }, svg).textContent = truncate(r.name, Math.floor(left / 7));
      r.values_cents.forEach((v, i) => {
        const b = result.buckets[i], box = { x: left + cw * i + 1, y: y + 1, width: Math.max(1, cw - 2), height: rowH - 2, rx: 3 };
        s("rect", Object.assign({ fill: "var(--surface-2)" }, box), svg);
        if (v > 0) s("rect", Object.assign({ fill: "var(--c1)", "fill-opacity": (0.12 + 0.88 * v / high).toFixed(3), class: "heat" }, box), svg);
        const on = e => showTip(e, bucketLabel(b, true), [{ name: r.name, value: v, color: "var(--c1)" }]);
        const hit = s("rect", Object.assign({ fill: "transparent", class: opts.onBucket ? "hit" : "" }, box), svg);
        hit.addEventListener("pointermove", on);
        hit.addEventListener("pointerdown", on);
        hit.addEventListener("pointerleave", hideTip);
        if (opts.onBucket) hit.addEventListener("click", () => { hideTip(); opts.onBucket(b); });
      });
    });
    container.appendChild(svg);
    const key = document.createElement("p");
    key.className = "heat-key";
    const scale = document.createElement("span");
    scale.append("Low", document.createElement("i"), "High");
    key.append(scale, "Each row is shaded against its own highest day.");
    container.appendChild(key);
  }

  // Squarified rectangles: areas are exact, and shapes stay close to square so labels fit.
  function squares(items, box) {
    const out = [], total = items.reduce((a, x) => a + x.value, 0), scale = box.w * box.h / total;
    let rest = items.map(x => Object.assign({ area: x.value * scale }, x)), { x, y, w, h } = box;
    const worst = (row, side) => { const sum = row.reduce((a, r) => a + r.area, 0); return Math.max(...row.map(r => Math.max(side * side * r.area / (sum * sum), sum * sum / (side * side * r.area)))); };
    while (rest.length) {
      const side = Math.min(w, h), row = [rest[0]];
      while (row.length < rest.length && worst(row.concat(rest[row.length]), side) <= worst(row, side)) row.push(rest[row.length]);
      const depth = row.reduce((a, r) => a + r.area, 0) / side;
      let at = 0;
      row.forEach(r => {
        const long = r.area / depth;
        out.push(w >= h ? { item: r, x, y: y + at, w: depth, h: long } : { item: r, x: x + at, y, w: long, h: depth });
        at += long;
      });
      if (w >= h) { x += depth; w -= depth; } else { y += depth; h -= depth; }
      rest = rest.slice(row.length);
    }
    return out;
  }
  function treemap(container, result, opts) {
    const all = result.series.map(x => ({ key: x.key, name: x.name, share: x.share_pct, value: Math.round(Number(x.total) * 100) }));
    const items = all.filter(x => x.value > 0).sort((a, b) => b.value - a.value), below = all.filter(x => x.value < 0);
    const W = Math.max(320, container.clientWidth || 640), H = 260;
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": (result.title || "Cost") + ", treemap" });
    if (items.length) squares(items, { x: 0, y: 0, w: W, h: H }).forEach(({ item, x, y, w, h }) => {
      const rest = item.key === "Other", color = rest ? "var(--c-other)" : "var(--accent)", box = { x: x + 1, y: y + 1, width: Math.max(0.5, w - 2), height: Math.max(0.5, h - 2), rx: 3 };
      s("rect", Object.assign({ fill: color }, box), svg);
      if (w > 64 && h > 40) {
        const fits = Math.floor((w - 14) / 7), short = money(item.value, true), full = short + (item.share ? ` · ${Math.round(Number(item.share))}%` : "");
        s("text", { x: x + 9, y: y + 20, class: "tree-name" + (rest ? " rest" : "") }, svg).textContent = truncate(item.name, fits);
        s("text", { x: x + 9, y: y + 36, class: "tree-value" + (rest ? " rest" : "") }, svg).textContent = full.length <= fits ? full : short;
      }
      const on = e => showTip(e, item.name, [{ name: "Cost", value: item.value, color }]);
      opener(svg, box, `Open ${item.name}, ${money(item.value)}`, on, opts.onSelect && opts.canSelect(item.key) ? () => opts.onSelect(item.key, item.name) : null);
    });
    container.appendChild(svg);
    if (below.length) {
      const note = document.createElement("p");
      note.className = "heat-key";
      note.textContent = `Not drawn, because the amount is below zero: ${below.map(x => `${x.name} ${money(x.value)}`).join(", ")}.`;
      container.appendChild(note);
    }
  }

  // From the total before, through each change, to the total now.
  function waterfall(container, result, opts) {
    const cents = usd => Math.round(Number(usd) * 100), start = cents(result.baseline.total), end = cents(result.current.total);
    let at = start;
    const steps = foldRows(result.rows).map(r => { const from = at; at += r.delta_cents; return { key: r.key, name: r.name, from, to: at, delta: r.delta_cents }; });
    const bars = [{ name: "Before", from: 0, to: start, whole: true }, ...steps, { name: "Now", from: 0, to: end, whole: true }];
    const W = Math.max(320, container.clientWidth || 640), labelW = Math.min(230, Math.max(110, W * 0.32)), rowH = 28, H = bars.length * rowH + 30, m = { l: labelW, r: 76, t: 8, b: 22 };
    const nt = niceTicks(Math.min(0, ...bars.map(b => Math.min(b.from, b.to))), Math.max(0, ...bars.map(b => Math.max(b.from, b.to))), 4);
    const sx = v => m.l + (W - m.l - m.r) * ((v - nt.lo) / (nt.hi - nt.lo || 1));
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": "Change by " + result.group_label + ", waterfall" });
    const g = s("g", { class: "grid" }, svg);
    nt.ticks.forEach(v => {
      s("line", { x1: sx(v), x2: sx(v), y1: m.t, y2: H - m.b, class: v === 0 ? "zero" : "" }, g);
      s("text", { x: sx(v), y: H - 6, "text-anchor": "middle" }, svg).textContent = money(v, true);
    });
    bars.forEach((b, i) => {
      const y = m.t + i * rowH, x0 = sx(Math.min(b.from, b.to)), x1 = sx(Math.max(b.from, b.to));
      const color = b.whole ? "var(--c-other)" : b.delta > 0 ? "var(--up)" : "var(--down)", value = b.whole ? b.to : b.delta;
      s("text", { x: m.l - 10, y: y + rowH / 2 + 4, "text-anchor": "end" }, svg).textContent = truncate(b.name, Math.floor(labelW / 7));
      s("rect", { x: x0, y: y + 5, width: Math.max(1.5, x1 - x0), height: rowH - 10, rx: 2, fill: color }, svg);
      if (i < bars.length - 1) s("line", { x1: sx(b.to), x2: sx(b.to), y1: y + rowH - 5, y2: y + rowH + 5, class: "join" }, svg);
      s("text", { x: x1 + 6, y: y + rowH / 2 + 4 }, svg).textContent = (!b.whole && value > 0 ? "+" : "") + money(value, true);
      const on = e => showTip(e, b.name, [{ name: b.whole ? "Total" : "Change", value, color }]);
      opener(svg, { x: 0, y, width: W, height: rowH }, `Open ${b.name}, change ${money(value)}`, on, !b.whole && opts.onSelect && opts.canSelect(b.key) ? () => opts.onSelect(b.key, b.name) : null);
    });
    container.appendChild(svg);
  }

  // The month as a running total: billed days, then the average day repeated to the end of the month.
  function pace(container, month) {
    container.textContent = "";
    const W = Math.max(320, container.clientWidth || 640), H = 260, m = { l: 56, r: 14, t: 20, b: 26 };
    const sums = []; month.values.reduce((a, v) => { sums.push(a + v); return a + v; }, 0);
    const now = sums[sums.length - 1], nt = niceTicks(Math.min(0, ...sums), Math.max(now, month.end, month.target || 0), 4);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Running total ${money(now)}, about ${money(month.end)} at the end of the month` + (month.target ? `, target ${money(month.target)}` : "") });
    const sx = d => m.l + (W - m.l - m.r) * (d - 1) / (month.days - 1), sy = v => m.t + (H - m.t - m.b) * (1 - (v - nt.lo) / (nt.hi - nt.lo || 1));
    axes(svg, W, H, m, sy, nt.ticks);
    for (let d = 1; d <= month.days; d += W < 480 ? 7 : 5) s("text", { x: sx(d), y: H - 8, "text-anchor": sx(d) > W - 34 ? "end" : "middle" }, svg).textContent = `${d} ${month.name}`;
    const days = month.at, last = days[days.length - 1];
    const line = days.map((d, i) => `${sx(d)},${sy(sums[i])}`);
    s("polygon", { points: [`${sx(days[0])},${sy(0)}`, ...line, `${sx(last)},${sy(0)}`].join(" "), fill: "var(--c1)", "fill-opacity": 0.14 }, svg);
    s("polyline", { points: line.join(" "), fill: "none", stroke: "var(--c1)", "stroke-width": 2.5, "stroke-linejoin": "round" }, svg);
    s("line", { x1: sx(last), y1: sy(now), x2: sx(month.days), y2: sy(month.end), class: "ahead" }, svg);
    s("circle", { cx: sx(last), cy: sy(now), r: 4, fill: "var(--c1)" }, svg);
    s("text", { x: W - m.r, y: Math.max(12, sy(month.end) - 8), "text-anchor": "end", class: "mark-label" }, svg).textContent = "≈ " + money(month.end, true);
    if (month.target) {
      const y = sy(month.target);
      s("line", { x1: m.l, x2: W - m.r, y1: y, y2: y, class: "target" }, svg);
      s("text", { x: m.l + 4, y: y - 5, class: "usual-label" }, svg).textContent = "Target " + money(month.target, true);
    }
    const on = e => {
      const box = svg.getBoundingClientRect(), d = Math.max(1, Math.min(month.days, Math.round(1 + (month.days - 1) * ((e.clientX - box.left) * W / box.width - m.l) / (W - m.l - m.r))));
      const i = days.indexOf(d);
      if (i >= 0) showTip(e, `${d} ${month.name}`, [{ name: "That day", value: month.values[i], color: "var(--c1)" }], sums[i]);
      else if (d > last) showTip(e, `${d} ${month.name}, at this pace`, [{ name: "Running total", value: Math.round(now + (month.end - now) * (d - last) / (month.days - last)), color: "var(--c-other)" }]);
      else hideTip();
    };
    const hit = s("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }, svg);
    hit.addEventListener("pointermove", on);
    hit.addEventListener("pointerdown", on);
    hit.addEventListener("pointerleave", hideTip);
    container.appendChild(svg);
  }

  function legend(container, series, colors) {
    if (!series || series.length < 2) return;
    const lg = document.createElement("div");
    lg.className = "legend";
    series.forEach((se, i) => {
      const it = document.createElement("span");
      const sw = document.createElement("i");
      sw.style.background = colors[i];
      it.appendChild(sw);
      it.appendChild(document.createTextNode(se.name));
      lg.appendChild(it);
    });
    container.appendChild(lg);
  }

  // Keep the largest series and add the rest to Other, so a stacked chart stays readable. Totals do not change.
  function fold(result, keep) {
    const named = result.series.filter(x => x.key !== "Other");
    if (named.length <= keep + 1) return result;
    const rest = result.series.filter(x => x.key === "Other").concat(named.slice(keep));
    const sum = i => rest.reduce((a, x) => a + x.values_cents[i], 0);
    const other = { key: "Other", name: "Other", values_cents: result.buckets.map((_, i) => sum(i)) };
    return Object.assign({}, result, { series: named.slice(0, keep).concat([other]) });
  }
  // Changes too small to see become one row. The sum of the rows does not change.
  function foldRows(rows) {
    const named = rows.filter(r => r.key !== "Other"), big = Math.max(...named.map(r => Math.abs(r.delta_cents)), 0);
    const shown = named.filter((r, i) => i < 3 ? r.delta_cents !== 0 : Math.abs(r.delta_cents) >= big * 0.02);
    const rest = rows.filter(r => !shown.includes(r)), total = rest.reduce((a, r) => a + r.delta_cents, 0);
    const count = rest.reduce((a, r) => a + (r.other_count || 1), 0);
    return rest.length && total !== 0 ? shown.concat([{ key: "Other", name: `Other (${count} more)`, delta_cents: total }]) : shown;
  }

  function render(container, result, chartType, options) {
    container.textContent = "";
    hideTip();
    const type = chartType || result.chart;
    const plot = document.createElement("div");
    plot.className = "chart-wrap";
    container.appendChild(plot);
    if (type === "waterfall" && result.kind === "variance") { waterfall(plot, result, options || {}); return; }
    if (type === "treemap") { treemap(plot, result, options || {}); return; }
    if (type === "heatmap") { heatmap(plot, result, options || {}); return; }
    if (result.kind === "variance") {
      horizontal(plot, foldRows(result.rows).map(r => ({ key: r.key, name: r.name, value: r.delta_cents })),
                 { ...options, diverging: true, valueLabel: "Change", label: "Change by " + result.group_label });
      return;
    }
    if (type === "table") { container.removeChild(plot); return; }
    if (type === "hbar" || result.buckets.length === 1) {
      horizontal(plot, result.series.map((se, i) => ({ key: se.key, name: se.name, value: Math.round(Number(se.total) * 100),
                                                     share: se.share_pct, color: colorFor(options && options.mono ? 0 : i, se.key) })), { ...options, label: result.title });
      return;
    }
    const out = vertical(plot, result, type === "stacked" || type === "bar" || type === "line" ? type : "stacked", options);
    if (type !== "bar") legend(container, out.series, out.colors);
  }

  window.CostCharts = { render, pace, squares, fold, money, setCurrency, bucketLabel, colorFor, hideTip };
})();
