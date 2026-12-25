/* Full-screen Research page: Interactive Equity Curve · Summary · High-R · Kept Features. */
(function (root) {
  "use strict";

  const App = root.TradeApp;
  const SPLIT_2022 = Math.floor(Date.UTC(2022, 0, 1) / 1000);

  let activeTab = "equity"; // "equity" | "summary" | "highr" | "features"
  let eqMarket = "ALL"; // "ALL" | "crypto" | "forex" | "commodity" | "index"
  let eqCoin = "ALL";
  let eqSetup = "kumobo_base"; // "kumobo_base" | "kumobo_mid" | "futsqueeze" | "futtwist" | "combined" | "proj_tips" | "bermuda" | "flats"
  let eqExit = "kumo_trail"; // "kumo_trail" | "kijun_trail" | "fixed_1_2"
  let eqTf = "4h"; // "15m" | "1h" | "4h" | "1d" | "1w" | "4h+1d"
  let eqScale = "r"; // "r" | "comp"
  let eqYear = "ALL"; // "ALL" | "2026" | ...
  let eqMonth = "ALL"; // "ALL" | "1".."12"

  const eqCache = {}; // tf -> payload
  let eqData = null;
  let eqError = null;
  let eqLoading = false;

  const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  let data = null;
  let loadError = null;
  let loading = false;
  let showDropped = false;

  const fmtSign = (v, d = 3) => `${v >= 0 ? "+" : ""}${Number(v).toFixed(d)}`;
  const fmtDate = (ts) => new Date(ts * 1000).toISOString().slice(0, 10);

  function headerHtml() {
    return `
      <header class="rs-header">
        <div class="rs-header-left">
          <div class="rs-title-row">
            <h1 class="rs-title">Research</h1>
            <span class="rs-badge">Zero-Leak · Bar-Close</span>
          </div>
          <p class="rs-sub">24 Assets: Crypto (7) · Forex (7) · Commodity (5) · Index (5) &nbsp;·&nbsp; Realistic fees &nbsp;·&nbsp; <code>docs/RESEARCH_JOURNAL.md</code></p>
        </div>
        <div class="rs-header-controls">
          <div class="rs-tabs" role="tablist">
            <button type="button" class="rs-tab ${activeTab === "equity" ? "active" : ""}" data-rtab="equity">Equity</button>
            <button type="button" class="rs-tab ${activeTab === "summary" ? "active" : ""}" data-rtab="summary">Summary</button>
            <button type="button" class="rs-tab ${activeTab === "highr" ? "active" : ""}" data-rtab="highr">High-R (≥5R)</button>
            <button type="button" class="rs-tab ${activeTab === "features" ? "active" : ""}" data-rtab="features">Features (${data ? data.keptCount : 7})</button>
          </div>
          <button type="button" class="rs-icon-btn" id="pStatsRefreshBtn" title="Reload">↻</button>
          <button type="button" class="rs-icon-btn" id="rsCloseBtn" title="Back to chart (Esc)">✕</button>
        </div>
      </header>
    `;
  }

  function _calcMetrics(trades) {
    let cumR = 0, peakR = 0, maxDdR = 0;
    let eq = 1000, peakEq = 1000, maxDdPct = 0;
    let wins = 0, posSum = 0, negSum = 0;
    const pts = [];
    for (let i = 0; i < trades.length; i++) {
      const tr = trades[i];
      const r = tr.r;
      if (r > 0) { wins++; posSum += r; } else { negSum += -r; }
      cumR += r;
      if (cumR > peakR) peakR = cumR;
      const ddR = cumR - peakR;
      if (ddR < maxDdR) maxDdR = ddR;

      eq = eq * Math.max(0.05, 1 + 0.01 * r);
      if (eq > peakEq) peakEq = eq;
      const ddPct = ((eq - peakEq) / peakEq) * 100;
      if (ddPct < maxDdPct) maxDdPct = ddPct;
      pts.push({ ...tr, cumR, ddR, eq, ddPct });
    }
    const n = trades.length;
    return {
      pts, n, wins, wr: n ? (100 * wins) / n : 0,
      pf: negSum > 1e-9 ? posSum / negSum : 0,
      totalR: cumR, avgR: n ? cumR / n : 0, maxDdR,
      finalEq: eq, retPct: ((eq - 1000) / 1000) * 100, maxDdPct,
    };
  }

  function computeSeries(raw) {
    const tfs = eqTf === "4h+1d" ? new Set(["4h", "1d"]) : new Set([eqTf]);
    const filtered = [];
    for (let i = 0; i < raw.length; i++) {
      const t = raw[i];
      if (!tfs.has(t.tf)) continue;
      if (eqMarket !== "ALL" && (t.m || "crypto") !== eqMarket) continue;
      if (eqCoin !== "ALL" && t.s !== eqCoin) continue;
      if (eqSetup === "combined") {
        if (t.k !== "kumobo_base" && t.k !== "proj_tips" && t.k !== "bermuda") continue;
      } else if (t.k !== eqSetup) {
        continue;
      }
      const ex = t.e[eqExit];
      if (!ex) continue;
      filtered.push({
        sym: t.s, tf: t.tf, kind: t.k, t: t.t, exT: ex[1], ep: t.ep, exP: ex[2],
        isLong: t.d === 1, r: Number(ex[0]),
      });
    }
    // Enforce non-overlapping strictly in ENTRY-time order (zero lookahead!)
    filtered.sort((a, b) => a.t - b.t || (a.kind === "bermuda" ? -1 : 1));
    const lastExit = {};
    const allTrades = [];
    for (let i = 0; i < filtered.length; i++) {
      const tr = filtered[i];
      const key = `${tr.sym}|${tr.tf}`;
      if (tr.t <= (lastExit[key] || -1)) continue;
      lastExit[key] = tr.exT;
      allTrades.push(tr);
    }
    allTrades.sort((a, b) => a.exT - b.exT || a.t - b.t);

    // Collect available years & build yearly breakdown on the FULL asset/setup selection
    const yearMap = new Map();
    for (let i = 0; i < allTrades.length; i++) {
      const tr = allTrades[i];
      const yr = new Date(tr.t * 1000).getUTCFullYear();
      if (!yearMap.has(yr)) yearMap.set(yr, []);
      yearMap.get(yr).push(tr);
    }
    const years = Array.from(yearMap.keys()).sort((a, b) => b - a);
    const minYr = years.length ? years[years.length - 1] : 0;
    const maxYr = years.length ? years[0] : 0;
    const yearlyRows = years.map((yr) => {
      const list = yearMap.get(yr);
      const m = _calcMetrics(list);
      // Elapsed active months: 12 for interior years; actual month span for first/last partial year
      const ms = list.map((tr) => new Date(tr.t * 1000).getUTCMonth());
      const firstM = Math.min(...ms), lastM = Math.max(...ms);
      let months = 12;
      if (yr === minYr && yr === maxYr) months = Math.max(1, lastM - firstM + 1);
      else if (yr === minYr) months = Math.max(1, 12 - firstM);
      else if (yr === maxYr) months = Math.max(1, lastM + 1);
      const avgMoR = m.totalR / months;
      const avgMoPct = m.finalEq > 0 ? (Math.pow(m.finalEq / 1000, 1 / months) - 1) * 100 : -100;
      return { year: yr, months, ...m, avgMoR, avgMoPct };
    });

    // Apply selected Year / Month period filter for Equity Curve & KPIs
    const trades = allTrades.filter((tr) => {
      const dt = new Date(tr.t * 1000);
      if (eqYear !== "ALL" && String(dt.getUTCFullYear()) !== eqYear) return false;
      if (eqMonth !== "ALL" && String(dt.getUTCMonth() + 1) !== eqMonth) return false;
      return true;
    });

    // Monthly rows when a specific year is selected
    let monthlyRows = [];
    if (eqYear !== "ALL" && yearMap.has(Number(eqYear))) {
      const mMap = new Map();
      const yList = yearMap.get(Number(eqYear));
      for (let i = 0; i < yList.length; i++) {
        const mo = new Date(yList[i].t * 1000).getUTCMonth() + 1;
        if (!mMap.has(mo)) mMap.set(mo, []);
        mMap.get(mo).push(yList[i]);
      }
      monthlyRows = Array.from(mMap.keys()).sort((a, b) => a - b).map((mo) => ({
        month: mo, ..._calcMetrics(mMap.get(mo)),
      }));
    }

    const active = _calcMetrics(trades);
    let totalMonths = 1;
    if (trades.length) {
      const d0 = new Date(trades[0].t * 1000);
      const d1 = new Date(trades[trades.length - 1].t * 1000);
      totalMonths = Math.max(1, (d1.getUTCFullYear() - d0.getUTCFullYear()) * 12 + (d1.getUTCMonth() - d0.getUTCMonth()) + 1);
    }
    const avgMoR = active.totalR / totalMonths;
    const avgMoPct = active.finalEq > 0 ? (Math.pow(active.finalEq / 1000, 1 / totalMonths) - 1) * 100 : -100;

    return { ...active, years, yearlyRows, monthlyRows, totalMonths, avgMoR, avgMoPct };
  }

  function buildEquitySvg(stats) {
    const pts = stats.pts;
    if (!pts.length) {
      return `<div class="rs-empty">No trades match this filter combination.</div>`;
    }
    const W = 980, H = 260, DD_H = 82;
    const padL = 56, padR = 16, padT = 18, padB = 22;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const isComp = eqScale === "comp";
    const ys = pts.map((p) => (isComp ? p.eq : p.cumR));
    const baseVal = isComp ? 1000 : 0;
    const minY = Math.min(baseVal, ...ys);
    const maxY = Math.max(baseVal, ...ys);
    const spanY = Math.max(isComp ? 50 : 2, maxY - minY);
    const yMin = minY - spanY * 0.06;
    const yMax = maxY + spanY * 0.08;

    const t0 = pts[0].exT;
    const t1 = Math.max(t0 + 86400, pts[pts.length - 1].exT);
    const xOf = (t) => padL + ((t - t0) / (t1 - t0)) * plotW;
    const yOf = (v) => padT + (1 - (v - yMin) / (yMax - yMin)) * plotH;

    const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.exT).toFixed(1)},${yOf(isComp ? p.eq : p.cumR).toFixed(1)}`).join(" ");
    const baseY = yOf(baseVal);
    const areaD = `M${xOf(pts[0].exT).toFixed(1)},${baseY.toFixed(1)} ${pts.map((p) => `L${xOf(p.exT).toFixed(1)},${yOf(isComp ? p.eq : p.cumR).toFixed(1)}`).join(" ")} L${xOf(pts[pts.length - 1].exT).toFixed(1)},${baseY.toFixed(1)} Z`;

    const isPositive = (isComp ? stats.finalEq >= 1000 : stats.totalR >= 0);
    const strokeCol = isPositive ? "#10b981" : "#ef4444";
    const fillId = isPositive ? "eqGradPos" : "eqGradNeg";

    // Horizontal grid ticks (4 lines)
    let gridHtml = "";
    for (let i = 0; i <= 4; i++) {
      const val = yMin + ((yMax - yMin) * i) / 4;
      const gy = yOf(val);
      const lbl = isComp ? `$${Math.round(val).toLocaleString()}` : `${val >= 0 ? "+" : ""}${val.toFixed(0)}R`;
      gridHtml += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="rgba(255,255,255,0.06)" />`;
      gridHtml += `<text x="${padL - 8}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" fill="#6b7280" font-size="10" font-family="JetBrains Mono,monospace">${lbl}</text>`;
    }

    // 2022 vertical marker
    let splitHtml = "";
    if (SPLIT_2022 > t0 && SPLIT_2022 < t1) {
      const sx = xOf(SPLIT_2022);
      splitHtml = `
        <line x1="${sx.toFixed(1)}" y1="${padT}" x2="${sx.toFixed(1)}" y2="${H - padB}" stroke="rgba(245,158,11,0.55)" stroke-dasharray="4,4" />
        <text x="${(sx + 4).toFixed(1)}" y="${padT + 10}" fill="#f59e0b" font-size="10" font-family="JetBrains Mono,monospace">2022</text>
      `;
    }

    // Smart X-axis labels (Years / Months / Days depending on active zoom!)
    let yrHtml = "";
    if (eqYear === "ALL") {
      const startYr = new Date(t0 * 1000).getUTCFullYear();
      const endYr = new Date(t1 * 1000).getUTCFullYear();
      const stepYr = endYr - startYr > 8 ? 2 : 1;
      for (let yr = startYr; yr <= endYr; yr += stepYr) {
        const yts = Date.UTC(yr, 0, 1) / 1000;
        if (yts < t0 || yts > t1) continue;
        yrHtml += `<text x="${xOf(yts).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#6b7280" font-size="10" font-family="JetBrains Mono,monospace">${yr}</text>`;
      }
    } else if (eqMonth === "ALL") {
      const yr = Number(eqYear);
      for (let mo = 0; mo < 12; mo += 2) {
        const mts = Date.UTC(yr, mo, 1) / 1000;
        if (mts < t0 || mts > t1) continue;
        yrHtml += `<text x="${xOf(mts).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#6b7280" font-size="10" font-family="JetBrains Mono,monospace">${MONTH_NAMES[mo]}</text>`;
      }
    } else {
      for (let k = 0; k <= 4; k++) {
        const ts = t0 + ((t1 - t0) * k) / 4;
        yrHtml += `<text x="${xOf(ts).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#6b7280" font-size="10" font-family="JetBrains Mono,monospace">${fmtDate(ts).slice(5)}</text>`;
      }
    }

    // Drawdown SVG underneath
    const dds = pts.map((p) => (isComp ? p.ddPct : p.ddR));
    const minDd = Math.min(isComp ? -5 : -2, ...dds);
    const ddY = (v) => 8 + (v / minDd) * (DD_H - 18);
    const ddArea = `M${xOf(pts[0].exT).toFixed(1)},8 ${pts.map((p) => `L${xOf(p.exT).toFixed(1)},${ddY(isComp ? p.ddPct : p.ddR).toFixed(1)}`).join(" ")} L${xOf(pts[pts.length - 1].exT).toFixed(1)},8 Z`;

    return `
      <div class="eq-chart-wrap" id="eqChartWrap">
        <svg viewBox="0 0 ${W} ${H}" class="eq-svg" id="eqMainSvg" preserveAspectRatio="none">
          <defs>
            <linearGradient id="eqGradPos" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#10b981" stop-opacity="0.28"/>
              <stop offset="100%" stop-color="#10b981" stop-opacity="0.01"/>
            </linearGradient>
            <linearGradient id="eqGradNeg" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#ef4444" stop-opacity="0.22"/>
              <stop offset="100%" stop-color="#ef4444" stop-opacity="0.01"/>
            </linearGradient>
          </defs>
          ${gridHtml}
          <line x1="${padL}" y1="${baseY.toFixed(1)}" x2="${W - padR}" y2="${baseY.toFixed(1)}" stroke="rgba(255,255,255,0.2)" stroke-dasharray="3,3" />
          ${splitHtml}
          <path d="${areaD}" fill="url(#${fillId})" />
          <path d="${pathD}" fill="none" stroke="${strokeCol}" stroke-width="2" />
          <line id="eqCrossX" x1="-10" y1="${padT}" x2="-10" y2="${H - padB}" stroke="rgba(255,255,255,0.25)" stroke-dasharray="3,3" />
          <circle id="eqCrossDot" cx="-10" cy="-10" r="4" fill="${strokeCol}" stroke="#050505" stroke-width="1.5" />
          ${yrHtml}
        </svg>
        <div class="eq-tooltip hidden" id="eqTooltip"></div>
        <div class="eq-dd-label">Drawdown (${isComp ? `max ${stats.maxDdPct.toFixed(1)}%` : `max ${stats.maxDdR.toFixed(1)}R`})</div>
        <svg viewBox="0 0 ${W} ${DD_H}" class="eq-dd-svg" preserveAspectRatio="none">
          <line x1="${padL}" y1="8" x2="${W - padR}" y2="8" stroke="rgba(255,255,255,0.12)" />
          <path d="${ddArea}" fill="rgba(239,68,68,0.22)" stroke="rgba(239,68,68,0.65)" stroke-width="1.2" />
          <text x="${padL - 8}" y="${DD_H - 12}" text-anchor="end" fill="#ef4444" font-size="9.5" font-family="JetBrains Mono,monospace">${isComp ? `${minDd.toFixed(0)}%` : `${minDd.toFixed(0)}R`}</text>
        </svg>
      </div>
    `;
  }

  function renderEquity(container) {
    if (eqLoading) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">Loading equity curves…</div>`;
      bindEvents(container);
      return;
    }
    if (eqError || !eqData) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">Equity curves unavailable.<div class="rs-err">${eqError || ""}</div></div>`;
      bindEvents(container);
      return;
    }

    const stats = computeSeries(eqData.trades || []);
    const isComp = eqScale === "comp";
    const assetMarkets = eqData.assetMarkets || {};
    const allAssets = eqData.assets || [];
    const visAssets = eqMarket === "ALL" ? allAssets : allAssets.filter((s) => (assetMarkets[s] || "crypto") === eqMarket);
    if (eqCoin !== "ALL" && !visAssets.includes(eqCoin)) eqCoin = "ALL";
    const mktBtns = [
      ["ALL", `ALL ${allAssets.length}`],
      ["crypto", "Crypto"],
      ["forex", "Forex"],
      ["commodity", "Commodity"],
      ["index", "Index"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${eqMarket === k ? "active" : ""}" data-eq-mkt="${k}">${lbl}</button>`).join("");
    const coinBtns = ["ALL", ...visAssets].map((c) => `<button type="button" class="rs-chip ${eqCoin === c ? "active" : ""}" data-eq-coin="${c}">${c === "ALL" ? `ALL ${visAssets.length}` : c.replace("USDT", "").replace("USD", "")}</button>`).join("");
    const setupBtns = [
      ["dbl_ichi", "Dbl Ichi ★"],
      ["all5_align", "All-5 Align ★"],
      ["double_pinch", "Dbl Pinch"],
      ["kumobo_base", "KumoBO Base ★"],
      ["kumobo_mid", "KumoBO Low-DD"],
      ["futsqueeze", "FutSqueeze"],
      ["futtwist", "FutTwist"],
      ["combined", "Combined"],
      ["proj_tips", "Proj Tips ★"],
      ["bermuda", "Bermuda"],
      ["flats", "Flats (SpanB ★)"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${eqSetup === k ? "active" : ""}" data-eq-setup="${k}">${lbl}</button>`).join("");
    const exitBtns = [
      ["kumo_trail", "Kumo Trail"],
      ["kijun_trail", "Kijun Trail"],
      ["fixed_1_2", "Fixed 1:2"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${eqExit === k ? "active" : ""}" data-eq-exit="${k}">${lbl}</button>`).join("");

    const kindLabel = (k) => ({ dbl_ichi: "DblIchi", all5_align: "All5", double_pinch: "Pinch", kumobo_base: "KumoBO*", kumobo_mid: "KumoDD", futsqueeze: "Squeeze", futtwist: "Twist", proj_tips: "Tip", bermuda: "Bermuda", flats: "Flat" }[k] || k);
    const tfBtns = ["15m", "1h", "4h", "1d", "1w", "4h+1d"]
      .map((tf) => `<button type="button" class="rs-chip ${eqTf === tf ? "active" : ""}" data-eq-tf="${tf}">${tf}</button>`).join("");

    if (eqYear !== "ALL" && !stats.years.includes(Number(eqYear))) {
      eqYear = "ALL";
      eqMonth = "ALL";
    }
    const yearOpts = `<option value="ALL"${eqYear === "ALL" ? " selected" : ""}>All Years</option>` +
      stats.years.map((y) => `<option value="${y}"${eqYear === String(y) ? " selected" : ""}>${y}</option>`).join("");
    const monthOpts = `<option value="ALL"${eqMonth === "ALL" ? " selected" : ""}>All Months</option>` +
      MONTH_NAMES.map((mn, i) => `<option value="${i + 1}"${eqMonth === String(i + 1) ? " selected" : ""}>${mn}</option>`).join("");
    const periodLabel = eqYear === "ALL"
      ? (eqMonth === "ALL" ? "All Time" : `${MONTH_NAMES[Number(eqMonth) - 1]} (all yrs)`)
      : (eqMonth === "ALL" ? `${eqYear}` : `${MONTH_NAMES[Number(eqMonth) - 1]} ${eqYear}`);

    const yearlyHtml = stats.yearlyRows.map((y) => {
      const totVal = isComp ? `${y.retPct >= 0 ? "+" : ""}${y.retPct.toFixed(1)}%` : `${y.totalR >= 0 ? "+" : ""}${y.totalR.toFixed(1)}R`;
      const moVal = isComp ? `${y.avgMoPct >= 0 ? "+" : ""}${y.avgMoPct.toFixed(2)}%` : `${y.avgMoR >= 0 ? "+" : ""}${y.avgMoR.toFixed(2)}R`;
      const ddVal = isComp ? `${y.maxDdPct.toFixed(1)}%` : `${y.maxDdR.toFixed(1)}R`;
      const cls = (isComp ? y.retPct : y.totalR) >= 0 ? "up" : "down";
      const activeCls = eqYear === String(y.year) ? " active" : "";
      return `
        <tr class="eq-year-row${activeCls}" data-eq-yr-row="${y.year}" title="Click to filter curve to ${y.year}">
          <td class="mono"><strong>${y.year}</strong>${y.months < 12 ? ` <span class="rs-muted">(${y.months}m)</span>` : ""}</td>
          <td class="mono">${y.n}</td>
          <td class="mono">${y.wr.toFixed(1)}%</td>
          <td class="${cls}"><strong>${moVal}</strong></td>
          <td class="${cls}">${totVal}</td>
          <td class="down">${ddVal}</td>
        </tr>
      `;
    }).join("");

    const monthlySection = (eqYear !== "ALL" && stats.monthlyRows.length) ? `
      <div class="rs-panel">
        <div class="eq-panel-hdr">
          <div class="rs-panel-title">${eqYear} Monthly Breakdown</div>
          <span class="eq-panel-hint">Tap a month to zoom</span>
        </div>
        <div class="rs-table-scroll">
          <table class="rs-table rs-clickable">
            <thead><tr><th>Month</th><th>Trades</th><th>Win%</th><th>Return</th><th>Max DD</th></tr></thead>
            <tbody>
              ${stats.monthlyRows.map((m) => {
                const rv = isComp ? `${m.retPct >= 0 ? "+" : ""}${m.retPct.toFixed(1)}%` : `${m.totalR >= 0 ? "+" : ""}${m.totalR.toFixed(2)}R`;
                const dv = isComp ? `${m.maxDdPct.toFixed(1)}%` : `${m.maxDdR.toFixed(1)}R`;
                const cl = (isComp ? m.retPct : m.totalR) >= 0 ? "up" : "down";
                const ac = eqMonth === String(m.month) ? " active" : "";
                return `<tr class="eq-year-row${ac}" data-eq-mo-row="${m.month}"><td class="mono"><strong>${MONTH_NAMES[m.month - 1]}</strong></td><td class="mono">${m.n}</td><td class="mono">${m.wr.toFixed(1)}%</td><td class="${cl}"><strong>${rv}</strong></td><td class="down">${dv}</td></tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    ` : "";

    const totalTxt = isComp
      ? `$${Math.round(stats.finalEq).toLocaleString()} <span class="rs-kpi-inline">(${stats.retPct >= 0 ? "+" : ""}${stats.retPct.toFixed(0)}%)</span>`
      : `${stats.totalR >= 0 ? "+" : ""}${stats.totalR.toFixed(1)}R`;
    const avgMoTxt = isComp
      ? `${stats.avgMoPct >= 0 ? "+" : ""}${stats.avgMoPct.toFixed(2)}% / mo`
      : `${stats.avgMoR >= 0 ? "+" : ""}${stats.avgMoR.toFixed(2)}R / mo`;

    container.innerHTML = `
      ${headerHtml()}

      <div class="rs-panel eq-controls-panel">
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Market</span>
          <div class="rs-sym-group eq-scroll-group">${mktBtns}</div>
        </div>
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Asset</span>
          <div class="rs-sym-group eq-scroll-group">${coinBtns}</div>
        </div>
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Setup</span>
          <div class="rs-sym-group eq-scroll-group">${setupBtns}</div>
        </div>
        <div class="eq-ctrl-row eq-ctrl-row-wrap">
          <span class="eq-ctrl-lbl">TF</span>
          <div class="rs-sym-group eq-scroll-group">${tfBtns}</div>
          <span class="eq-ctrl-lbl eq-spacer">Exit</span>
          <div class="rs-sym-group eq-scroll-group">${exitBtns}</div>
          <span class="eq-ctrl-lbl eq-spacer">Scale</span>
          <div class="rs-sym-group">
            <button type="button" class="rs-chip ${eqScale === "r" ? "active" : ""}" data-eq-scale="r">Cum R</button>
            <button type="button" class="rs-chip ${eqScale === "comp" ? "active" : ""}" data-eq-scale="comp">1% Comp</button>
          </div>
          <span class="eq-ctrl-lbl eq-spacer">Period</span>
          <select id="eqYearSel" class="eq-select" aria-label="Year">${yearOpts}</select>
          <select id="eqMonthSel" class="eq-select" aria-label="Month">${monthOpts}</select>
          ${(eqYear !== "ALL" || eqMonth !== "ALL") ? `<button type="button" class="eq-reset-btn" id="eqPeriodReset">Reset</button>` : ""}
        </div>
      </div>

      <div class="rs-kpi-grid">
        <div class="rs-kpi">
          <div class="rs-kpi-k">${isComp ? "Final Equity ($1K)" : "Total Return"} · ${periodLabel}</div>
          <div class="rs-kpi-v ${(isComp ? stats.finalEq >= 1000 : stats.totalR >= 0) ? "up" : "down"}">${totalTxt}</div>
          <div class="rs-kpi-s">avg ${fmtSign(stats.avgR, 3)}R / trade</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Avg Monthly</div>
          <div class="rs-kpi-v ${(isComp ? stats.avgMoPct : stats.avgMoR) >= 0 ? "up" : "down"}">${avgMoTxt}</div>
          <div class="rs-kpi-s">over ${stats.totalMonths} active mo</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Max Drawdown</div>
          <div class="rs-kpi-v down">${isComp ? `${stats.maxDdPct.toFixed(1)}%` : `${stats.maxDdR.toFixed(1)}R`}</div>
          <div class="rs-kpi-s">peak-to-trough</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Win Rate / PF</div>
          <div class="rs-kpi-v">${stats.wr.toFixed(1)}% <span class="rs-muted">· ${stats.pf.toFixed(2)}</span></div>
          <div class="rs-kpi-s">${stats.wins}W / ${stats.n - stats.wins}L</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Positions Opened</div>
          <div class="rs-kpi-v">${stats.n.toLocaleString()}</div>
          <div class="rs-kpi-s">TF: ${eqTf} · ${(stats.n / Math.max(1, stats.totalMonths)).toFixed(1)} / mo</div>
        </div>
      </div>

      <div class="rs-panel">${buildEquitySvg(stats)}</div>

      ${monthlySection}

      <div class="rs-panel">
        <div class="eq-panel-hdr">
          <div class="rs-panel-title">Yearly Performance (${isComp ? "1% Comp · standalone/yr" : "Cum R"})</div>
          <span class="eq-panel-hint">Tap a year to zoom curve</span>
        </div>
        <div class="rs-table-scroll">
          <table class="rs-table rs-clickable">
            <thead><tr><th>Year</th><th>Trades</th><th>Win%</th><th>Avg / Mo</th><th>Total</th><th>Max DD</th></tr></thead>
            <tbody>${yearlyHtml || `<tr><td colspan="6" class="rs-muted" style="text-align:center">No trades match this filter.</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="rs-foot">${eqData.feeNote} · Updated ${eqData.generatedAt}</div>
    `;

    bindEvents(container);
    // Attach crisp hover tooltip to SVG
    const svg = container.querySelector("#eqMainSvg");
    const tip = container.querySelector("#eqTooltip");
    const cx = container.querySelector("#eqCrossX");
    const dot = container.querySelector("#eqCrossDot");
    if (svg && tip && stats.pts.length) {
      const W = 980, H = 260, padL = 56, padR = 16, padT = 18, padB = 22;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const ys = stats.pts.map((p) => (isComp ? p.eq : p.cumR));
      const baseVal = isComp ? 1000 : 0;
      const minY = Math.min(baseVal, ...ys), maxY = Math.max(baseVal, ...ys);
      const spanY = Math.max(isComp ? 50 : 2, maxY - minY);
      const yMin = minY - spanY * 0.06, yMax = maxY + spanY * 0.08;
      const t0 = stats.pts[0].exT, t1 = Math.max(t0 + 86400, stats.pts[stats.pts.length - 1].exT);

      const showAtClientX = (clientX) => {
        const rect = svg.getBoundingClientRect();
        const mx = ((clientX - rect.left) / rect.width) * W;
        const tHover = t0 + Math.max(0, Math.min(1, (mx - padL) / plotW)) * (t1 - t0);
        let best = 0;
        let bd = Infinity;
        for (let i = 0; i < stats.pts.length; i++) {
          const d = Math.abs(stats.pts[i].exT - tHover);
          if (d < bd) { bd = d; best = i; }
        }
        const p = stats.pts[best];
        const px = padL + ((p.exT - t0) / (t1 - t0)) * plotW;
        const py = padT + (1 - ((isComp ? p.eq : p.cumR) - yMin) / (yMax - yMin)) * plotH;
        cx.setAttribute("x1", px.toFixed(1));
        cx.setAttribute("x2", px.toFixed(1));
        dot.setAttribute("cx", px.toFixed(1));
        dot.setAttribute("cy", py.toFixed(1));
        tip.classList.remove("hidden");
        const valTxt = isComp ? `$${Math.round(p.eq).toLocaleString()} (DD ${p.ddPct.toFixed(1)}%)` : `${p.cumR >= 0 ? "+" : ""}${p.cumR.toFixed(2)}R (DD ${p.ddR.toFixed(1)}R)`;
        tip.innerHTML = `<strong>${fmtDate(p.exT)}</strong> · ${p.sym.replace("USDT", "").replace("USD", "")}<br/>${p.isLong ? "LONG" : "SHORT"} ${kindLabel(p.kind)} · <span class="${p.r > 0 ? "up" : "down"}">${fmtSign(p.r, 2)}R</span><br/>${valTxt}`;
        const leftPct = Math.min(72, Math.max(4, (clientX - rect.left) / rect.width * 100));
        tip.style.left = `${leftPct}%`;
      };
      const hideTip = () => {
        tip.classList.add("hidden");
        cx.setAttribute("x1", "-10"); cx.setAttribute("x2", "-10");
        dot.setAttribute("cx", "-10"); dot.setAttribute("cy", "-10");
      };
      svg.addEventListener("mousemove", (ev) => showAtClientX(ev.clientX));
      svg.addEventListener("mouseleave", hideTip);
      svg.addEventListener("touchmove", (ev) => {
        if (ev.touches && ev.touches[0]) showAtClientX(ev.touches[0].clientX);
      }, { passive: true });
      svg.addEventListener("touchend", hideTip, { passive: true });
    }
  }

  function renderSummary(d) {
    const btc = d.assets.BTCUSD || {};
    return `
      <div class="rs-kpi-grid">
        <div class="rs-kpi">
          <div class="rs-kpi-k">Clean Trades (BTC)</div>
          <div class="rs-kpi-v">${(btc.total || 0).toLocaleString()}</div>
          <div class="rs-kpi-s">1m-exact fills · zero leaks</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Clean ≥5R Bounces</div>
          <div class="rs-kpi-v up">${btc.monster5RPct || 0}%</div>
          <div class="rs-kpi-s">Modern ≥2022: ${btc.modern5RPct || 0}%</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Blow-Through Rate</div>
          <div class="rs-kpi-v down">${btc.blowthroughPct || 0}%</div>
          <div class="rs-kpi-s">MAE ≥3 ATR & MFE &lt;1.5 ATR</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Kept / Dropped</div>
          <div class="rs-kpi-v">${d.keptCount} <span class="rs-muted">/ ${d.droppedCount}</span></div>
          <div class="rs-kpi-s">Consistent in all 3 coins &amp; both eras</div>
        </div>
      </div>

      <div class="rs-grid-3">
        <div class="rs-panel">
          <div class="rs-panel-title">✅ Core Winners</div>
          <ul class="rs-clean-list">
            <li><strong>4h Projected Cloud Tips + Sanyaku≥2:</strong> <strong>7/7 coins positive</strong> on Kumo Trail &amp; cap10 (+0.33R cap10, ≥2022 positive!).</li>
            <li><strong>4h+1d Bermuda Sniper:</strong> Lowest SL rate (61.4%), positive in ≥2022 on Fixed &amp; Kumo.</li>
            <li><strong>Flats (Ord≥2 + Sanyaku≥2):</strong> 7/7 coins positive with Kumo Trail (fat right tails).</li>
          </ul>
        </div>
        <div class="rs-panel">
          <div class="rs-panel-title">✕ What Failed (Killed)</div>
          <ul class="rs-clean-list">
            <li><strong>15m &amp; 1h:</strong> 0.08% fee eats -0.17R to -0.33R per trade (0/7 coins positive).</li>
            <li><strong>Late tip touches (&gt; c.end):</strong> -0.146R (1/7 coins).</li>
            <li><strong>Thick/Wide Bermudas (≥1.5/4 ATR):</strong> 83–85% stop-outs (-0.8R to -0.9R).</li>
          </ul>
        </div>
        <div class="rs-panel">
          <div class="rs-panel-title">🛡 4 Leaks Caught &amp; Fixed</div>
          <ul class="rs-clean-list">
            <li><strong>#1</strong> Pre-fill 1m TP/SL check (fake 61% → fixed).</li>
            <li><strong>#2</strong> Unfilled near-miss inside EV (fake 89% → removed).</li>
            <li><strong>#3</strong> Tip confirmation vs +26 projected cloud (fixed cleanly).</li>
            <li><strong>#4</strong> HTF <code>00:00 UTC</code> bar-open leak (fixed to <code>bar_close</code>).</li>
          </ul>
        </div>
      </div>
    `;
  }

  function renderHighR(d) {
    const assetRows = Object.entries(d.assets || {}).map(([sym, a]) => `
      <tr>
        <td class="mono"><strong>${sym}</strong></td>
        <td>${a.total.toLocaleString()}</td>
        <td class="up"><strong>${a.monster5RPct}%</strong> <span class="rs-muted">(${a.monster5R.toLocaleString()})</span></td>
        <td class="up">${a.modern5RPct}%</td>
        <td>${a.monster8RPct}%</td>
        <td class="down">${a.blowthroughPct}%</td>
        <td class="down">${a.modernBTPct}%</td>
        <td>${a.mfe90Atr} ATR</td>
      </tr>
    `).join("");

    const tfBlocks = Object.entries(d.tfRates || {}).map(([sym, rows]) => {
      const trs = rows.map((r) => `
        <div class="rs-yr-row">
          <span class="mono">${r.tf}</span>
          <div class="rs-track"><div class="rs-fill up" style="width:${Math.min(100, r.r5Pct * 5).toFixed(1)}%"></div></div>
          <span class="up">${r.r5Pct.toFixed(1)}%</span>
          <span class="rs-muted">BT ${r.btPct.toFixed(1)}% (n=${r.n.toLocaleString()})</span>
        </div>
      `).join("");
      return `<div class="rs-panel"><div class="rs-panel-title">${sym} · ≥5R Rate by TF</div>${trs}</div>`;
    }).join("");

    return `
      <div class="rs-panel">
        <div class="rs-panel-title">Base Rate: Clean Monster ≥5R vs Total Blow-Through</div>
        <div class="rs-muted" style="font-size:12px">${d.definition}</div>
        <div class="rs-table-scroll">
          <table class="rs-table">
            <thead>
              <tr><th>Asset</th><th>Total</th><th>≥5R (All)</th><th>≥5R (≥2022)</th><th>≥8R</th><th>Blow-Thru (All)</th><th>BT (≥2022)</th><th>MFE p90</th></tr>
            </thead>
            <tbody>${assetRows}</tbody>
          </table>
        </div>
      </div>
      <div class="rs-grid-3">${tfBlocks}</div>
    `;
  }

  function renderFeatures(d) {
    const keptCards = (d.keptFeatures || []).map((f) => {
      const barW = Math.max(0, Math.min(100, Math.abs(f.avgDMod) * 600));
      const aRows = Object.entries(f.perAsset || {}).map(([sym, a]) => `
        <div class="rs-fa-row">
          <span class="rs-fa-sym">${sym.replace("USD", "")}</span>
          <div class="rs-bpills">
            <span class="rs-bpill best">≥5R: ${a.modWinMean}</span>
            <span class="rs-bpill worst">BT: ${a.modLoseMean}</span>
            <span class="rs-bpill">d=${fmtSign(a.dMod, 3)}</span>
          </div>
        </div>
      `).join("");
      return `
        <div class="rs-panel rs-feat-card">
          <div class="rs-brow-top">
            <span class="rs-feat-name"><span class="rs-star">★</span> ${f.label}</span>
            <span class="rs-bev up">d=${fmtSign(f.avgDMod, 3)}</span>
          </div>
          <div class="rs-track"><div class="rs-fill up" style="width:${barW.toFixed(1)}%"></div></div>
          <div class="rs-feat-sub">${f.category} &nbsp;·&nbsp; <strong>${f.direction}</strong> &nbsp;·&nbsp; All-time d=${fmtSign(f.avgDAll, 3)}</div>
          <div class="rs-fa-list">${aRows}</div>
        </div>
      `;
    }).join("");

    const droppedRows = (d.droppedFeatures || []).map((f) => `
      <span class="rs-bpill">${f.label} <span class="rs-muted">(${fmtSign(f.avgDMod, 2)})</span></span>
    `).join("");

    return `
      <div class="rs-grid-feat">${keptCards}</div>
      <div class="rs-panel">
        <div class="rs-brow-top" style="cursor:pointer" id="toggleDroppedBtn">
          <span class="rs-panel-title" style="margin:0">Pruned / Noisy Features (${d.droppedCount})</span>
          <span class="rs-muted" style="font-size:12px">${showDropped ? "Hide ▲" : "Show ▼"}</span>
        </div>
        ${showDropped ? `<div class="rs-bpills" style="margin-top:6px">${droppedRows}</div>` : ""}
      </div>
    `;
  }

  function paint(container) {
    if (activeTab === "equity") {
      renderEquity(container);
      return;
    }
    if (loading) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">Loading research summary…</div>`;
      bindEvents(container);
      return;
    }
    if (loadError || !data) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">No research summary yet.<div class="rs-err">${loadError || ""}</div></div>`;
      bindEvents(container);
      return;
    }
    const body = activeTab === "highr"
      ? renderHighR(data)
      : (activeTab === "features" ? renderFeatures(data) : renderSummary(data));
    container.innerHTML = `${headerHtml()}${body}<div class="rs-foot">Updated ${data.generatedAt}</div>`;
    bindEvents(container);
  }

  function bindEvents(container) {
    container.querySelectorAll("[data-rtab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeTab = btn.getAttribute("data-rtab");
        App.renderStats(container, false);
      });
    });
    container.querySelectorAll("[data-eq-mkt]").forEach((btn) => {
      btn.addEventListener("click", () => { eqMarket = btn.getAttribute("data-eq-mkt"); eqCoin = "ALL"; renderEquity(container); });
    });
    container.querySelectorAll("[data-eq-coin]").forEach((btn) => {
      btn.addEventListener("click", () => { eqCoin = btn.getAttribute("data-eq-coin"); renderEquity(container); });
    });
    container.querySelectorAll("[data-eq-setup]").forEach((btn) => {
      btn.addEventListener("click", () => { eqSetup = btn.getAttribute("data-eq-setup"); renderEquity(container); });
    });
    container.querySelectorAll("[data-eq-exit]").forEach((btn) => {
      btn.addEventListener("click", () => { eqExit = btn.getAttribute("data-eq-exit"); renderEquity(container); });
    });
    container.querySelectorAll("[data-eq-tf]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextTf = btn.getAttribute("data-eq-tf");
        if (nextTf === eqTf && eqCache[nextTf]) return;
        eqTf = nextTf;
        if (eqCache[eqTf]) { eqData = eqCache[eqTf]; eqError = null; renderEquity(container); return; }
        await loadEquityTf(container, eqTf, false);
      });
    });
    container.querySelectorAll("[data-eq-scale]").forEach((btn) => {
      btn.addEventListener("click", () => { eqScale = btn.getAttribute("data-eq-scale"); renderEquity(container); });
    });
    const yrSel = container.querySelector("#eqYearSel");
    if (yrSel) yrSel.addEventListener("change", () => { eqYear = yrSel.value; if (eqYear === "ALL") eqMonth = "ALL"; renderEquity(container); });
    const moSel = container.querySelector("#eqMonthSel");
    if (moSel) moSel.addEventListener("change", () => { eqMonth = moSel.value; renderEquity(container); });
    const rst = container.querySelector("#eqPeriodReset");
    if (rst) rst.addEventListener("click", () => { eqYear = "ALL"; eqMonth = "ALL"; renderEquity(container); });
    container.querySelectorAll("[data-eq-yr-row]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const y = tr.getAttribute("data-eq-yr-row");
        eqYear = eqYear === y ? "ALL" : y;
        eqMonth = "ALL";
        renderEquity(container);
      });
    });
    container.querySelectorAll("[data-eq-mo-row]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const m = tr.getAttribute("data-eq-mo-row");
        eqMonth = eqMonth === m ? "ALL" : m;
        renderEquity(container);
      });
    });
    const td = container.querySelector("#toggleDroppedBtn");
    if (td) td.addEventListener("click", () => { showDropped = !showDropped; paint(container); });
    const ref = container.querySelector("#pStatsRefreshBtn");
    if (ref) ref.addEventListener("click", () => App.renderStats(container, true));
    const close = container.querySelector("#rsCloseBtn");
    if (close && App.closeResearch) close.addEventListener("click", () => App.closeResearch());
  }

  async function loadEquityTf(container, tf, force = false) {
    if (!force && eqCache[tf]) { eqData = eqCache[tf]; eqError = null; renderEquity(container); return; }
    eqLoading = true; eqError = null; renderEquity(container);
    try {
      const payload = await App.api.getEquity(tf);
      eqCache[tf] = payload;
      eqData = payload;
    } catch (err) {
      eqError = err.message || `Missing equity curves for ${tf}`;
    } finally {
      eqLoading = false;
      renderEquity(container);
    }
  }

  App.renderStats = async function renderStats(container, force = false) {
    if (!container) return;
    if (activeTab === "equity") {
      await loadEquityTf(container, eqTf, force);
      return;
    }
    if (!force && (data || loadError)) { paint(container); return; }
    loading = true; loadError = null; paint(container);
    try { data = await App.api.getResearch(); }
    catch (err) { loadError = err.message || "Missing research summary"; }
    finally { loading = false; paint(container); }
  };
})(window);
