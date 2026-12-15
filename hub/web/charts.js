/* PersonOS Studio · zero-dependency SVG charts (shared Cartesian frame + rAF-cached readouts). */
(function (global) {
  "use strict";

  const UI = global.PersonOSUI;
  const { esc, isNum, clamp, num, fmtCompactCny, CAT_COLORS } = UI;

  const PALETTE = ["var(--tint)", "var(--green)", "var(--orange)", "var(--purple)", "var(--teal)", "var(--pink)", "var(--indigo)", "var(--yellow)", "var(--gray)"];
  const colorAt = (i) => PALETTE[i % PALETTE.length];
  const numOrNull = (v) => (isNum(v) ? Number(v) : null);
  const widthOf = (el, fallback = 640) => Math.max(240, Math.round(el.clientWidth || fallback));
  const pathOf = (pts) => pts.map((p, i) => `${i ? "L" : "M"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join("");
  const areaOf = (pts, baseY, color) => (pts.length > 1 ? `<path d="${pathOf(pts)}L${pts[pts.length - 1].x.toFixed(1)},${baseY.toFixed(1)}L${pts[0].x.toFixed(1)},${baseY.toFixed(1)}Z" style="fill:${color};opacity:.12"/>` : "");
  const legendHtml = (items) => (items.length ? `<div class="legend">${items.map((it) => `<span class="legend-item"><i class="legend-swatch${it.dashed ? " is-dashed" : ""}" style="--c:${it.color}"></i>${esc(it.label)}</span>`).join("")}</div>` : "");

  function parseTarget(raw) {
    if (raw == null || raw === "") return null;
    const parts = String(raw).split(/\s*[–~～-]\s*/).map(Number).filter(Number.isFinite);
    if (!parts.length) return null;
    const lo = Math.min(...parts), hi = Math.max(...parts);
    return { lo, hi, mid: (lo + hi) / 2, label: String(raw) };
  }

  function niceDomain(min, max, count = 4) {
    let lo0 = min, hi0 = max === min ? max + 1 : max;
    if (lo0 === max) lo0 -= 1;
    const raw = (hi0 - lo0) / count;
    const p = raw > 0 ? 10 ** Math.floor(Math.log10(raw)) : 1, f = raw / p;
    const step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
    const lo = Math.floor(lo0 / step) * step, hi = Math.ceil(hi0 / step) * step, ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Number(v.toFixed(6)));
    return { lo, hi, ticks, step };
  }

  const fmtTick = (v, step) => (step >= 1 || Math.abs(v) >= 100 ? Math.round(v).toLocaleString("zh-CN") : v.toFixed(step >= 0.1 ? 1 : 2));

  /* ---------- shared Cartesian frame + rAF-throttled, reflow-free hover readout ---------- */
  function renderAxisSvg(host, { W, H, pad, yTicks, fmtY, yOf, xTicks = [], refs = [], marks, dotColors = [], ariaLabel, hitAria, hitExtraH = 0, legend = [] }) {
    const innerW = W - pad.left - pad.right, innerH = H - pad.top - pad.bottom;
    const grid = yTicks.map((t) => {
      const y = yOf(t).toFixed(1);
      return `<line class="chart-grid" x1="${pad.left}" x2="${W - pad.right}" y1="${y}" y2="${y}"/><text class="chart-axis" x="${pad.left - 8}" y="${(Number(y) + 4).toFixed(1)}" text-anchor="end">${esc(fmtY(t))}</text>`;
    }).join("");
    const refSvg = refs.map((r) => {
      const y = yOf(r.y).toFixed(1);
      return `<line class="chart-ref" x1="${pad.left}" x2="${W - pad.right}" y1="${y}" y2="${y}" style="stroke:${r.color}"/>${r.label ? `<text class="chart-ref-label" x="${W - pad.right - 2}" y="${(Number(y) - 5).toFixed(1)}" text-anchor="end" style="fill:${r.color}">${esc(r.label)}</text>` : ""}`;
    }).join("");
    const xSvg = xTicks.map(({ x, label }) => {
      const anchor = x - pad.left < 20 ? "start" : W - pad.right - x < 20 ? "end" : "middle";
      return `<text class="chart-axis" x="${x.toFixed(1)}" y="${H - 6}" text-anchor="${anchor}">${esc(label)}</text>`;
    }).join("");
    const dots = dotColors.map((c) => `<circle class="chart-dot" r="4.5" cx="-10" cy="-10" style="fill:${c}"/>`).join("");
    host.innerHTML = `<svg class="chart-svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(ariaLabel)}">${grid}${refSvg}${marks}${xSvg}<line class="chart-cross" x1="0" x2="0" y1="${pad.top}" y2="${pad.top + innerH}"/>${dots}<rect class="chart-hit" x="${pad.left}" y="${pad.top}" width="${innerW}" height="${innerH + hitExtraH}" tabindex="0" aria-label="${esc(hitAria || "用左右方向键查看数值")}"/></svg><div class="chart-tip" role="status"></div>${legendHtml(legend)}`;
    return host.querySelector("svg");
  }

  function attachReadout(host, svg, { count, xOf, top, describe, onSelect }) {
    const tip = host.querySelector(".chart-tip"), cross = svg.querySelector(".chart-cross"), hit = svg.querySelector(".chart-hit");
    const dots = Array.from(svg.querySelectorAll(".chart-dot"));
    const xs = Array.from({ length: count }, (_, i) => xOf(i));
    let idx = count - 1, shown = -1, svgLeft = 0, hostLeft = 0, hostW = 0, tipW = 160, raf = 0, pendingX = null;

    const measure = () => {
      const sr = svg.getBoundingClientRect(), hr = host.getBoundingClientRect();
      svgLeft = sr.left; hostLeft = hr.left; hostW = host.clientWidth || sr.width;
    };
    const nearest = (x) => {
      let lo = 0, hi = count - 1;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (xs[mid] < x) lo = mid + 1; else hi = mid; }
      return lo > 0 && Math.abs(xs[lo - 1] - x) < Math.abs(xs[lo] - x) ? lo - 1 : lo;
    };
    const show = (i, clientX) => {
      const next = clamp(i, 0, count - 1);
      if (!hostW) measure();
      if (next !== shown) {
        shown = idx = next;
        const x = xs[next].toFixed(1), info = describe(next);
        cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.style.opacity = "1";
        dots.forEach((dot, k) => {
          const p = info.dots && info.dots[k];
          if (p) { dot.setAttribute("cx", x); dot.setAttribute("cy", p.y.toFixed(1)); dot.style.opacity = "1"; }
          else dot.style.opacity = "0";
        });
        tip.innerHTML = info.html;
        tip.classList.add("is-visible");
        tipW = tip.offsetWidth || tipW;
      }
      const px = clientX != null ? clientX - hostLeft : xs[idx];
      tip.style.left = `${clamp(px > hostW * 0.6 ? px - tipW - 14 : px + 14, 4, Math.max(4, hostW - tipW - 4))}px`;
      tip.style.top = `${top}px`;
    };
    const hide = () => {
      shown = -1;
      cross.style.opacity = "0";
      dots.forEach((d) => { d.style.opacity = "0"; });
      tip.classList.remove("is-visible");
    };
    const onMove = (e) => {
      pendingX = e.clientX;
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (pendingX != null) show(nearest(pendingX - svgLeft), pendingX); });
    };
    svg.addEventListener("pointerenter", measure);
    svg.addEventListener("pointermove", onMove);
    svg.addEventListener("pointerdown", (e) => { measure(); show(nearest(e.clientX - svgLeft), e.clientX); });
    svg.addEventListener("pointerleave", () => { pendingX = null; hide(); });
    if (onSelect) {
      svg.addEventListener("click", (e) => { measure(); onSelect(nearest(e.clientX - svgLeft)); });
      hit.addEventListener("keydown", (e) => { if (e.key === "Enter") onSelect(idx); });
    }
    hit.addEventListener("focus", () => { measure(); show(idx); });
    hit.addEventListener("blur", hide);
    hit.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); show(idx + (e.key === "ArrowRight" ? 1 : -1)); }
    });
  }

  /* ---------- 1. body trend chart ---------- */
  function telemetry(host, { series, metric, range, policy = {}, bodyComposition = {}, goals = {} }) {
    const slice = (series || []).slice(-range);
    if (!slice.length) { host.innerHTML = UI.empty({ icon: "chart", title: "暂无趋势数据" }); return; }
    const thr = policy.readiness_thresholds || {}, sleepRed = numOrNull(thr.sleep_red_hours), sleepAmber = numOrNull(thr.sleep_amber_hours), sleepTarget = numOrNull((goals.sleep || {}).target_hours);
    const sleepRefs = [
      sleepTarget != null && { y: sleepTarget, label: `目标 ${sleepTarget.toFixed(1)} h`, color: "var(--green)" },
      sleepAmber != null && { y: sleepAmber, label: `黄线 ${sleepAmber.toFixed(1)} h`, color: "var(--orange)" },
      sleepRed != null && { y: sleepRed, label: `红线 ${sleepRed.toFixed(1)} h`, color: "var(--red)" },
    ].filter(Boolean);
    const wr = (goals.weight || {}).target_range;
    const tgt = Array.isArray(wr) && wr.length ? parseTarget(wr.length > 1 && wr[0] !== wr[1] ? `${wr[0]}–${wr[1]}` : wr[0]) : parseTarget(bodyComposition.target_weight_kg ?? policy.target_weight_kg);

    const SPECS = {
      hrv_overnight: { label: "夜间 HRV", unit: "ms", kind: "lines", digits: 1, lines: [{ get: (d) => d.hrv_overnight ?? d.hrv, label: "夜间 HRV", color: "var(--indigo)", area: true }] },
      rhr: { label: "静息心率", unit: "bpm", kind: "lines", digits: 0, lines: [{ get: (d) => d.rhr, label: "静息心率", color: "var(--red)", area: true }] },
      sleep_hours: { label: "睡眠时长", unit: "h", kind: "bars", digits: 1, refs: sleepRefs, bar: { get: (d) => d.sleep_hours, label: "睡眠", color: "var(--indigo)" }, colorBy: (v) => (sleepRed != null && v < sleepRed ? "var(--red)" : sleepAmber != null && v < sleepAmber ? "var(--orange)" : "var(--indigo)") },
      sleep_stages: { label: "睡眠分期", unit: "h", kind: "stack", digits: 2, refs: sleepRefs, stacks: [{ key: "deep_hours", label: "深睡", color: "var(--indigo)" }, { key: "core_hours", label: "核心", color: "var(--tint)" }, { key: "rem_hours", label: "REM", color: "var(--teal)" }] },
      weight_kg: { label: "体重", unit: "kg", kind: "lines", digits: 1, refs: tgt ? [{ y: tgt.mid, label: `目标 ${tgt.label} kg`, color: "var(--green)" }] : [], lines: [{ get: (d) => d.weight_kg, label: "体重", color: "var(--purple)", area: true }, { get: (d) => d.lean_mass_kg, label: "瘦体重", color: "var(--teal)" }] },
      tss: { label: "骑行负荷", unit: "TSS", kind: "bars", digits: 0, bar: { get: (d) => d.tss || 0, label: "TSS", color: "var(--orange)" }, marker: (d) => d.strength_count > 0 },
      tdee_kcal: { label: "日消耗", unit: "kcal", kind: "lines", digits: 0, lines: [{ get: (d) => d.tdee_kcal, label: "TDEE", color: "var(--pink)", area: true }] },
      pmc: { label: "体能 · 疲劳 · 状态", unit: "", kind: "pmc", digits: 1, refs: [{ y: 0, label: "状态 0", color: "var(--label-3)" }], lines: [{ get: (d) => d.ctl, label: "体能 CTL", color: "var(--tint)" }, { get: (d) => d.atl, label: "疲劳 ATL", color: "var(--pink)" }], tsb: { get: (d) => d.tsb, label: "状态 TSB" } },
    };
    const spec = SPECS[metric] || SPECS.hrv_overnight;
    const vals = [];
    const push = (v) => { if (isNum(v)) vals.push(Number(v)); };
    slice.forEach((d) => {
      (spec.lines || []).forEach((ln) => push(ln.get(d)));
      if (spec.bar) push(spec.bar.get(d));
      if (spec.tsb) push(spec.tsb.get(d));
      if (spec.stacks) push(spec.stacks.reduce((a, s) => a + (Number(d[s.key]) || 0), 0));
    });
    if (!vals.length) { host.innerHTML = UI.empty({ icon: "chart", title: `这段时间没有${spec.label}记录` }); return; }
    (spec.refs || []).forEach((r) => vals.push(r.y));

    const W = widthOf(host), H = W < 520 ? 200 : 232, pad = { top: 14, right: 12, bottom: 24, left: 38 };
    const innerW = W - pad.left - pad.right, innerH = H - pad.top - pad.bottom, n = slice.length;
    const zeroBased = spec.kind === "bars" || spec.kind === "stack";
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (zeroBased) lo = Math.min(0, lo); else { const sp = Math.max(hi - lo, 1); lo -= sp * 0.12; hi += sp * 0.12; }
    const dom = niceDomain(lo, hi, 4), slotW = innerW / Math.max(n, 1), barW = clamp(slotW * 0.58, 3, 16);
    const xOf = (i) => pad.left + (n === 1 ? innerW / 2 : (i / (n - 1)) * innerW);
    const yOf = (v) => pad.top + innerH - ((v - dom.lo) / (dom.hi - dom.lo || 1)) * innerH;
    const barX = (i) => (n === 1 ? xOf(i) : pad.left + slotW * i + slotW / 2);
    const xAt = zeroBased ? barX : xOf;

    const tickCount = Math.min(W < 520 ? 4 : 6, n), seen = new Set(), xTicks = [];
    for (let k = 0; k < tickCount; k++) {
      const i = Math.round((k / Math.max(tickCount - 1, 1)) * (n - 1));
      if (!seen.has(i)) { seen.add(i); xTicks.push({ x: xAt(i), label: UI.shortDate(slice[i].date) }); }
    }

    let marks = "", dotColors = [];
    if (spec.kind === "bars") {
      marks = slice.map((d, i) => {
        const v = Number(spec.bar.get(d));
        if (!isNum(spec.bar.get(d)) || v <= 0) return "";
        const y = yOf(v), h = Math.max(1.5, yOf(Math.max(0, dom.lo)) - y), color = spec.colorBy ? spec.colorBy(v) : spec.bar.color;
        return `<rect x="${(barX(i) - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${Math.min(3, barW / 2).toFixed(1)}" style="fill:${color}"/>${spec.marker && spec.marker(d) ? `<circle cx="${barX(i).toFixed(1)}" cy="${(y - 6).toFixed(1)}" r="2.6" style="fill:var(--label-2)"/>` : ""}`;
      }).join("");
    } else if (spec.kind === "stack") {
      marks = slice.map((d, i) => {
        let acc = 0;
        return spec.stacks.map((s) => {
          const v = Number(d[s.key]) || 0;
          if (v <= 0) return "";
          const y1 = yOf(acc + v), y0 = yOf(acc); acc += v;
          return `<rect x="${(barX(i) - barW / 2).toFixed(1)}" y="${y1.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, y0 - y1).toFixed(1)}" style="fill:${s.color}"/>`;
        }).join("");
      }).join("");
    } else {
      if (spec.tsb) {
        const y0 = yOf(0), bw = clamp(slotW * 0.5, 2, 10);
        marks += slice.map((d, i) => {
          const v = spec.tsb.get(d);
          if (!isNum(v)) return "";
          const y = yOf(Number(v));
          return `<rect x="${(xOf(i) - bw / 2).toFixed(1)}" y="${Math.min(y, y0).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, Math.abs(y - y0)).toFixed(1)}" rx="1.5" style="fill:${Number(v) >= 0 ? "var(--green)" : "var(--orange)"};opacity:.45"/>`;
        }).join("");
      }
      spec.lines.forEach((ln) => {
        const pts = [];
        slice.forEach((d, i) => { const v = ln.get(d); if (isNum(v)) pts.push({ x: xOf(i), y: yOf(Number(v)) }); });
        if (!pts.length) return;
        const last = pts[pts.length - 1];
        marks += `${ln.area ? areaOf(pts, pad.top + innerH, ln.color) : ""}<path class="chart-line" d="${pathOf(pts)}" style="stroke:${ln.color}"/><circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="3" style="fill:${ln.color}"/>`;
        dotColors.push(ln.color);
      });
    }

    const legend = [
      ...(spec.lines && spec.lines.length > 1 ? spec.lines.map((l) => ({ label: l.label, color: l.color })) : []),
      ...(spec.tsb ? [{ label: "状态为正（恢复）", color: "var(--green)" }, { label: "状态为负（疲劳）", color: "var(--orange)" }] : []),
      ...(spec.stacks ? spec.stacks.map((s) => ({ label: s.label, color: s.color })) : []),
      ...(spec.kind === "bars" && spec.colorBy && (sleepRed != null || sleepAmber != null) ? [{ label: "达标", color: "var(--indigo)" }, { label: "偏少", color: "var(--orange)" }, { label: "过少", color: "var(--red)" }] : []),
      ...(spec.marker ? [{ label: "圆点：当天也练了力量", color: "var(--label-2)" }] : []),
      ...(spec.refs || []).map((r) => ({ label: r.label, color: r.color, dashed: true })),
    ];
    const primaryGet = spec.lines ? spec.lines[0].get : spec.bar ? spec.bar.get : () => null;
    const latest = [...slice].reverse().find((d) => isNum(primaryGet(d)));
    const svg = renderAxisSvg(host, {
      W, H, pad, yTicks: dom.ticks, fmtY: (t) => fmtTick(t, dom.step), yOf, xTicks, refs: spec.refs, marks, dotColors, legend,
      ariaLabel: `${spec.label}，近 ${n} 天${latest ? `，最近 ${num(primaryGet(latest), spec.digits)} ${spec.unit}` : ""}`,
      hitAria: "用左右方向键查看每天的数值",
    });

    const fmtV = (v, digits = spec.digits, unit = spec.unit) => (isNum(v) ? `${Number(v).toFixed(digits)}${unit ? ` ${unit}` : ""}` : "—");
    attachReadout(host, svg, {
      count: n, xOf: xAt, top: pad.top,
      describe: (i) => {
        const d = slice[i], rowsHtml = [], dots = [];
        if (spec.lines) spec.lines.forEach((ln) => { const v = ln.get(d); rowsHtml.push(`<div class="tip-row"><i style="--c:${ln.color}"></i><span>${esc(ln.label)}</span><b>${fmtV(v)}</b></div>`); dots.push(isNum(v) ? { y: yOf(Number(v)) } : null); });
        if (spec.tsb) { const tv = spec.tsb.get(d); rowsHtml.push(`<div class="tip-row"><i style="--c:${Number(tv) >= 0 ? "var(--green)" : "var(--orange)"}"></i><span>${spec.tsb.label}</span><b>${isNum(tv) ? UI.signed(tv, 1) : "—"}</b></div>`); }
        if (spec.bar) {
          const bv = spec.bar.get(d);
          rowsHtml.push(`<div class="tip-row"><i style="--c:${spec.colorBy && isNum(bv) ? spec.colorBy(Number(bv)) : spec.bar.color}"></i><span>${esc(spec.label)}</span><b>${fmtV(bv)}</b></div>`);
          if (metric === "tss" && isNum(d.ride_hours) && d.ride_hours > 0) rowsHtml.push(`<div class="tip-note">骑行 ${esc(UI.duration(d.ride_hours))}${d.strength_count ? " · 也练了力量" : ""}</div>`);
        }
        if (spec.stacks) {
          rowsHtml.push(`<div class="tip-row"><span>总睡眠</span><b>${fmtV(d.sleep_hours, 2, "h")}</b></div>`);
          spec.stacks.forEach((s) => rowsHtml.push(`<div class="tip-row"><i style="--c:${s.color}"></i><span>${esc(s.label)}</span><b>${fmtV(d[s.key], 2, "h")}</b></div>`));
        }
        if (metric === "weight_kg" && isNum(d.body_fat_pct)) rowsHtml.push(`<div class="tip-note">体脂 ${Number(d.body_fat_pct).toFixed(1)}%</div>`);
        return { html: `<div class="tip-head">${esc(UI.dateLong(d.date))}</div>${rowsHtml.join("")}`, dots };
      },
    });
  }

  /* ---------- 2. allocation donut ---------- */
  function donut(host, items, { title, sub, selected, onSelect, size = 176 } = {}) {
    const clean = (items || []).filter((x) => Number(x.weightPct) > 0);
    if (!clean.length) { host.innerHTML = UI.empty({ icon: "pie", title: "暂无占比数据" }); return; }
    const r = size / 2 - 12, c = size / 2, circ = 2 * Math.PI * r, gap = clean.length > 1 ? 2 : 0;
    let offset = 0;
    const segs = clean.map((it, i) => {
      const pctW = Number(it.weightPct), len = Math.max(0.5, (circ * pctW) / 100 - gap), isSel = selected != null && it.label === selected;
      const s = `<circle class="donut-seg" data-i="${i}" cx="${c}" cy="${c}" r="${r}" style="stroke:${it.color || colorAt(i)};opacity:${selected != null && !isSel ? 0.3 : 1};stroke-width:${isSel ? 20 : 16}px" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${c} ${c})"/>`;
      offset += (circ * pctW) / 100;
      return s;
    }).join("");
    const active = selected != null ? clean.find((x) => x.label === selected) : null;
    const t0 = active ? `${Number(active.weightPct).toFixed(1)}%` : title, s0 = String((active ? active.label : sub) || "").slice(0, 10);
    host.innerHTML = `<svg class="donut" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="${esc(`${sub || ""}：${clean.map((x) => `${x.label} ${Number(x.weightPct).toFixed(1)}%`).join("，")}`)}"><circle cx="${c}" cy="${c}" r="${r}" class="donut-track"/>${segs}<text class="donut-title" x="${c}" y="${c + 2}" text-anchor="middle">${esc(t0)}</text><text class="donut-sub" x="${c}" y="${c + 20}" text-anchor="middle">${esc(s0)}</text></svg>`;
    const tEl = host.querySelector(".donut-title"), sEl = host.querySelector(".donut-sub");
    host.querySelectorAll(".donut-seg").forEach((seg) => {
      const it = clean[Number(seg.dataset.i)];
      seg.addEventListener("pointerenter", () => { tEl.textContent = `${Number(it.weightPct).toFixed(1)}%`; sEl.textContent = String(it.label).slice(0, 10); });
      seg.addEventListener("pointerleave", () => { tEl.textContent = t0; sEl.textContent = s0; });
      if (onSelect) seg.addEventListener("click", () => onSelect(it));
    });
  }

  /* ---------- 3. monthly stacked bars (unified amount + 100% share modes) ---------- */
  function monthlyStacked(host, months, { mode = "amount", catTotals = [], selected, onSelect } = {}) {
    const isShare = mode === "share", rows = (months || []).slice(isShare ? -10 : -12);
    if (!rows.length) { host.innerHTML = UI.empty({ icon: "chart", title: isShare ? "暂无月度消费占比数据" : "暂无月度趋势" }); return; }

    let top, cats, colorOf;
    if (isShare) {
      top = (catTotals || []).map((c) => c.category).filter((c) => c && c !== "其他").slice(0, 5);
      cats = [...top, "其他"];
      colorOf = (c) => CAT_COLORS[c] || "#8e8e93";
    } else {
      const totals = {};
      rows.forEach((m) => Object.entries(m.categories || {}).forEach(([k, v]) => { totals[k] = (totals[k] || 0) + Number(v || 0); }));
      const nonOther = Object.keys(totals).filter((k) => k !== "其他").sort((a, b) => totals[b] - totals[a]);
      top = nonOther.slice(0, 6);
      cats = Number(totals["其他"] || 0) > 0 || nonOther.length > top.length ? [...top, "其他"] : top;
      colorOf = (c) => (c === "其他" ? "var(--gray)" : colorAt(top.indexOf(c)));
    }
    const topSet = new Set(top);
    const W = widthOf(host, 560), H = 220, pad = { top: isShare ? 14 : 22, right: 10, bottom: 26, left: isShare ? 38 : 44 };
    const innerW = W - pad.left - pad.right, innerH = H - pad.top - pad.bottom;
    const dom = isShare ? { lo: 0, hi: 100, ticks: [0, 50, 100] } : niceDomain(0, Math.max(100, ...rows.map((m) => Number(m.total_cny || 0))), 4);
    const yOf = (v) => pad.top + innerH - (v / (dom.hi || 1)) * innerH;
    const slot = innerW / rows.length, bw = clamp(slot * (isShare ? 0.54 : 0.5), 12, isShare ? 38 : 44);
    const xOf = (i) => pad.left + slot * i + slot / 2;

    const prepared = rows.map((m) => {
      const tot = Number(m.total_cny || 0), rawCats = m.categories || {}, shares = m.category_shares || {};
      if (isShare) {
        const hasAny = tot > 0 && (Object.values(shares).some((v) => Number(v) > 0) || Object.values(rawCats).some((v) => Number(v) > 0));
        let used = 0; const segs = [];
        if (hasAny) {
          top.forEach((c) => {
            const p = Number(shares[c] || 0) || (tot > 0 && rawCats[c] ? (Number(rawCats[c]) / tot) * 100 : 0);
            if (p > 0) { used += p; segs.push({ cat: c, v: p }); }
          });
          if (Math.max(0, 100 - used) > 0.2) segs.push({ cat: "其他", v: Math.max(0, 100 - used) });
        }
        return { m, tot, segs };
      }
      const vals = {};
      Object.entries(rawCats).forEach(([k, v]) => { const key = topSet.has(k) ? k : "其他"; vals[key] = (vals[key] || 0) + Number(v || 0); });
      return { m, tot, segs: cats.filter((c) => vals[c] > 0).map((c) => ({ cat: c, v: vals[c] })) };
    });

    const marks = prepared.map(({ m, segs }, i) => {
      let acc = 0;
      const x = xOf(i) - bw / 2, dim = selected && selected !== m.month;
      const rects = segs.length
        ? segs.map((s) => {
            const y1 = yOf(Math.min(dom.hi, acc + s.v)), y0 = yOf(acc); acc += s.v;
            return `<rect x="${x.toFixed(1)}" y="${y1.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, y0 - y1).toFixed(1)}" style="fill:${colorOf(s.cat)}"/>`;
          }).join("")
        : `<rect x="${x.toFixed(1)}" y="${(pad.top + innerH - 6).toFixed(1)}" width="${bw.toFixed(1)}" height="6" rx="2" fill="var(--separator)" opacity="0.7"/>`;
      return `<g class="bar-group${dim ? " is-dim" : ""}">${rects}</g>`;
    }).join("");

    const xTicks = rows.map((m, i) => ({ x: xOf(i), label: `${String(m.month || "").slice(5).replace(/^0/, "")}月` }));
    const svg = renderAxisSvg(host, {
      W, H, pad, yTicks: dom.ticks, fmtY: (t) => (isShare ? `${t}%` : t >= 1000 ? `${(t / 1000).toFixed(t % 1000 ? 1 : 0)}k` : String(Math.round(t))),
      yOf, xTicks, marks, hitExtraH: 20,
      ariaLabel: isShare ? "每月消费类目占比" : `月度支出：${rows.map((m) => `${m.month} ${Math.round(Number(m.total_cny || 0))} 元`).join("，")}`,
      hitAria: "用左右方向键查看各月，回车筛选该月",
      legend: cats.map((c) => ({ label: c, color: colorOf(c) })),
    });
    attachReadout(host, svg, {
      count: rows.length, xOf, top: pad.top,
      onSelect: onSelect ? (i) => onSelect(rows[i].month) : null,
      describe: (i) => {
        const { m, tot, segs } = prepared[i];
        const lines = segs.length
          ? segs.slice(0, 6).map((s) => `<div class="tip-row"><i style="--c:${colorOf(s.cat)}"></i><span>${esc(s.cat)}</span><b>${isShare ? `${s.v.toFixed(1)}%` : `¥${Math.round(s.v).toLocaleString("zh-CN")}`}</b></div>`).join("")
          : '<div class="tip-note">暂无分类占比数据</div>';
        return { html: `<div class="tip-head">${esc(m.month)} · ¥${Math.round(tot).toLocaleString("zh-CN")}${!isShare ? ` · ${Number(m.count || 0)} 笔` : ""}</div>${lines}<div class="tip-note">点击筛选这个月的流水</div>`, dots: [] };
      },
    });
  }
  const monthlyBars = (host, months, opts = {}) => monthlyStacked(host, months, { ...opts, mode: "amount" });
  const monthlyShareStacked = (host, months, catTotals, opts = {}) => monthlyStacked(host, months, { ...opts, mode: "share", catTotals });

  /* ---------- 4. intensity bar ---------- */
  function intensityBar(seiler) {
    if (!seiler || !isNum(seiler.z1_pct)) return UI.empty({ icon: "chart", title: "暂无近 28 天强度分布" });
    const z = [
      { label: "低强度", pct: Number(seiler.z1_pct) || 0, color: "var(--green)" },
      { label: "阈值", pct: Number(seiler.z2_pct) || 0, color: "var(--orange)" },
      { label: "高强度", pct: Number(seiler.z3_pct) || 0, color: "var(--red)" },
    ];
    return `<div class="stackbar" role="img" aria-label="${esc(z.map((x) => `${x.label} ${x.pct.toFixed(1)}%`).join("，"))}">${z.map((x) => `<i style="width:${x.pct}%;background:${x.color}"></i>`).join("")}</div><div class="legend">${z.map((x) => `<span class="legend-item"><i class="legend-swatch" style="--c:${x.color}"></i>${x.label} <b class="num">${x.pct.toFixed(1)}%</b></span>`).join("")}</div>`;
  }

  /* ---------- 5. power-duration curve ---------- */
  function powerCurve(host, powerCurves, { unit = "watts", targetWkg } = {}) {
    const curves = (powerCurves || {}).curves || {}, isWkg = unit === "wkg", valOf = (p) => Number(isWkg ? p.wkg : p.watts);
    const series = [
      { key: "all", label: "生涯最佳", color: "var(--tint)" },
      { key: "1y", label: "近 1 年", color: "var(--purple)", dashed: true },
      { key: "42d", label: "近 42 天", color: "var(--green)" },
    ].map((s) => {
      const pts = (curves[s.key] || []).filter((p) => isNum(isWkg ? p.wkg : p.watts) && p.sec >= 5);
      return { ...s, pts, bySec: new Map(pts.map((p) => [p.sec, valOf(p)])) };
    }).filter((s) => s.pts.length);
    if (!series.length) { host.innerHTML = UI.empty({ icon: "bolt", title: "暂无功率曲线" }); return; }

    const tgt = isWkg && isNum(targetWkg) ? Number(targetWkg) : null;
    const W = widthOf(host), H = W < 520 ? 200 : 228, pad = { top: 14, right: 12, bottom: 24, left: 40 };
    const innerW = W - pad.left - pad.right, innerH = H - pad.top - pad.bottom;
    const lo0 = Math.log10(5), hi0 = Math.log10(Math.min(Math.max(3600, ...series.flatMap((s) => s.pts.map((p) => p.sec))), 7200));
    const xOf = (sec) => pad.left + ((Math.log10(clamp(sec, 5, 7200)) - lo0) / (hi0 - lo0)) * innerW;
    const all = series.flatMap((s) => s.pts.map(valOf)); if (tgt != null) all.push(tgt);
    const dom = niceDomain(Math.min(...all) * 0.9, Math.max(...all) * 1.04, 4);
    const yOf = (v) => pad.top + innerH - ((v - dom.lo) / (dom.hi - dom.lo || 1)) * innerH;
    const marks = series.map((s) => `<path class="chart-line${s.dashed ? " is-dashed" : ""}" d="${pathOf(s.pts.map((p) => ({ x: xOf(p.sec), y: yOf(valOf(p)) })))}" style="stroke:${s.color}"/>`).join("");
    const grid0 = series[0].pts.map((p) => p.sec);
    const svg = renderAxisSvg(host, {
      W, H, pad, yTicks: dom.ticks, fmtY: (t) => (isWkg ? t.toFixed(1) : String(Math.round(t))), yOf,
      xTicks: [[5, "5秒"], [60, "1分"], [300, "5分"], [1200, "20分"], [3600, "60分"]].map(([s, label]) => ({ x: xOf(s), label })),
      refs: tgt != null ? [{ y: tgt, label: `目标 ${tgt.toFixed(1)} W/kg`, color: "var(--green)" }] : [],
      marks, dotColors: series.map((s) => s.color),
      ariaLabel: `功率曲线（${isWkg ? "W/kg" : "瓦"}），${series.map((s) => s.label).join("、")}`,
      hitAria: "用左右方向键查看各时长功率",
      legend: [...series.map((s) => ({ label: s.label, color: s.color, dashed: s.dashed })), ...(tgt != null ? [{ label: `目标 ${tgt.toFixed(1)} W/kg`, color: "var(--green)", dashed: true }] : [])],
    });
    const fmtSec = (s) => (s < 60 ? `${s} 秒` : s < 3600 ? `${Math.round(s / 60)} 分钟` : `${(s / 3600).toFixed(s % 3600 ? 1 : 0)} 小时`);
    attachReadout(host, svg, {
      count: grid0.length, xOf: (i) => xOf(grid0[i]), top: pad.top,
      describe: (i) => {
        const sec = grid0[i], dots = [];
        const rowsHtml = series.map((s) => {
          const v = s.bySec.get(sec), ok = v !== undefined;
          dots.push(ok ? { y: yOf(v) } : null);
          return `<div class="tip-row"><i style="--c:${s.color}"></i><span>${esc(s.label)}</span><b>${ok ? (isWkg ? `${v.toFixed(2)} W/kg` : `${Math.round(v)} W`) : "—"}</b></div>`;
        }).join("");
        return { html: `<div class="tip-head">${fmtSec(sec)}</div>${rowsHtml}`, dots };
      },
    });
  }

  /* ---------- 6. ride detail (GPS route + synced tracks with cached scrub refs) ---------- */
  function rideDetail(host, payload) {
    const sum = payload.summary || {}, samples = payload.samples || [], route = payload.route || [], bounds = payload.bounds || null;
    const metrics = [
      ["标准化功率", num(sum.normalized_power, 0), "W"], ["平均功率", num(sum.avg_power, 0), "W"],
      ["平均心率", num(sum.avg_hr, 0), "bpm"], ["最高心率", num(sum.max_hr, 0), "bpm"],
      ["平均踏频", num(sum.avg_cadence, 0), "rpm"], ["平均速度", num(sum.avg_speed_kmh, 1), "km/h"],
      ["训练负荷", num(sum.tss, 0), "TSS"], ["有氧解耦", num(sum.decoupling, 1), "%"],
    ];
    const W = widthOf(host, 480);
    let map = "", project = null;
    if (route.length >= 2 && bounds) {
      const MH = Math.round(Math.min(220, W * 0.5)), p = 14;
      const latS = Math.max(0.001, bounds.max_lat - bounds.min_lat), lngS = Math.max(0.001, bounds.max_lng - bounds.min_lng);
      const scale = Math.min((W - p * 2) / lngS, (MH - p * 2) / latS), ox = (W - lngS * scale) / 2, oy = (MH - latS * scale) / 2;
      project = (lat, lng) => [ox + (lng - bounds.min_lng) * scale, MH - (oy + (lat - bounds.min_lat) * scale)];
      const d = route.map((pt, i) => { const [x, y] = project(pt[0], pt[1]); return `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`; }).join("");
      const [sx, sy] = project(route[0][0], route[0][1]), [ex, ey] = project(route[route.length - 1][0], route[route.length - 1][1]);
      map = `<div class="ride-map"><svg width="${W}" height="${MH}" viewBox="0 0 ${W} ${MH}" role="img" aria-label="骑行轨迹"><path d="${d}" style="fill:none;stroke:var(--orange);stroke-width:3;stroke-linejoin:round;stroke-linecap:round"/><circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="5" style="fill:var(--green)"/><circle cx="${ex.toFixed(1)}" cy="${ey.toFixed(1)}" r="5" style="fill:var(--red)"/><circle class="ride-cursor" cx="-20" cy="-20" r="6" style="fill:var(--tint);stroke:var(--surface);stroke-width:2"/></svg><div class="ride-map-legend"><span><i style="--c:var(--green)"></i>起点</span><span><i style="--c:var(--red)"></i>终点</span></div></div>`;
    }
    const tracks = [
      { key: "watts", label: "功率", unit: "W", color: "var(--purple)", zero: true },
      { key: "hr", label: "心率", unit: "bpm", color: "var(--red)" },
      { key: "cad", label: "踏频", unit: "rpm", color: "var(--teal)", zero: true },
      { key: "speed_kmh", label: "速度", unit: "km/h", color: "var(--green)", zero: true },
      { key: "alt_m", label: "海拔", unit: "m", color: "var(--orange)" },
    ].filter((t) => samples.some((s) => isNum(s[t.key])));
    const TH = 64, tW = W - 8, xOf = (i) => 4 + (i / Math.max(samples.length - 1, 1)) * tW;
    const trackHtml = tracks.map((t) => {
      const vals = samples.map((s) => s[t.key]).filter(isNum).map(Number);
      const lo = t.zero ? 0 : Math.min(...vals), hi = Math.max(...vals, lo + 1);
      const yOf = (v) => 4 + (TH - 8) - ((v - lo) / (hi - lo || 1)) * (TH - 8);
      const pts = [];
      samples.forEach((s, i) => { if (isNum(s[t.key])) pts.push({ x: xOf(i), y: yOf(Number(s[t.key])) }); });
      return `<div class="track"><div class="track-head"><span>${t.label}</span><span class="num" data-readout="${t.key}">最高 ${Math.round(Math.max(...vals))} ${t.unit}</span></div><svg class="track-svg" width="${W}" height="${TH}" viewBox="0 0 ${W} ${TH}" aria-hidden="true">${areaOf(pts, TH, t.color)}<path class="chart-line" d="${pathOf(pts)}" style="stroke:${t.color};stroke-width:1.5px"/><line class="chart-cross" x1="0" x2="0" y1="0" y2="${TH}"/></svg></div>`;
    }).join("");

    host.innerHTML = `<div class="metric-grid is-compact">${metrics.map(([l, v, u]) => UI.metric({ label: l, value: String(v), unit: u })).join("")}</div>${map}${tracks.length ? `<p class="track-hint" data-scrub>在曲线上移动查看每一刻的数值</p>${trackHtml}` : UI.empty({ icon: "chart", title: "这次骑行没有逐秒数据" })}`;
    if (!tracks.length) return;
    const banner = host.querySelector("[data-scrub]"), cursor = host.querySelector(".ride-cursor");
    const crosses = Array.from(host.querySelectorAll(".track .chart-cross"));
    const readouts = tracks.map((t) => [t, host.querySelector(`[data-readout="${t.key}"]`)]);
    let lastIdx = -1, svgLeft = 0, raf = 0, pendingX = null;
    const paint = (clientX) => {
      const i = clamp(Math.round(((clientX - svgLeft - 4) / tW) * (samples.length - 1)), 0, samples.length - 1);
      if (i === lastIdx) return;
      lastIdx = i;
      const s = samples[i], x = xOf(i).toFixed(1);
      crosses.forEach((ln) => { ln.setAttribute("x1", x); ln.setAttribute("x2", x); ln.style.opacity = "1"; });
      readouts.forEach(([t, el]) => { if (el && isNum(s[t.key])) el.textContent = `${t.key === "speed_kmh" ? Number(s[t.key]).toFixed(1) : Math.round(s[t.key])} ${t.unit}`; });
      if (banner) banner.textContent = `第 ${num(s.t_min, 1)} 分钟${isNum(s.dist_km) ? ` · ${Number(s.dist_km).toFixed(1)} km` : ""}`;
      if (cursor && project && isNum(s.lat) && isNum(s.lng)) { const [cx, cy] = project(Number(s.lat), Number(s.lng)); cursor.setAttribute("cx", cx.toFixed(1)); cursor.setAttribute("cy", cy.toFixed(1)); }
    };
    host.querySelectorAll(".track-svg").forEach((svg) => {
      const cacheRect = () => { svgLeft = svg.getBoundingClientRect().left; };
      svg.addEventListener("pointerenter", cacheRect);
      svg.addEventListener("pointerdown", (e) => { cacheRect(); paint(e.clientX); });
      svg.addEventListener("pointermove", (e) => { pendingX = e.clientX; if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (pendingX != null) paint(pendingX); }); });
    });
  }

  /* ---------- 7. portfolio value & benchmark curve (fixes invisible tooltip via attachReadout) ---------- */
  function portfolioCurve(host, { history = [], comparison = [], benchmarkId = "", showExact = false } = {}) {
    const normalized = Boolean(benchmarkId);
    if (normalized && (!Array.isArray(comparison) || !comparison.some((s) => (s.points || []).length))) {
      host.innerHTML = UI.empty({ icon: "chart", title: "暂无可比数据", hint: "该基准暂无重叠日期行情，可切换其他基准或选「资产总值」" });
      return;
    }
    const series = normalized ? comparison : history.length ? [{ seriesId: "portfolio", name: "我的资产", points: history.map((p) => ({ date: p.valuationDate, normalized: Number(p.totalValueCny) })) }] : [];
    if (!series.length || !series.some((s) => (s.points || []).length)) { host.innerHTML = UI.empty({ icon: "chart", title: "至少需要一条每日净值记录" }); return; }
    const allPts = series.flatMap((s) => s.points || []), dates = Array.from(new Set(allPts.map((p) => p.date))).sort();
    const vals = allPts.map((p) => Number(p.normalized)).filter(Number.isFinite);
    if (!dates.length || !vals.length) { host.innerHTML = UI.empty({ icon: "chart", title: "暂无可绘制的净值数据" }); return; }

    const W = Math.max(host.clientWidth || 640, 280), H = W < 480 ? 210 : 250, pad = { top: 20, right: 18, bottom: 30, left: normalized ? 54 : showExact ? 86 : 62 };
    const pW = Math.max(40, W - pad.left - pad.right), pH = Math.max(60, H - pad.top - pad.bottom);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const m = lo === hi ? Math.max(Math.abs(lo) * 0.02, 1) : (hi - lo) * 0.12;
    lo -= m; hi += m;
    const dateIdx = new Map(dates.map((d, i) => [d, i]));
    const xByIdx = (i) => pad.left + (dates.length === 1 ? pW / 2 : (i / (dates.length - 1)) * pW);
    const xOf = (d) => xByIdx(dateIdx.get(d) || 0);
    const yOf = (v) => pad.top + ((hi - v) / (hi - lo || 1)) * pH;
    const palette = ["var(--tint)", "var(--orange)", "var(--purple)", "var(--teal)", "var(--green)"];
    const colorOf = (si) => (si === 0 ? "var(--tint)" : palette[si % palette.length]);

    const marks = series.map((s, si) => {
      const color = colorOf(si), pts = (s.points || []).map((p) => ({ x: xOf(p.date), y: yOf(Number(p.normalized)) }));
      if (!pts.length) return "";
      const last = pts[pts.length - 1];
      return `${!normalized && si === 0 ? areaOf(pts, pad.top + pH, color) : ""}<path class="chart-line" d="${pathOf(pts)}" style="stroke:${color};stroke-width:${si === 0 ? 2.4 : 1.7}px"/><circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="3.2" style="fill:${color}"/>`;
    }).join("");
    const xTickDates = [dates[0], dates.length > 2 ? dates[Math.floor(dates.length / 2)] : null, dates.length > 1 ? dates[dates.length - 1] : null].filter(Boolean);
    const svg = renderAxisSvg(host, {
      W, H, pad, yTicks: [0, 1, 2, 3].map((i) => lo + ((hi - lo) * i) / 3),
      fmtY: (v) => (normalized ? v.toFixed(1) : fmtCompactCny(v, showExact)), yOf,
      xTicks: xTickDates.map((d) => ({ x: xOf(d), label: d.slice(5) })),
      refs: normalized ? [{ y: 100, label: "", color: "var(--label-3)" }] : [],
      marks, dotColors: series.map((_, si) => colorOf(si)),
      ariaLabel: normalized ? "资产与基准相对表现曲线" : "资产总值曲线",
      legend: normalized ? series.map((s, si) => ({ label: s.name, color: colorOf(si) })) : [],
    });
    const byDate = series.map((s, si) => ({ name: s.name, color: colorOf(si), map: new Map((s.points || []).map((p) => [p.date, Number(p.normalized)])) }));
    attachReadout(host, svg, {
      count: dates.length, xOf: xByIdx, top: pad.top,
      describe: (i) => {
        const d = dates[i], dots = [];
        const rows = byDate.map((s) => {
          const v = s.map.get(d);
          if (!Number.isFinite(v)) { dots.push(null); return ""; }
          dots.push({ y: yOf(v) });
          const txt = normalized ? `${v.toFixed(2)} (${v >= 100 ? "+" : ""}${(v - 100).toFixed(2)}%)` : fmtCompactCny(v, showExact);
          return `<div class="tip-row"><i style="--c:${s.color}"></i><span>${esc(s.name)}</span><b>${esc(txt)}</b></div>`;
        }).filter(Boolean).join("");
        return { html: `<div class="tip-head">${esc(d)}</div>${rows}`, dots };
      },
    });
  }

  global.PersonOSCharts = { PALETTE, colorAt, parseTarget, telemetry, sparkline: UI.sparkline, donut, monthlyBars, monthlyShareStacked, intensityBar, powerCurve, rideDetail, portfolioCurve };
})(window);
