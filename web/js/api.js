/* Thin HTTP client wrappers for the Trade FastAPI backend. */
(function (root) {
  "use strict";

  async function fetchJson(url, options) {
    const resp = await fetch(url, options);
    if (!resp.ok) throw new Error(`HTTP ${resp.status} for ${url}`);
    return resp.json();
  }

  root.TradeApp.api = {
    checkAuth: () => fetchJson("/api/auth/me"),
    login: (password) =>
      fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      }),
    logout: () => fetch("/api/auth/logout", { method: "POST" }),
    getSymbols: () => fetchJson("/api/symbols"),
    getCandles: ({ market, source, symbol, tf, before, limit = 1500 }) => {
      const q = new URLSearchParams({ market, source, symbol, tf, limit: String(limit) });
      if (before != null) q.set("before", String(before));
      return fetchJson(`/api/candles?${q}`);
    },
    getFlats: ({ market, source, symbol, tf, lines, minLen, penPct, minR, tolAtr = 0 }) => {
      const q = new URLSearchParams({
        market, source, symbol, tf,
        lines: lines.join(","),
        min_len: String(minLen),
        pen_pct: String(penPct),
        min_r: String(minR),
        tol_atr: String(tolAtr),
      });
      return fetchJson(`/api/ichimoku/flats?${q}`);
    },
    getTips: ({ market, source, symbol, tf, lines, penPct, minR, tolAtr = 0 }) => {
      const q = new URLSearchParams({
        market, source, symbol, tf,
        lines: lines.join(","),
        pen_pct: String(penPct),
        min_r: String(minR),
        tol_atr: String(tolAtr),
      });
      return fetchJson(`/api/ichimoku/tips?${q}`);
    },
    getBermudas: ({ market, source, symbol, tf, includeTouched = false, tolAtr = 0 }) => {
      const q = new URLSearchParams({
        market, source, symbol, tf,
        include_touched: String(Boolean(includeTouched)),
        tol_atr: String(tolAtr),
      });
      return fetchJson(`/api/ichimoku/bermudas?${q}`);
    },
    getEquity: (tf = "4h") => fetchJson(`/api/ichimoku/equity?tf=${encodeURIComponent(tf)}`),
    getTfCombos: () => fetchJson("/api/ichimoku/tf-combos"),
    getMtfSweep: () => fetchJson("/api/ichimoku/mtf-sweep"),
    getMtfEquity: ({ htf, ltf, sig, trig, exitMode = "kumo_cloud" }) => {
      const q = new URLSearchParams({ htf, ltf, sig, trig, exit_mode: exitMode });
      return fetchJson(`/api/ichimoku/mtf-equity?${q}`);
    },
    getPositionsEquity: ({ symbol, mode = "portfolio", marketFilter = "ALL", assetFilter = "ALL", tfs = ["4h", "1w"], setup = "kumobo_base", exitMode = "2stage_near_4r", overlap = "per_symbol", htf = "4h", ltf = "1h", sig = "kumobo_base", trig = "all5", year = "ALL", month = "ALL", idxLongOnly = false }) => {
      const q = new URLSearchParams({
        symbol,
        mode,
        market_filter: marketFilter,
        asset_filter: assetFilter,
        tfs: Array.isArray(tfs) ? tfs.join(",") : String(tfs),
        setup,
        exit_mode: exitMode,
        overlap,
        htf,
        ltf,
        sig,
        trig,
        year: String(year || "ALL"),
        month: String(month || "ALL"),
        idx_long_only: String(Boolean(idxLongOnly)),
      });
      return fetchJson(`/api/ichimoku/positions-equity?${q}`);
    },
    getPositions: ({ market, source, symbol, tf, exitMode = "kumo_trail", objFilter = "all", sniperOnly = true, minLen = 10, tolAtr = 0 }) => {
      const q = new URLSearchParams({
        market, source, symbol, tf,
        exit_mode: exitMode,
        obj_filter: objFilter,
        sniper_only: String(Boolean(sniperOnly)),
        min_len: String(minLen),
        tol_atr: String(tolAtr),
      });
      return fetchJson(`/api/ichimoku/positions?${q}`);
    },
  };
})(window);
