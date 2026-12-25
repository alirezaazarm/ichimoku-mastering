/* Full-screen Research page: Equity ($ Multi-TF Simulator) & Compare (930 TF-Combo Leaderboard). */
(function (root) {
  "use strict";

  const App = root.TradeApp;
  const SPLIT_2022 = Math.floor(Date.UTC(2022, 0, 1) / 1000);
  const TS_2024 = Math.floor(Date.UTC(2024, 0, 1) / 1000);
  const NATIVE_TFS = ["15m", "1h", "4h", "1d", "1w"];
  const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  // Precompute all 31 non-empty subsets of NATIVE_TFS (2^5 - 1 = 31)
  const TF_SUBSETS = (() => {
    const out = [];
    for (let mask = 1; mask < (1 << NATIVE_TFS.length); mask++) {
      const sub = [];
      for (let i = 0; i < NATIVE_TFS.length; i++) {
        if (mask & (1 << i)) sub.push(NATIVE_TFS[i]);
      }
      out.push(sub);
    }
    out.sort((a, b) => a.length - b.length || a.join("+").localeCompare(b.join("+")));
    return out;
  })();

  const SETUP_LIST = [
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
  ];
  const COMPARE_SETUPS = SETUP_LIST.map(([k]) => k).filter((k) => k !== "combined");
  const SETUP_LABEL = Object.fromEntries(SETUP_LIST);
  const SETUP_SHORT = {
    dbl_ichi: "DblIchi",
    all5_align: "All5",
    double_pinch: "Pinch",
    kumobo_base: "KumoBO*",
    kumobo_mid: "KumoDD",
    futsqueeze: "Squeeze",
    futtwist: "Twist",
    combined: "Combined",
    proj_tips: "Tip",
    bermuda: "Bermuda",
    flats: "Flat",
  };
  const EXIT_LIST = [
    ["kumo_trail", "Kumo Trail"],
    ["kijun_trail", "Kijun Trail"],
    ["fixed_1_2", "Fixed 1:2"],
  ];
  const EXIT_LABEL = Object.fromEntries(EXIT_LIST);

  // Shared account & overlap settings
  let activeTab = "equity"; // "equity" | "compare"
  let eqStartBal = 1000;
  let eqRiskPct = 1; // 0.5 | 1 | 2
  let eqScale = "comp"; // "comp" | "fix" | "r"
  let ddMode = "abs"; // "abs" (vs Start $) | "rel" (Peak-to-Trough)
  let overlapMode = "per_symbol"; // "per_symbol" (1/Pair) | "per_tf" (Per TF)

  // Equity tab state (multi-select native TFs!)
  let eqMarket = "ALL";
  let eqCoin = "ALL";
  let eqSetup = "kumobo_base";
  let eqExit = "kumo_trail";
  let eqTfs = new Set(["4h", "1w"]); // #1 ALL-TIME 1/Pair winner (R/DD 44.1)!
  let eqYear = "ALL";
  let eqMonth = "ALL";

  // Compare tab state
  let cmpMarket = "ALL";
  let cmpCoin = "ALL";
  let cmpTfScope = "ALL"; // "ALL" | "15m" | "1h" | "4h" | "1d" | "1w"
  let cmpCombos = "all31"; // "all31" | "single"
  let cmpLimit = 10; // 10 | 25 | 0 (All)
  let cmpFromYear = "ALL";
  let cmpToYear = "ALL";
  let cmpMinTrades = 50;
  let cmpSortKey = "rDd";
  let cmpSortDir = "desc";
  let cmpLoadingMsg = "";
  let cmpError = null;
  let cmpCacheKey = "";
  let cmpRowsCache = [];

  // Shared cached datasets
  const eqCache = {}; // tf -> payload
  let tfCombosCache = null; // precomputed 930-combo JSON
  let eqError = null;
  let eqLoadingMsg = "";

  const fmtSign = (v, d = 3) => `${v >= 0 ? "+" : ""}${Number(v).toFixed(d)}`;
  const fmtDate = (ts) => new Date(ts * 1000).toISOString().slice(0, 10);
  const shortSym = (s) => s.replace("USDT", "").replace("USD", "");
  const eqTfLabel = () => NATIVE_TFS.filter((t) => eqTfs.has(t)).join("+");

  function fmtUsd(val, showSign = false) {
    if (!Number.isFinite(val)) return "$—";
    const sign = val < 0 ? "-" : (showSign && val > 0 ? "+" : "");
    const abs = Math.abs(val);
    if (abs >= 1e12) return `${sign}$${abs.toExponential(1)}`;
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e4) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
    return `${sign}$${Math.round(abs).toLocaleString()}`;
  }

  function fmtUsdAxis(val) {
    if (!Number.isFinite(val)) return "$—";
    const sign = val < 0 ? "-" : "";
    const abs = Math.abs(val);
    if (abs >= 1e12) return `${sign}$${abs.toExponential(0)}`;
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(1)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(1)}M`;
    if (abs >= 1e4) return `${sign}$${(abs / 1e3).toFixed(0)}K`;
    return `${sign}$${Math.round(abs).toLocaleString()}`;
  }

  function getKnownAssets() {
    const anyPayload = Object.values(eqCache)[0];
    if (!anyPayload) return { assets: [], assetMarkets: {} };
    return { assets: anyPayload.assets || [], assetMarkets: anyPayload.assetMarkets || {} };
  }

  function headerHtml() {
    return `
      <header class="rs-header">
        <div class="rs-header-left">
          <div class="rs-title-row">
            <h1 class="rs-title">Research</h1>
            <span class="rs-badge">Zero-Leak · Bar-Close</span>
          </div>
          <p class="rs-sub">24 Assets: Crypto (7) · Forex (7) · Commodity (5) · Index (5) &nbsp;·&nbsp; Next-bar open · SL before TP · <code>docs/RESEARCH_JOURNAL.md</code></p>
        </div>
        <div class="rs-header-controls">
          <div class="rs-tabs" role="tablist">
            <button type="button" class="rs-tab ${activeTab === "equity" ? "active" : ""}" data-rtab="equity">Equity</button>
            <button type="button" class="rs-tab ${activeTab === "compare" ? "active" : ""}" data-rtab="compare">Compare</button>
          </div>
          <button type="button" class="rs-icon-btn" id="pStatsRefreshBtn" title="Reload">↻</button>
          <button type="button" class="rs-icon-btn" id="rsCloseBtn" title="Back to chart (Esc)">✕</button>
        </div>
      </header>
    `;
  }

  function _calcMetrics(trades) {
    const startBal = Math.max(10, Number(eqStartBal) || 1000);
    const riskFrac = Math.max(0.001, Math.min(0.2, (Number(eqRiskPct) || 1) / 100));
    const fixRiskUsd = startBal * riskFrac;

    let cumR = 0, peakR = 0, maxDdR = 0;
    let eqComp = startBal, peakComp = startBal, maxDdCompPct = 0, maxDdCompUsd = 0, minEqComp = startBal;
    let eqFix = startBal, peakFix = startBal, maxDdFixPct = 0, maxDdFixUsd = 0, minEqFix = startBal;
    let minCumR = 0;
    let wins = 0, posSum = 0, negSum = 0;
    let blown = false;
    const pts = [];

    for (let i = 0; i < trades.length; i++) {
      const tr = trades[i];
      const r = tr.r;
      if (r > 0) { wins++; posSum += r; } else { negSum += -r; }

      cumR += r;
      if (cumR > peakR) peakR = cumR;
      if (cumR < minCumR) minCumR = cumR;
      const ddR = cumR - peakR;
      if (ddR < maxDdR) maxDdR = ddR;
      const absDdR = Math.min(0, cumR);

      if (!blown) {
        eqComp = eqComp * (1 + riskFrac * r);
        if (eqComp <= 1) { eqComp = 0; blown = true; }
      }
      if (eqComp > peakComp) peakComp = eqComp;
      if (eqComp < minEqComp) minEqComp = eqComp;
      const ddCompUsd = eqComp - peakComp;
      const ddCompPct = peakComp > 0 ? (ddCompUsd / peakComp) * 100 : -100;
      if (ddCompPct < maxDdCompPct) maxDdCompPct = ddCompPct;
      if (ddCompUsd < maxDdCompUsd) maxDdCompUsd = ddCompUsd;
      const absDdCompUsd = Math.min(0, eqComp - startBal);
      const absDdCompPct = (absDdCompUsd / startBal) * 100;

      eqFix = startBal + fixRiskUsd * cumR;
      if (eqFix > peakFix) peakFix = eqFix;
      if (eqFix < minEqFix) minEqFix = eqFix;
      const ddFixUsd = eqFix - peakFix;
      const ddFixPct = peakFix > 0 ? (ddFixUsd / peakFix) * 100 : -100;
      if (ddFixUsd < maxDdFixUsd) maxDdFixUsd = ddFixUsd;
      if (ddFixPct < maxDdFixPct) maxDdFixPct = ddFixPct;
      const absDdFixUsd = Math.min(0, eqFix - startBal);
      const absDdFixPct = (absDdFixUsd / startBal) * 100;

      pts.push({
        ...tr,
        cumR, ddR, absDdR,
        eqComp, ddCompPct, ddCompUsd, absDdCompUsd, absDdCompPct,
        eqFix, ddFixUsd, ddFixPct, absDdFixUsd, absDdFixPct,
      });
    }

    const n = trades.length;
    const rDd = maxDdR < -1e-6 ? cumR / Math.abs(maxDdR) : (cumR > 0 ? 999 : 0);
    const absDdCompUsd = Math.min(0, minEqComp - startBal);
    const absDdCompPct = (absDdCompUsd / startBal) * 100;
    const absDdFixUsd = Math.min(0, minEqFix - startBal);
    const absDdFixPct = (absDdFixUsd / startBal) * 100;
    const absDdR = Math.min(0, minCumR);
    return {
      pts, n, wins, wr: n ? (100 * wins) / n : 0,
      pf: negSum > 1e-9 ? posSum / negSum : (posSum > 0 ? 99 : 0),
      totalR: cumR, avgR: n ? cumR / n : 0, maxDdR, absDdR, rDd,
      startBal, fixRiskUsd, blown,
      finalComp: eqComp, retCompPct: ((eqComp - startBal) / startBal) * 100,
      maxDdCompPct, maxDdCompUsd, absDdCompUsd, absDdCompPct,
      finalFix: eqFix, retFixPct: ((eqFix - startBal) / startBal) * 100,
      maxDdFixPct, maxDdFixUsd, absDdFixUsd, absDdFixPct,
    };
  }

  function _dedupeByMode(filtered, perSymbol) {
    filtered.sort((a, b) => a.t - b.t || (a.kind === "bermuda" ? -1 : 1));
    const lastExit = {};
    const out = [];
    for (let i = 0; i < filtered.length; i++) {
      const tr = filtered[i];
      const key = perSymbol ? tr.sym : `${tr.sym}|${tr.tf}`;
      if (tr.t <= (lastExit[key] || -1)) continue;
      lastExit[key] = tr.exT;
      out.push(tr);
    }
    out.sort((a, b) => a.exT - b.exT || a.t - b.t);
    return out;
  }

  function _collectEquityTrades() {
    const merged = [];
    for (const tf of NATIVE_TFS) {
      if (!eqTfs.has(tf)) continue;
      const payload = eqCache[tf];
      if (!payload || !payload.trades) continue;
      const raw = payload.trades;
      for (let i = 0; i < raw.length; i++) {
        const t = raw[i];
        if (eqMarket !== "ALL" && (t.m || "crypto") !== eqMarket) continue;
        if (eqCoin !== "ALL" && t.s !== eqCoin) continue;
        if (eqSetup === "combined") {
          if (t.k !== "kumobo_base" && t.k !== "proj_tips" && t.k !== "bermuda") continue;
        } else if (t.k !== eqSetup) {
          continue;
        }
        const ex = t.e[eqExit];
        if (!ex) continue;
        merged.push({
          sym: t.s, tf: t.tf, kind: t.k, t: t.t, exT: ex[1], ep: t.ep, exP: ex[2],
          isLong: t.d === 1, r: Number(ex[0]),
        });
      }
    }
    return _dedupeByMode(merged, overlapMode === "per_symbol");
  }

  function _activeMonths(trades) {
    if (!trades.length) return 1;
    const d0 = new Date(trades[0].t * 1000);
    const d1 = new Date(trades[trades.length - 1].t * 1000);
    return Math.max(1, (d1.getUTCFullYear() - d0.getUTCFullYear()) * 12 + (d1.getUTCMonth() - d0.getUTCMonth()) + 1);
  }

  function computeSeries() {
    const allTrades = _collectEquityTrades();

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
      const ms = list.map((tr) => new Date(tr.t * 1000).getUTCMonth());
      const firstM = Math.min(...ms), lastM = Math.max(...ms);
      let months = 12;
      if (yr === minYr && yr === maxYr) months = Math.max(1, lastM - firstM + 1);
      else if (yr === minYr) months = Math.max(1, 12 - firstM);
      else if (yr === maxYr) months = Math.max(1, lastM + 1);
      const avgMoR = m.totalR / months;
      const avgMoCompPct = m.finalComp > 0 ? (Math.pow(m.finalComp / m.startBal, 1 / months) - 1) * 100 : -100;
      const avgMoFixUsd = (m.finalFix - m.startBal) / months;
      return { year: yr, months, ...m, avgMoR, avgMoCompPct, avgMoFixUsd };
    });

    const trades = allTrades.filter((tr) => {
      const dt = new Date(tr.t * 1000);
      if (eqYear !== "ALL" && String(dt.getUTCFullYear()) !== eqYear) return false;
      if (eqMonth !== "ALL" && String(dt.getUTCMonth() + 1) !== eqMonth) return false;
      return true;
    });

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
    const totalMonths = _activeMonths(trades);
    const avgMoR = active.totalR / totalMonths;
    const avgMoCompPct = active.finalComp > 0 ? (Math.pow(active.finalComp / active.startBal, 1 / totalMonths) - 1) * 100 : -100;
    const avgMoFixUsd = (active.finalFix - active.startBal) / totalMonths;

    return { ...active, years, yearlyRows, monthlyRows, totalMonths, avgMoR, avgMoCompPct, avgMoFixUsd };
  }

  function _metricVal(p) {
    if (eqScale === "comp") return p.eqComp;
    if (eqScale === "fix") return p.eqFix;
    return p.cumR;
  }

  function _ddVal(p) {
    if (eqScale === "comp") return ddMode === "abs" ? p.absDdCompPct : p.ddCompPct;
    if (eqScale === "fix") return ddMode === "abs" ? p.absDdFixUsd : p.ddFixUsd;
    return ddMode === "abs" ? p.absDdR : p.ddR;
  }

  function buildEquitySvg(stats) {
    const pts = stats.pts;
    if (!pts.length) {
      return `<div class="rs-empty">No trades match this filter combination.</div>`;
    }
    const W = 980, H = 260, DD_H = 82;
    const padL = 62, padR = 16, padT = 18, padB = 22;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const isUsd = eqScale === "comp" || eqScale === "fix";
    const ys = pts.map(_metricVal);
    const baseVal = isUsd ? stats.startBal : 0;
    const minY = Math.min(baseVal, ...ys);
    const maxY = Math.max(baseVal, ...ys);
    const spanY = Math.max(isUsd ? Math.max(20, stats.startBal * 0.05) : 2, maxY - minY);
    const yMin = minY - spanY * 0.06;
    const yMax = maxY + spanY * 0.08;

    const t0 = pts[0].exT;
    const t1 = Math.max(t0 + 86400, pts[pts.length - 1].exT);
    const xOf = (t) => padL + ((t - t0) / (t1 - t0)) * plotW;
    const yOf = (v) => padT + (1 - (v - yMin) / (yMax - yMin)) * plotH;

    const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.exT).toFixed(1)},${yOf(_metricVal(p)).toFixed(1)}`).join(" ");
    const baseY = yOf(baseVal);
    const areaD = `M${xOf(pts[0].exT).toFixed(1)},${baseY.toFixed(1)} ${pts.map((p) => `L${xOf(p.exT).toFixed(1)},${yOf(_metricVal(p)).toFixed(1)}`).join(" ")} L${xOf(pts[pts.length - 1].exT).toFixed(1)},${baseY.toFixed(1)} Z`;

    const finalMetric = eqScale === "comp" ? stats.finalComp : (eqScale === "fix" ? stats.finalFix : stats.totalR);
    const isPositive = finalMetric >= baseVal;
    const strokeCol = isPositive ? "#10b981" : "#ef4444";
    const fillId = isPositive ? "eqGradPos" : "eqGradNeg";

    let gridHtml = "";
    for (let i = 0; i <= 4; i++) {
      const val = yMin + ((yMax - yMin) * i) / 4;
      const gy = yOf(val);
      const lbl = isUsd ? fmtUsdAxis(val) : `${val >= 0 ? "+" : ""}${val.toFixed(0)}R`;
      gridHtml += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="rgba(255,255,255,0.06)" />`;
      gridHtml += `<text x="${padL - 8}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" fill="#6b7280" font-size="10" font-family="JetBrains Mono,monospace">${lbl}</text>`;
    }

    let splitHtml = "";
    if (SPLIT_2022 > t0 && SPLIT_2022 < t1) {
      const sx = xOf(SPLIT_2022);
      splitHtml = `
        <line x1="${sx.toFixed(1)}" y1="${padT}" x2="${sx.toFixed(1)}" y2="${H - padB}" stroke="rgba(245,158,11,0.55)" stroke-dasharray="4,4" />
        <text x="${(sx + 4).toFixed(1)}" y="${padT + 10}" fill="#f59e0b" font-size="10" font-family="JetBrains Mono,monospace">2022</text>
      `;
    }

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

    const dds = pts.map(_ddVal);
    const minDd = Math.min(eqScale === "comp" ? -5 : (eqScale === "fix" ? -Math.max(20, stats.fixRiskUsd * 2) : -2), ...dds);
    const ddY = (v) => 8 + (v / minDd) * (DD_H - 18);
    const ddArea = `M${xOf(pts[0].exT).toFixed(1)},8 ${pts.map((p) => `L${xOf(p.exT).toFixed(1)},${ddY(_ddVal(p)).toFixed(1)}`).join(" ")} L${xOf(pts[pts.length - 1].exT).toFixed(1)},8 Z`;
    const ddMaxTxt = ddMode === "abs"
      ? (eqScale === "comp"
        ? `abs vs ${fmtUsd(stats.startBal)}: ${stats.absDdCompPct.toFixed(1)}% (${fmtUsd(stats.absDdCompUsd)})`
        : (eqScale === "fix"
          ? `abs vs ${fmtUsd(stats.startBal)}: ${fmtUsd(stats.absDdFixUsd)} (${stats.absDdFixPct.toFixed(1)}%)`
          : `abs vs 0R: ${stats.absDdR.toFixed(1)}R`))
      : (eqScale === "comp"
        ? `peak-to-trough max ${stats.maxDdCompPct.toFixed(1)}%`
        : (eqScale === "fix"
          ? `peak-to-trough max ${fmtUsd(stats.maxDdFixUsd)} (${stats.maxDdFixPct.toFixed(1)}%)`
          : `peak-to-trough max ${stats.maxDdR.toFixed(1)}R`));
    const ddAxisTxt = eqScale === "comp"
      ? `${minDd.toFixed(0)}%`
      : (eqScale === "fix" ? fmtUsdAxis(minDd) : `${minDd.toFixed(0)}R`);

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
        <div class="eq-dd-label">Drawdown (${ddMaxTxt})</div>
        <svg viewBox="0 0 ${W} ${DD_H}" class="eq-dd-svg" preserveAspectRatio="none">
          <line x1="${padL}" y1="8" x2="${W - padR}" y2="8" stroke="rgba(255,255,255,0.12)" />
          <path d="${ddArea}" fill="rgba(239,68,68,0.22)" stroke="rgba(239,68,68,0.65)" stroke-width="1.2" />
          <text x="${padL - 8}" y="${DD_H - 12}" text-anchor="end" fill="#ef4444" font-size="9.5" font-family="JetBrains Mono,monospace">${ddAxisTxt}</text>
        </svg>
      </div>
    `;
  }

  function accountControlsHtml() {
    const riskBtns = [0.5, 1, 2]
      .map((rp) => `<button type="button" class="rs-chip ${eqRiskPct === rp ? "active" : ""}" data-eq-risk="${rp}">${rp}%</button>`)
      .join("");
    return `
      <span class="eq-ctrl-lbl eq-spacer">Start $</span>
      <input type="number" id="eqStartBalInp" class="eq-num-input" min="50" max="10000000" step="100" value="${eqStartBal}" aria-label="Starting balance USD" />
      <span class="eq-ctrl-lbl eq-spacer">Risk</span>
      <div class="rs-sym-group">${riskBtns}</div>
      <span class="eq-ctrl-lbl eq-spacer">Scale</span>
      <div class="rs-sym-group">
        <button type="button" class="rs-chip ${eqScale === "comp" ? "active" : ""}" data-eq-scale="comp">$ Comp</button>
        <button type="button" class="rs-chip ${eqScale === "fix" ? "active" : ""}" data-eq-scale="fix">$ Fixed</button>
        <button type="button" class="rs-chip ${eqScale === "r" ? "active" : ""}" data-eq-scale="r">Cum R</button>
      </div>
      <span class="eq-ctrl-lbl eq-spacer">DD</span>
      <div class="rs-sym-group">
        <button type="button" class="rs-chip ${ddMode === "abs" ? "active" : ""}" data-dd-mode="abs" title="Absolute Drawdown below initial balance (MT4/MT5 / Prop style)">vs Start $</button>
        <button type="button" class="rs-chip ${ddMode === "rel" ? "active" : ""}" data-dd-mode="rel" title="Relative Peak-to-Trough Drawdown">Peak→Low</button>
      </div>
    `;
  }

  function overlapControlHtml() {
    return `
      <span class="eq-ctrl-lbl eq-spacer">Overlap</span>
      <div class="rs-sym-group">
        <button type="button" class="rs-chip ${overlapMode === "per_symbol" ? "active" : ""}" data-ov-mode="per_symbol" title="Max 1 open position per pair across selected TFs">1/Pair</button>
        <button type="button" class="rs-chip ${overlapMode === "per_tf" ? "active" : ""}" data-ov-mode="per_tf" title="Allow 1 position per (pair, TF)">Per TF</button>
      </div>
    `;
  }

  function renderEquity(container) {
    if (eqLoadingMsg) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">${eqLoadingMsg}</div>`;
      bindEvents(container);
      return;
    }
    const { assets: allAssets, assetMarkets } = getKnownAssets();
    if (eqError || !allAssets.length) {
      container.innerHTML = `${headerHtml()}<div class="rs-empty">Equity curves unavailable.<div class="rs-err">${eqError || ""}</div></div>`;
      bindEvents(container);
      return;
    }

    const stats = computeSeries();
    const visAssets = eqMarket === "ALL" ? allAssets : allAssets.filter((s) => (assetMarkets[s] || "crypto") === eqMarket);
    if (eqCoin !== "ALL" && !visAssets.includes(eqCoin)) eqCoin = "ALL";
    const anyPayload = Object.values(eqCache)[0] || {};
    const tfLbl = eqTfLabel();

    const mktBtns = [
      ["ALL", `ALL ${allAssets.length}`],
      ["crypto", "Crypto"],
      ["forex", "Forex"],
      ["commodity", "Commodity"],
      ["index", "Index"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${eqMarket === k ? "active" : ""}" data-eq-mkt="${k}">${lbl}</button>`).join("");
    const coinBtns = ["ALL", ...visAssets]
      .map((c) => `<button type="button" class="rs-chip ${eqCoin === c ? "active" : ""}" data-eq-coin="${c}">${c === "ALL" ? `ALL ${visAssets.length}` : shortSym(c)}</button>`)
      .join("");
    const setupBtns = SETUP_LIST
      .map(([k, lbl]) => `<button type="button" class="rs-chip ${eqSetup === k ? "active" : ""}" data-eq-setup="${k}">${lbl}</button>`)
      .join("");
    const exitBtns = EXIT_LIST
      .map(([k, lbl]) => `<button type="button" class="rs-chip ${eqExit === k ? "active" : ""}" data-eq-exit="${k}">${lbl}</button>`)
      .join("");
    const tfBtns = NATIVE_TFS
      .map((tf) => `<button type="button" class="rs-chip ${eqTfs.has(tf) ? "active" : ""}" data-eq-tf-toggle="${tf}" title="Toggle ${tf} in portfolio">${tf}</button>`)
      .join("");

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
      let totVal, moVal, ddVal, isPos;
      if (eqScale === "comp") {
        totVal = `${fmtUsd(y.finalComp)} (${y.retCompPct >= 0 ? "+" : ""}${y.retCompPct.toFixed(0)}%)`;
        moVal = `${y.avgMoCompPct >= 0 ? "+" : ""}${y.avgMoCompPct.toFixed(2)}%`;
        ddVal = ddMode === "abs" ? `${y.absDdCompPct.toFixed(1)}% (${fmtUsd(y.absDdCompUsd)})` : `${y.maxDdCompPct.toFixed(1)}%`;
        isPos = y.retCompPct >= 0;
      } else if (eqScale === "fix") {
        totVal = `${fmtUsd(y.finalFix)} (${fmtUsd(y.finalFix - y.startBal, true)})`;
        moVal = `${fmtUsd(y.avgMoFixUsd, true)}/mo`;
        ddVal = ddMode === "abs" ? `${fmtUsd(y.absDdFixUsd)}` : `${fmtUsd(y.maxDdFixUsd)}`;
        isPos = y.finalFix >= y.startBal;
      } else {
        totVal = `${y.totalR >= 0 ? "+" : ""}${y.totalR.toFixed(1)}R`;
        moVal = `${y.avgMoR >= 0 ? "+" : ""}${y.avgMoR.toFixed(2)}R`;
        ddVal = ddMode === "abs" ? `${y.absDdR.toFixed(1)}R` : `${y.maxDdR.toFixed(1)}R`;
        isPos = y.totalR >= 0;
      }
      const cls = isPos ? "up" : "down";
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
            <thead><tr><th>Month</th><th>Trades</th><th>Win%</th><th>PnL / Return</th><th>${ddMode === "abs" ? "Abs DD" : "Max DD"}</th></tr></thead>
            <tbody>
              ${stats.monthlyRows.map((m) => {
                let rv, dv, isPos;
                if (eqScale === "comp") {
                  rv = `${m.retCompPct >= 0 ? "+" : ""}${m.retCompPct.toFixed(1)}% (${fmtUsd(m.finalComp - m.startBal, true)})`;
                  dv = ddMode === "abs" ? `${m.absDdCompPct.toFixed(1)}%` : `${m.maxDdCompPct.toFixed(1)}%`;
                  isPos = m.retCompPct >= 0;
                } else if (eqScale === "fix") {
                  rv = `${fmtUsd(m.finalFix - m.startBal, true)} (${m.totalR >= 0 ? "+" : ""}${m.totalR.toFixed(1)}R)`;
                  dv = ddMode === "abs" ? `${fmtUsd(m.absDdFixUsd)}` : `${fmtUsd(m.maxDdFixUsd)}`;
                  isPos = m.finalFix >= m.startBal;
                } else {
                  rv = `${m.totalR >= 0 ? "+" : ""}${m.totalR.toFixed(2)}R`;
                  dv = ddMode === "abs" ? `${m.absDdR.toFixed(1)}R` : `${m.maxDdR.toFixed(1)}R`;
                  isPos = m.totalR >= 0;
                }
                const ac = eqMonth === String(m.month) ? " active" : "";
                return `<tr class="eq-year-row${ac}" data-eq-mo-row="${m.month}"><td class="mono"><strong>${MONTH_NAMES[m.month - 1]}</strong></td><td class="mono">${m.n}</td><td class="mono">${m.wr.toFixed(1)}%</td><td class="${isPos ? "up" : "down"}"><strong>${rv}</strong></td><td class="down">${dv}</td></tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    ` : "";

    let kpiTitle, kpiVal, kpiSub, kpiPos, moValTxt, ddLbl, ddValTxt, ddSubTxt, yrModeLbl;
    const startTag = fmtUsd(stats.startBal);
    const isAbs = ddMode === "abs";
    if (eqScale === "comp") {
      kpiTitle = `Final Equity (${startTag}, ${eqRiskPct}% Comp) · ${periodLabel}`;
      kpiVal = `${fmtUsd(stats.finalComp)} <span class="rs-kpi-inline">(${stats.retCompPct >= 0 ? "+" : ""}${stats.retCompPct.toFixed(0)}%)</span>`;
      kpiSub = `Fixed $${Math.round(stats.fixRiskUsd)}/R: ${fmtUsd(stats.finalFix)} · avg ${fmtSign(stats.avgR, 3)}R`;
      kpiPos = stats.finalComp >= stats.startBal;
      moValTxt = `${stats.avgMoCompPct >= 0 ? "+" : ""}${stats.avgMoCompPct.toFixed(2)}% / mo`;
      ddLbl = isAbs ? `Abs DD (vs ${startTag})` : "Max DD (Peak→Low)";
      ddValTxt = isAbs ? `${stats.absDdCompPct.toFixed(1)}%` : `${stats.maxDdCompPct.toFixed(1)}%`;
      ddSubTxt = isAbs
        ? `${fmtUsd(stats.absDdCompUsd)} below start · Peak→Low ${stats.maxDdCompPct.toFixed(1)}%`
        : `Abs vs ${startTag}: ${stats.absDdCompPct.toFixed(1)}% (${fmtUsd(stats.absDdCompUsd)})`;
      yrModeLbl = `${eqRiskPct}% Comp · standalone ${startTag}/yr`;
    } else if (eqScale === "fix") {
      kpiTitle = `Final Equity (${startTag}, $${Math.round(stats.fixRiskUsd)}/R Fixed) · ${periodLabel}`;
      kpiVal = `${fmtUsd(stats.finalFix)} <span class="rs-kpi-inline">(${fmtUsd(stats.finalFix - stats.startBal, true)})</span>`;
      kpiSub = `${stats.totalR >= 0 ? "+" : ""}${stats.totalR.toFixed(1)}R · avg ${fmtSign(stats.avgR, 3)}R / trade`;
      kpiPos = stats.finalFix >= stats.startBal;
      moValTxt = `${fmtUsd(stats.avgMoFixUsd, true)} / mo`;
      ddLbl = isAbs ? `Abs DD (vs ${startTag})` : "Max DD (Peak→Low)";
      ddValTxt = isAbs ? `${fmtUsd(stats.absDdFixUsd)}` : `${fmtUsd(stats.maxDdFixUsd)}`;
      ddSubTxt = isAbs
        ? `${stats.absDdFixPct.toFixed(1)}% below start · Peak→Low ${fmtUsd(stats.maxDdFixUsd)}`
        : `Abs vs ${startTag}: ${fmtUsd(stats.absDdFixUsd)} (${stats.absDdFixPct.toFixed(1)}%)`;
      yrModeLbl = `Fixed $${Math.round(stats.fixRiskUsd)}/R · standalone ${startTag}/yr`;
    } else {
      kpiTitle = `Total Return · ${periodLabel}`;
      kpiVal = `${stats.totalR >= 0 ? "+" : ""}${stats.totalR.toFixed(1)}R`;
      kpiSub = `Fixed ${startTag}: ${fmtUsd(stats.finalFix)} · avg ${fmtSign(stats.avgR, 3)}R`;
      kpiPos = stats.totalR >= 0;
      moValTxt = `${stats.avgMoR >= 0 ? "+" : ""}${stats.avgMoR.toFixed(2)}R / mo`;
      ddLbl = isAbs ? "Abs DD (vs 0R)" : "Max DD (Peak→Low)";
      ddValTxt = isAbs ? `${stats.absDdR.toFixed(1)}R` : `${stats.maxDdR.toFixed(1)}R`;
      ddSubTxt = isAbs
        ? `Peak→Low: ${stats.maxDdR.toFixed(1)}R · R/DD ${stats.rDd.toFixed(1)}x`
        : `Abs vs 0R: ${stats.absDdR.toFixed(1)}R · R/DD ${stats.rDd.toFixed(1)}x`;
      yrModeLbl = "Cum R";
    }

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
          <span class="eq-ctrl-lbl" title="Select one or multiple native timeframes">TFs</span>
          <div class="rs-sym-group eq-scroll-group">${tfBtns}</div>
          ${overlapControlHtml()}
          <span class="eq-ctrl-lbl eq-spacer">Exit</span>
          <div class="rs-sym-group eq-scroll-group">${exitBtns}</div>
          ${accountControlsHtml()}
          <span class="eq-ctrl-lbl eq-spacer">Period</span>
          <select id="eqYearSel" class="eq-select" aria-label="Year">${yearOpts}</select>
          <select id="eqMonthSel" class="eq-select" aria-label="Month">${monthOpts}</select>
          ${(eqYear !== "ALL" || eqMonth !== "ALL") ? `<button type="button" class="eq-reset-btn" id="eqPeriodReset">Reset</button>` : ""}
        </div>
      </div>

      <div class="rs-kpi-grid">
        <div class="rs-kpi">
          <div class="rs-kpi-k">${kpiTitle}</div>
          <div class="rs-kpi-v ${kpiPos ? "up" : "down"}">${kpiVal}</div>
          <div class="rs-kpi-s">${kpiSub}</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Avg Monthly</div>
          <div class="rs-kpi-v ${kpiPos ? "up" : "down"}">${moValTxt}</div>
          <div class="rs-kpi-s">over ${stats.totalMonths} active mo</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">${ddLbl}</div>
          <div class="rs-kpi-v down">${ddValTxt}</div>
          <div class="rs-kpi-s">${ddSubTxt}</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Win Rate / PF</div>
          <div class="rs-kpi-v">${stats.wr.toFixed(1)}% <span class="rs-muted">· ${stats.pf >= 99 ? "∞" : stats.pf.toFixed(2)}</span></div>
          <div class="rs-kpi-s">${stats.wins}W / ${stats.n - stats.wins}L</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">Positions Opened</div>
          <div class="rs-kpi-v">${stats.n.toLocaleString()}</div>
          <div class="rs-kpi-s">${tfLbl} (${overlapMode === "per_symbol" ? "1/Pair" : "Per TF"}) · ${(stats.n / Math.max(1, stats.totalMonths)).toFixed(1)}/mo</div>
        </div>
      </div>

      <div class="rs-panel">${buildEquitySvg(stats)}</div>

      ${monthlySection}

      <div class="rs-panel">
        <div class="eq-panel-hdr">
          <div class="rs-panel-title">Yearly Performance (${yrModeLbl})</div>
          <span class="eq-panel-hint">Tap a year to zoom curve</span>
        </div>
        <div class="rs-table-scroll">
          <table class="rs-table rs-clickable">
            <thead><tr><th>Year</th><th>Trades</th><th>Win%</th><th>Avg / Mo</th><th>Total</th><th>${ddMode === "abs" ? "Abs DD" : "Max DD"}</th></tr></thead>
            <tbody>${yearlyHtml || `<tr><td colspan="6" class="rs-muted" style="text-align:center">No trades match this filter.</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="rs-foot">${anyPayload.feeNote || ""} · Updated ${anyPayload.generatedAt || ""} · Note: gap-slippage, funding/swaps &amp; live spread widening are not modeled</div>
    `;

    bindEvents(container);

    const svg = container.querySelector("#eqMainSvg");
    const tip = container.querySelector("#eqTooltip");
    const cx = container.querySelector("#eqCrossX");
    const dot = container.querySelector("#eqCrossDot");
    if (svg && tip && stats.pts.length) {
      const W = 980, H = 260, padL = 62, padR = 16, padT = 18, padB = 22;
      const plotW = W - padL - padR, plotH = H - padT - padB;
      const isUsd = eqScale === "comp" || eqScale === "fix";
      const ys = stats.pts.map(_metricVal);
      const baseVal = isUsd ? stats.startBal : 0;
      const minY = Math.min(baseVal, ...ys), maxY = Math.max(baseVal, ...ys);
      const spanY = Math.max(isUsd ? Math.max(20, stats.startBal * 0.05) : 2, maxY - minY);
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
        const py = padT + (1 - (_metricVal(p) - yMin) / (yMax - yMin)) * plotH;
        cx.setAttribute("x1", px.toFixed(1));
        cx.setAttribute("x2", px.toFixed(1));
        dot.setAttribute("cx", px.toFixed(1));
        dot.setAttribute("cy", py.toFixed(1));
        tip.classList.remove("hidden");
        let valTxt;
        if (eqScale === "comp") valTxt = `${fmtUsd(p.eqComp)} (${ddMode === "abs" ? `Abs DD ${p.absDdCompPct.toFixed(1)}%` : `DD ${p.ddCompPct.toFixed(1)}%`})`;
        else if (eqScale === "fix") valTxt = `${fmtUsd(p.eqFix)} (${ddMode === "abs" ? `Abs DD ${fmtUsd(p.absDdFixUsd)}` : `DD ${fmtUsd(p.ddFixUsd)}`})`;
        else valTxt = `${p.cumR >= 0 ? "+" : ""}${p.cumR.toFixed(2)}R (${ddMode === "abs" ? `Abs DD ${p.absDdR.toFixed(1)}R` : `DD ${p.ddR.toFixed(1)}R`})`;
        tip.innerHTML = `<strong>${fmtDate(p.exT)}</strong> · ${shortSym(p.sym)} <span class="rs-muted">${p.tf}</span><br/>${p.isLong ? "LONG" : "SHORT"} ${SETUP_SHORT[p.kind] || p.kind} · <span class="${p.r > 0 ? "up" : "down"}">${fmtSign(p.r, 2)}R</span><br/>${valTxt}`;
        const leftPct = Math.min(70, Math.max(4, ((clientX - rect.left) / rect.width) * 100));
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

  function _canUsePrecomputed() {
    return (
      cmpCombos === "all31" &&
      cmpMarket === "ALL" &&
      cmpCoin === "ALL" &&
      cmpTfScope === "ALL" &&
      ((cmpFromYear === "ALL" && cmpToYear === "ALL") || (cmpFromYear === "2020" && cmpToYear === "ALL")) &&
      tfCombosCache != null
    );
  }

  function _getCompareYears() {
    const tfs = cmpTfScope === "ALL" ? NATIVE_TFS : [cmpTfScope];
    const yrSet = new Set();
    let anyLoaded = false;
    for (const tf of tfs) {
      const payload = eqCache[tf];
      if (!payload || !payload.trades) continue;
      anyLoaded = true;
      const raw = payload.trades;
      for (let i = 0; i < raw.length; i++) {
        const t = raw[i];
        if (cmpMarket !== "ALL" && (t.m || "crypto") !== cmpMarket) continue;
        if (cmpCoin !== "ALL" && t.s !== cmpCoin) continue;
        yrSet.add(new Date(t.t * 1000).getUTCFullYear());
      }
    }
    if (!anyLoaded) {
      for (let y = 2026; y >= 2011; y--) yrSet.add(y);
    }
    return Array.from(yrSet).sort((a, b) => b - a);
  }

  function _cmpYearLabel() {
    if (cmpFromYear === "ALL" && cmpToYear === "ALL") return "All Years";
    if (cmpFromYear === cmpToYear) return cmpFromYear;
    if (cmpFromYear === "ALL") return `≤ ${cmpToYear}`;
    if (cmpToYear === "ALL") return `${cmpFromYear}+`;
    return `${cmpFromYear}–${cmpToYear}`;
  }

  function _computeCompareRows() {
    const cacheKey = [cmpMarket, cmpCoin, cmpTfScope, cmpCombos, overlapMode, cmpFromYear, cmpToYear, eqStartBal, eqRiskPct, eqScale].join("|");
    if (cacheKey === cmpCacheKey && cmpRowsCache.length) return cmpRowsCache;

    const startBal = Math.max(10, Number(eqStartBal) || 1000);
    const fixRiskUsd = startBal * Math.max(0.001, Math.min(0.2, (Number(eqRiskPct) || 1) / 100));

    // Fast precomputed path for ALL 24 assets x All 31 TF combos (All Time or 2020+)
    if (_canUsePrecomputed()) {
      const src = (cmpFromYear === "2020") ? tfCombosCache.from2020 : tfCombosCache.allTime;
      const arr = (src && src[overlapMode]) || [];
      const rows = arr.map((r) => {
        const finalFix = startBal + fixRiskUsd * r.totR;
        return {
          setup: r.s,
          setupLabel: SETUP_LABEL[r.s] || r.s,
          tfLabel: r.tfs,
          exit: r.e,
          exitLabel: EXIT_LABEL[r.e] || r.e,
          n: r.n,
          wr: r.wr,
          avgR: r.avgR,
          pf: r.pf,
          totalR: r.totR,
          finalUsd: finalFix,
          isApproxUsd: true,
          maxDdR: r.ddR,
          maxDdSort: r.ddR,
          rDd: r.rDd,
          posA: r.posA,
          totA: r.totA,
          oosAvgR: r.oosAvgR,
          oosPosA: r.oosPosA,
          precomp: true,
        };
      });
      cmpCacheKey = cacheKey;
      cmpRowsCache = rows;
      return rows;
    }

    // Live JS path (for specific Market, single Pair, single TF, or custom Year range)
    const fromY = cmpFromYear === "ALL" ? -Infinity : Number(cmpFromYear);
    const toY = cmpToYear === "ALL" ? Infinity : Number(cmpToYear);
    const activeTfs = cmpTfScope === "ALL" ? NATIVE_TFS : [cmpTfScope];
    const perSymbol = overlapMode === "per_symbol";

    // Pre-bucket trades by (setup, exit, tf)
    const buckets = new Map();
    for (const tf of activeTfs) {
      const payload = eqCache[tf];
      if (!payload || !payload.trades) continue;
      const raw = payload.trades;
      for (let i = 0; i < raw.length; i++) {
        const t = raw[i];
        if (cmpMarket !== "ALL" && (t.m || "crypto") !== cmpMarket) continue;
        if (cmpCoin !== "ALL" && t.s !== cmpCoin) continue;
        for (const [exitMode] of EXIT_LIST) {
          const ex = t.e[exitMode];
          if (!ex) continue;
          const bKey = `${t.k}|${exitMode}|${tf}`;
          let arr = buckets.get(bKey);
          if (!arr) { arr = []; buckets.set(bKey, arr); }
          arr.push({ sym: t.s, tf: t.tf, kind: t.k, t: t.t, exT: ex[1], r: Number(ex[0]) });
        }
      }
    }

    const subsets = (cmpCombos === "all31" && cmpTfScope === "ALL")
      ? TF_SUBSETS
      : activeTfs.map((t) => [t]);

    const rows = [];
    for (const setup of COMPARE_SETUPS) {
      for (const [exitMode] of EXIT_LIST) {
        for (const sub of subsets) {
          let merged = [];
          for (const tf of sub) {
            const b = buckets.get(`${setup}|${exitMode}|${tf}`);
            if (b && b.length) {
              for (let j = 0; j < b.length; j++) merged.push(b[j]);
            }
          }
          if (!merged.length) continue;
          const deduped = _dedupeByMode(merged, perSymbol);
          const trades = (fromY === -Infinity && toY === Infinity)
            ? deduped
            : deduped.filter((tr) => {
              const yr = new Date(tr.t * 1000).getUTCFullYear();
              return yr >= fromY && yr <= toY;
            });
          if (!trades.length) continue;

          const m = _calcMetrics(trades);
          const bySym = new Map();
          let oosSum = 0, oosN = 0;
          for (let i = 0; i < trades.length; i++) {
            const tr = trades[i];
            bySym.set(tr.sym, (bySym.get(tr.sym) || 0) + tr.r);
            if (tr.t >= TS_2024) { oosSum += tr.r; oosN++; }
          }
          let posA = 0;
          bySym.forEach((v) => { if (v > 0) posA++; });
          const finalUsd = eqScale === "fix" ? m.finalFix : m.finalComp;
          const isAbsDd = ddMode === "abs";
          const maxDdSort = eqScale === "comp"
            ? (isAbsDd ? m.absDdCompPct : m.maxDdCompPct)
            : (eqScale === "fix" ? (isAbsDd ? m.absDdFixUsd : m.maxDdFixUsd) : (isAbsDd ? m.absDdR : m.maxDdR));

          rows.push({
            setup,
            setupLabel: SETUP_LABEL[setup] || setup,
            tfLabel: sub.join("+"),
            exit: exitMode,
            exitLabel: EXIT_LABEL[exitMode] || exitMode,
            n: m.n,
            wr: m.wr,
            avgR: m.avgR,
            pf: m.pf,
            totalR: m.totalR,
            finalUsd,
            isApproxUsd: false,
            maxDdR: m.maxDdR,
            absDdR: m.absDdR,
            maxDdCompPct: m.maxDdCompPct,
            absDdCompPct: m.absDdCompPct,
            maxDdFixUsd: m.maxDdFixUsd,
            absDdFixUsd: m.absDdFixUsd,
            maxDdSort,
            rDd: m.rDd,
            posA,
            totA: bySym.size,
            oosAvgR: oosN ? oosSum / oosN : null,
            precomp: false,
          });
        }
      }
    }
    cmpCacheKey = cacheKey;
    cmpRowsCache = rows;
    return rows;
  }

  function renderCompare(container) {
    const { assets: allAssets, assetMarkets } = getKnownAssets();
    const visAssets = cmpMarket === "ALL" ? allAssets : allAssets.filter((s) => (assetMarkets[s] || "crypto") === cmpMarket);
    if (cmpCoin !== "ALL" && !visAssets.includes(cmpCoin)) cmpCoin = "ALL";

    const mktBtns = [
      ["ALL", `ALL ${allAssets.length || 24}`],
      ["crypto", "Crypto"],
      ["forex", "Forex"],
      ["commodity", "Commodity"],
      ["index", "Index"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${cmpMarket === k ? "active" : ""}" data-cmp-mkt="${k}">${lbl}</button>`).join("");
    const coinBtns = ["ALL", ...visAssets]
      .map((c) => `<button type="button" class="rs-chip ${cmpCoin === c ? "active" : ""}" data-cmp-coin="${c}">${c === "ALL" ? `ALL ${visAssets.length || ""}`.trim() : shortSym(c)}</button>`)
      .join("");
    const tfBtns = [["ALL", "All TFs"], ...NATIVE_TFS.map((t) => [t, t])]
      .map(([k, lbl]) => `<button type="button" class="rs-chip ${cmpTfScope === k ? "active" : ""}" data-cmp-tf="${k}">${lbl}</button>`)
      .join("");
    const comboBtns = [
      ["all31", "All 31 Combos"],
      ["single", "Single TF"],
    ].map(([k, lbl]) => `<button type="button" class="rs-chip ${cmpCombos === k ? "active" : ""}" data-cmp-combos="${k}">${lbl}</button>`).join("");
    const showBtns = [[10, "Top 10"], [25, "Top 25"], [0, "All"]]
      .map(([k, lbl]) => `<button type="button" class="rs-chip ${cmpLimit === k ? "active" : ""}" data-cmp-lim="${k}">${lbl}</button>`).join("");
    const minBtns = [10, 30, 50, 100]
      .map((mn) => `<button type="button" class="rs-chip ${cmpMinTrades === mn ? "active" : ""}" data-cmp-min="${mn}">≥${mn}</button>`)
      .join("");

    const cmpYears = _getCompareYears();
    if (cmpFromYear !== "ALL" && cmpYears.length && !cmpYears.includes(Number(cmpFromYear))) cmpFromYear = "ALL";
    if (cmpToYear !== "ALL" && cmpYears.length && !cmpYears.includes(Number(cmpToYear))) cmpToYear = "ALL";
    const fromOpts = `<option value="ALL"${cmpFromYear === "ALL" ? " selected" : ""}>From: All</option>` +
      cmpYears.slice().reverse().map((y) => `<option value="${y}"${cmpFromYear === String(y) ? " selected" : ""}>${y}</option>`).join("");
    const toOpts = `<option value="ALL"${cmpToYear === "ALL" ? " selected" : ""}>To: All</option>` +
      cmpYears.map((y) => `<option value="${y}"${cmpToYear === String(y) ? " selected" : ""}>${y}</option>`).join("");
    const periodTag = _cmpYearLabel();
    const hasYearFilter = cmpFromYear !== "ALL" || cmpToYear !== "ALL";
    const quickYrBtns = [
      ["ALL", "ALL", "All"],
      ...(cmpYears.includes(2020) ? [["2020", "ALL", "2020+"]] : []),
      ...(cmpYears.includes(2022) ? [["2022", "ALL", "2022+"]] : []),
      ...(cmpYears.includes(2024) ? [["2024", "2024", "2024"]] : []),
      ...(cmpYears.includes(2025) ? [["2025", "2025", "2025"]] : []),
      ...(cmpYears.includes(2026) ? [["2026", "2026", "2026"]] : []),
    ].map(([fy, ty, lbl]) => {
      const act = cmpFromYear === fy && cmpToYear === ty;
      return `<button type="button" class="rs-chip ${act ? "active" : ""}" data-cmp-yr-preset="${fy}|${ty}">${lbl}</button>`;
    }).join("");

    const controlsHtml = `
      <div class="rs-panel eq-controls-panel">
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Market</span>
          <div class="rs-sym-group eq-scroll-group">${mktBtns}</div>
        </div>
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Pair</span>
          <div class="rs-sym-group eq-scroll-group">${coinBtns}</div>
        </div>
        <div class="eq-ctrl-row">
          <span class="eq-ctrl-lbl">Years</span>
          <div class="rs-sym-group eq-scroll-group">${quickYrBtns}</div>
          <select id="cmpFromYearSel" class="eq-select cmp-yr-sel" aria-label="From year">${fromOpts}</select>
          <span class="rs-muted cmp-yr-dash">–</span>
          <select id="cmpToYearSel" class="eq-select cmp-yr-sel" aria-label="To year">${toOpts}</select>
          ${hasYearFilter ? `<button type="button" class="eq-reset-btn" id="cmpYearReset">Reset</button>` : ""}
        </div>
        <div class="eq-ctrl-row eq-ctrl-row-wrap">
          <span class="eq-ctrl-lbl">Space</span>
          <div class="rs-sym-group">${comboBtns}</div>
          ${overlapControlHtml()}
          <span class="eq-ctrl-lbl eq-spacer">TF</span>
          <div class="rs-sym-group eq-scroll-group">${tfBtns}</div>
          <span class="eq-ctrl-lbl eq-spacer">Show</span>
          <div class="rs-sym-group">${showBtns}</div>
          <span class="eq-ctrl-lbl eq-spacer">Min N</span>
          <div class="rs-sym-group">${minBtns}</div>
          ${accountControlsHtml()}
        </div>
      </div>
    `;

    if (cmpLoadingMsg) {
      container.innerHTML = `${headerHtml()}${controlsHtml}<div class="rs-empty">${cmpLoadingMsg}</div>`;
      bindEvents(container);
      return;
    }
    if (cmpError) {
      container.innerHTML = `${headerHtml()}${controlsHtml}<div class="rs-empty">Compare unavailable.<div class="rs-err">${cmpError}</div></div>`;
      bindEvents(container);
      return;
    }

    const allRows = _computeCompareRows();
    const isPrecomp = allRows.length > 0 && allRows[0].precomp;
    const filtered = allRows.filter((r) => r.n >= cmpMinTrades);
    const mult = cmpSortDir === "asc" ? 1 : -1;
    filtered.sort((a, b) => {
      const av = a[cmpSortKey];
      const bv = b[cmpSortKey];
      if (typeof av === "string") return av.localeCompare(bv) * mult;
      return ((av ?? -1e9) - (bv ?? -1e9)) * mult;
    });
    const shown = cmpLimit > 0 ? filtered.slice(0, cmpLimit) : filtered;

    const cols = [
      ["setupLabel", "Strategy", "left"],
      ["tfLabel", "TF Combo", "left"],
      ["exitLabel", "Exit", "left"],
      ["n", "n", "right"],
      ["wr", "WR%", "right"],
      ["avgR", "avgR", "right"],
      ["pf", "PF", "right"],
      ["totalR", "Total R", "right"],
      ["finalUsd", isPrecomp ? `Fixed (${fmtUsd(eqStartBal)})` : `Final (${fmtUsd(eqStartBal)})`, "right"],
      ["maxDdSort", isPrecomp ? "Peak DD" : (ddMode === "abs" ? "Abs DD" : "Peak DD"), "right"],
      ["rDd", "R/DD", "right"],
      ["posA", "Pos", "center"],
      ["oosAvgR", "OOS 24+", "right"],
    ];
    const thHtml = cols.map(([key, lbl, align]) => {
      const isAct = cmpSortKey === key;
      const arrow = isAct ? (cmpSortDir === "desc" ? " ▼" : " ▲") : "";
      return `<th class="cmp-th${isAct ? " active" : ""}" data-cmp-sort="${key}" style="text-align:${align}">${lbl}${arrow}</th>`;
    }).join("");

    const bodyHtml = shown.map((r, idx) => {
      const rCls = r.totalR >= 0 ? "up" : "down";
      const usdCls = r.finalUsd >= eqStartBal ? "up" : "down";
      const ddTxt = r.precomp
        ? `${r.maxDdR.toFixed(1)}R`
        : (eqScale === "comp"
          ? `${(ddMode === "abs" ? r.absDdCompPct : r.maxDdCompPct).toFixed(1)}%`
          : (eqScale === "fix"
            ? `${fmtUsd(ddMode === "abs" ? r.absDdFixUsd : r.maxDdFixUsd)}`
            : `${(ddMode === "abs" ? r.absDdR : r.maxDdR).toFixed(1)}R`));
      const rankBadge = idx < 3 && cmpSortDir === "desc" && !["setupLabel", "exitLabel", "tfLabel"].includes(cmpSortKey)
        ? `<span class="cmp-rank cmp-rank-${idx + 1}">${idx + 1}</span>`
        : `<span class="cmp-rank">${idx + 1}</span>`;
      const pfTxt = r.pf >= 99 ? "∞" : r.pf.toFixed(2);
      const rDdTxt = r.rDd >= 999 ? "∞" : r.rDd.toFixed(1);
      const posTxt = r.totA > 1 ? `${r.posA}/${r.totA}` : (r.totalR >= 0 ? "✓" : "✕");
      const posCls = r.totA > 1 ? (r.posA / r.totA >= 0.7 ? "up" : (r.posA / r.totA < 0.5 ? "down" : "")) : (r.totalR >= 0 ? "up" : "down");
      const oosTxt = r.oosAvgR == null ? "—" : `${fmtSign(r.oosAvgR, 3)}R`;
      const oosCls = r.oosAvgR == null ? "rs-muted" : (r.oosAvgR >= 0 ? "up" : "down");
      return `
        <tr class="eq-year-row" data-cmp-open="${r.setup}|${r.tfLabel}|${r.exit}" title="Open this exact TF combo in Equity Curve">
          <td class="cmp-td-left">${rankBadge}<strong>${r.setupLabel}</strong></td>
          <td class="cmp-td-left"><span class="cmp-tf-pill">${r.tfLabel}</span></td>
          <td class="cmp-td-left rs-muted">${r.exitLabel}</td>
          <td class="mono">${r.n.toLocaleString()}</td>
          <td class="mono">${r.wr.toFixed(1)}%</td>
          <td class="${r.avgR >= 0 ? "up" : "down"}">${fmtSign(r.avgR, 3)}R</td>
          <td class="mono">${pfTxt}</td>
          <td class="${rCls}"><strong>${r.totalR >= 0 ? "+" : ""}${r.totalR.toFixed(1)}R</strong></td>
          <td class="${usdCls}"><strong>${fmtUsd(r.finalUsd)}</strong></td>
          <td class="down">${ddTxt}</td>
          <td class="${r.rDd >= 15 ? "up" : (r.rDd < 0 ? "down" : "")}"><strong>${rDdTxt}</strong></td>
          <td class="mono ${posCls}" style="text-align:center">${posTxt}</td>
          <td class="${oosCls}">${oosTxt}</td>
        </tr>
      `;
    }).join("");

    const topWinner = shown[0];
    const scopeTxt = cmpCoin !== "ALL"
      ? `${cmpCoin}`
      : (cmpMarket === "ALL" ? `All ${allAssets.length || 24} Assets` : `${cmpMarket.toUpperCase()} (${visAssets.length})`);
    const engineTag = isPrecomp ? "Precomputed 930-combo cache (instant)" : `Live JS sweep (${allRows.length} combos)`;

    container.innerHTML = `
      ${headerHtml()}
      ${controlsHtml}

      <div class="rs-kpi-grid">
        <div class="rs-kpi">
          <div class="rs-kpi-k">Scope · ${periodTag}</div>
          <div class="rs-kpi-v">${scopeTxt}</div>
          <div class="rs-kpi-s">Showing ${shown.length} / ${filtered.length} (≥${cmpMinTrades} trades) · ${overlapMode === "per_symbol" ? "1/Pair" : "Per TF"}</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">#1 by ${cols.find((c) => c[0] === cmpSortKey)?.[1] || cmpSortKey}</div>
          <div class="rs-kpi-v up">${topWinner ? `${topWinner.setupLabel}` : "—"}</div>
          <div class="rs-kpi-s">${topWinner ? `${topWinner.tfLabel} · ${topWinner.exitLabel}` : "No combos"}</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">#1 Return (${fmtUsd(eqStartBal)})</div>
          <div class="rs-kpi-v ${topWinner && topWinner.finalUsd >= eqStartBal ? "up" : "down"}">${topWinner ? fmtUsd(topWinner.finalUsd) : "—"}</div>
          <div class="rs-kpi-s">${topWinner ? `${topWinner.totalR >= 0 ? "+" : ""}${topWinner.totalR.toFixed(1)}R · ${isPrecomp ? `Fixed $${Math.round(eqStartBal * eqRiskPct / 100)}/R` : eqScale}` : ""}</div>
        </div>
        <div class="rs-kpi">
          <div class="rs-kpi-k">#1 Durability (OOS 24+)</div>
          <div class="rs-kpi-v ${topWinner && topWinner.oosAvgR != null && topWinner.oosAvgR >= 0 ? "up" : ""}">${topWinner && topWinner.oosAvgR != null ? `${fmtSign(topWinner.oosAvgR, 3)}R` : "—"}</div>
          <div class="rs-kpi-s">${topWinner ? `R/DD ${topWinner.rDd >= 999 ? "∞" : topWinner.rDd.toFixed(1)} · Pos ${topWinner.posA}/${topWinner.totA}` : ""}</div>
        </div>
      </div>

      <div class="rs-panel">
        <div class="eq-panel-hdr">
          <div class="rs-panel-title">Leaderboard · ${scopeTxt} · ${periodTag}</div>
          <span class="eq-panel-hint">Click header to sort · Tap row → Equity (${overlapMode === "per_symbol" ? "1/Pair" : "Per TF"})</span>
        </div>
        <div class="rs-table-scroll">
          <table class="rs-table rs-clickable cmp-table">
            <thead><tr>${thHtml}</tr></thead>
            <tbody>${bodyHtml || `<tr><td colspan="13" class="rs-muted" style="text-align:center">No combos meet Min N ≥ ${cmpMinTrades}.</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="rs-foot">${engineTag} · Always check OOS 24+ &amp; Pos assets to avoid overfitting across 930 combinations</div>
    `;

    bindEvents(container);
  }

  function renderActive(container) {
    if (activeTab === "compare") renderCompare(container);
    else renderEquity(container);
  }

  function bindEvents(container) {
    container.querySelectorAll("[data-rtab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeTab = btn.getAttribute("data-rtab");
        App.renderStats(container, false);
      });
    });

    // Shared account & overlap controls
    const balInp = container.querySelector("#eqStartBalInp");
    if (balInp) {
      balInp.addEventListener("change", () => {
        eqStartBal = Math.max(50, Math.min(1e7, Number(balInp.value) || 1000));
        cmpCacheKey = "";
        renderActive(container);
      });
    }
    container.querySelectorAll("[data-eq-risk]").forEach((btn) => {
      btn.addEventListener("click", () => {
        eqRiskPct = Number(btn.getAttribute("data-eq-risk")) || 1;
        cmpCacheKey = "";
        renderActive(container);
      });
    });
    container.querySelectorAll("[data-eq-scale]").forEach((btn) => {
      btn.addEventListener("click", () => {
        eqScale = btn.getAttribute("data-eq-scale");
        cmpCacheKey = "";
        renderActive(container);
      });
    });
    container.querySelectorAll("[data-dd-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        ddMode = btn.getAttribute("data-dd-mode");
        cmpCacheKey = "";
        renderActive(container);
      });
    });
    container.querySelectorAll("[data-ov-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        overlapMode = btn.getAttribute("data-ov-mode");
        cmpCacheKey = "";
        renderActive(container);
      });
    });

    // Equity tab controls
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
    container.querySelectorAll("[data-eq-tf-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tf = btn.getAttribute("data-eq-tf-toggle");
        if (eqTfs.has(tf)) {
          if (eqTfs.size <= 1) return; // keep at least 1 active TF
          eqTfs.delete(tf);
          renderEquity(container);
        } else {
          eqTfs.add(tf);
          await ensureEquityTfs(container, Array.from(eqTfs), false);
        }
      });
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

    // Compare tab controls
    container.querySelectorAll("[data-cmp-mkt]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        cmpMarket = btn.getAttribute("data-cmp-mkt"); cmpCoin = "ALL"; cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    });
    container.querySelectorAll("[data-cmp-coin]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        cmpCoin = btn.getAttribute("data-cmp-coin"); cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    });
    container.querySelectorAll("[data-cmp-tf]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        cmpTfScope = btn.getAttribute("data-cmp-tf"); cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    });
    container.querySelectorAll("[data-cmp-combos]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        cmpCombos = btn.getAttribute("data-cmp-combos"); cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    });
    container.querySelectorAll("[data-cmp-lim]").forEach((btn) => {
      btn.addEventListener("click", () => { cmpLimit = Number(btn.getAttribute("data-cmp-lim")); renderCompare(container); });
    });
    container.querySelectorAll("[data-cmp-min]").forEach((btn) => {
      btn.addEventListener("click", () => { cmpMinTrades = Number(btn.getAttribute("data-cmp-min")) || 30; renderCompare(container); });
    });
    container.querySelectorAll("[data-cmp-yr-preset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const [fy, ty] = btn.getAttribute("data-cmp-yr-preset").split("|");
        cmpFromYear = fy;
        cmpToYear = ty;
        cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    });
    const cFrom = container.querySelector("#cmpFromYearSel");
    if (cFrom) {
      cFrom.addEventListener("change", async () => {
        cmpFromYear = cFrom.value;
        if (cmpFromYear !== "ALL" && cmpToYear !== "ALL" && Number(cmpFromYear) > Number(cmpToYear)) cmpToYear = cmpFromYear;
        cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    }
    const cTo = container.querySelector("#cmpToYearSel");
    if (cTo) {
      cTo.addEventListener("change", async () => {
        cmpToYear = cTo.value;
        if (cmpFromYear !== "ALL" && cmpToYear !== "ALL" && Number(cmpToYear) < Number(cmpFromYear)) cmpFromYear = cmpToYear;
        cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    }
    const cRst = container.querySelector("#cmpYearReset");
    if (cRst) {
      cRst.addEventListener("click", async () => {
        cmpFromYear = "ALL"; cmpToYear = "ALL"; cmpCacheKey = "";
        await ensureCompareData(container, false);
      });
    }
    container.querySelectorAll("[data-cmp-sort]").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.getAttribute("data-cmp-sort");
        if (cmpSortKey === key) cmpSortDir = cmpSortDir === "desc" ? "asc" : "desc";
        else {
          cmpSortKey = key;
          cmpSortDir = ["setupLabel", "exitLabel", "tfLabel"].includes(key) ? "asc" : "desc";
        }
        renderCompare(container);
      });
    });
    container.querySelectorAll("[data-cmp-open]").forEach((tr) => {
      tr.addEventListener("click", async () => {
        const [setup, tfStr, exit] = tr.getAttribute("data-cmp-open").split("|");
        const tfs = tfStr.split("+").filter((t) => NATIVE_TFS.includes(t));
        eqMarket = cmpMarket;
        eqCoin = cmpCoin;
        eqSetup = setup;
        eqTfs = new Set(tfs.length ? tfs : ["4h"]);
        eqExit = exit;
        eqYear = (cmpFromYear !== "ALL" && cmpFromYear === cmpToYear) ? cmpFromYear : "ALL";
        eqMonth = "ALL";
        activeTab = "equity";
        await ensureEquityTfs(container, Array.from(eqTfs), false);
      });
    });

    const ref = container.querySelector("#pStatsRefreshBtn");
    if (ref) ref.addEventListener("click", () => App.renderStats(container, true));
    const close = container.querySelector("#rsCloseBtn");
    if (close && App.closeResearch) close.addEventListener("click", () => App.closeResearch());
  }

  async function ensureEquityTfs(container, tfList, force = false) {
    const needed = tfList.filter((tf) => force || !eqCache[tf]);
    if (!needed.length) {
      eqLoadingMsg = ""; eqError = null;
      renderEquity(container);
      return;
    }
    eqError = null;
    try {
      for (let i = 0; i < needed.length; i++) {
        const tf = needed[i];
        eqLoadingMsg = `Loading ${i + 1}/${needed.length} timeframes (${tf})…`;
        renderEquity(container);
        eqCache[tf] = await App.api.getEquity(tf);
      }
      cmpCacheKey = "";
    } catch (err) {
      eqError = err.message || "Failed to load equity dataset";
    } finally {
      eqLoadingMsg = "";
      renderEquity(container);
    }
  }

  async function ensureCompareData(container, force = false) {
    const wantPrecomp = (
      cmpCombos === "all31" &&
      cmpMarket === "ALL" &&
      cmpCoin === "ALL" &&
      cmpTfScope === "ALL" &&
      ((cmpFromYear === "ALL" && cmpToYear === "ALL") || (cmpFromYear === "2020" && cmpToYear === "ALL"))
    );
    cmpError = null;
    try {
      if (wantPrecomp) {
        if (force || !tfCombosCache) {
          cmpLoadingMsg = "Loading 930 TF-combination summary…";
          renderCompare(container);
          tfCombosCache = await App.api.getTfCombos();
          cmpCacheKey = "";
        }
        cmpLoadingMsg = "";
        renderCompare(container);
        return;
      }
      const needed = (cmpTfScope === "ALL" ? NATIVE_TFS : [cmpTfScope]).filter((tf) => force || !eqCache[tf]);
      for (let i = 0; i < needed.length; i++) {
        const tf = needed[i];
        cmpLoadingMsg = `Loading ${i + 1}/${needed.length} timeframes (${tf})…`;
        renderCompare(container);
        eqCache[tf] = await App.api.getEquity(tf);
      }
      cmpCacheKey = "";
    } catch (err) {
      cmpError = err.message || "Failed to load compare datasets";
    } finally {
      cmpLoadingMsg = "";
      renderCompare(container);
    }
  }

  App.renderStats = async function renderStats(container, force = false) {
    if (!container) return;
    if (activeTab === "compare") {
      await ensureCompareData(container, force);
      return;
    }
    await ensureEquityTfs(container, Array.from(eqTfs), force);
  };
})(window);
