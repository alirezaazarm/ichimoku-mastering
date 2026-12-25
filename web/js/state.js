/* Shared application constants, color palette, persistence, and mutable state. */
(function (root) {
  "use strict";

  // Remove legacy guest drawing storage if present
  try { localStorage.removeItem("trade_local_drawings_v1"); } catch { /* ignore */ }

  const KEYS = {
    objects: "trade_objects_visibility_v4",
    flats: "trade_flats_config_v3",
    tips: "trade_tips_config_v2",
    bermudas: "trade_bermudas_config_v1",
    positions: "trade_positions_config_v4",
    atrTol: "trade_atr_tol_v1",
    settings: "trade_chart_settings_v3",
  };

  const TF_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "1h": 3600,
    "4h": 14400, "1d": 86400, "1w": 604800, "1M": 2592000,
  };

  const DEFAULT_SETTINGS = {
    scaleMode: 0, // 0=Regular, 1=Logarithmic, 2=Percentage, 3=IndexedTo100
    autoScale: true,
    invertScale: false,
    showGrid: false,
    upColor: "#6c9bff",
    downColor: "#f59d3d",
    wickColor: "#d1d5db",
  };

  const DEFAULT_FLATS_CFG = {
    lines: { span_b: true, tenkan: false, kijun: false },
    minLen: 25,
    penPct: 1,
    minR: 0,
    showRBoxes: true,
  };

  const DEFAULT_TIPS_CFG = {
    lines: { span_b: true, span_a: false, tenkan: false, kijun: false },
    penPct: 1,
    minR: 0,
    showRBoxes: true,
  };

  const LEVEL_COLORS = {
    span_b: { solid: "rgba(212, 192, 106, 0.9)", ray: "rgba(212, 192, 106, 0.45)", dot: "#d4c06a" },
    span_a: { solid: "rgba(127, 166, 109, 0.92)", ray: "rgba(127, 166, 109, 0.45)", dot: "#7fa66d" },
    tenkan: { solid: "rgba(79, 127, 240, 0.92)", ray: "rgba(79, 127, 240, 0.45)", dot: "#4f7ff0" },
    kijun:  { solid: "rgba(196, 77, 77, 0.92)",  ray: "rgba(196, 77, 77, 0.45)",  dot: "#c44d4d" },
  };

  const OBJECTS_REGISTRY = [
    { id: "ichimoku",  name: "Ichimoku",  color: "#3b64c9", defaultVisible: false },
    { id: "flats",     name: "Flats",     color: "#d4c06a", defaultVisible: true },
    { id: "tips",      name: "Tips",      color: "#a19660", defaultVisible: false },
    { id: "bermudas",  name: "Bermuda",   color: "#5f8c66", defaultVisible: true },
    { id: "positions", name: "Positions", color: "#10b981", defaultVisible: false },
  ];

  const QUOTES = ["USDT", "USDC", "BUSD", "USD", "EUR", "BTC", "ETH"];
  const KNOWN_ICONS = new Set(["btc", "eth", "xrp", "doge", "dash", "trx", "zec", "usd", "usdt"]);
  const NON_PAIR_SYMBOLS = new Set(["USOIL", "UKOIL", "NATGAS", "SPX500", "NDX100", "US30", "DE40", "UK100"]);
  const MARKET_META = {
    crypto:    { label: "Crypto",      order: 1 },
    forex:     { label: "Forex",       order: 2 },
    commodity: { label: "Commodities", order: 3 },
    index:     { label: "Indices",     order: 4 },
  };
  const SYMBOL_TITLES = {
    USOIL: "WTI Oil", UKOIL: "Brent Oil", NATGAS: "Natural Gas",
    XAUUSD: "Gold", XAGUSD: "Silver",
    SPX500: "S&P 500", NDX100: "Nasdaq 100", US30: "Dow Jones",
    DE40: "DAX 40", UK100: "FTSE 100",
  };

  function readJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch {
      return fallback;
    }
  }

  function writeJson(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
  }

  const savedSettings = readJson(KEYS.settings, {});
  const savedFlats = readJson(KEYS.flats, {});
  const savedTips = readJson(KEYS.tips, {});
  const savedBermudas = readJson(KEYS.bermudas, {});
  const savedPositions = readJson(KEYS.positions, {});
  const savedAtrTol = readJson(KEYS.atrTol, { value: 0.20 });

  const state = {
    market: "crypto",
    source: "bitstamp",
    symbol: "BTCUSD",
    tf: "1m",
    bars: [],
    hasMore: true,
    loading: false,
    isOwner: false,
    symbolsMeta: [],
    watchlistFilter: "all",
    objects: OBJECTS_REGISTRY,
    objectVisibility: readJson(KEYS.objects, {}),
    drawerTab: "objects",
    settings: { ...DEFAULT_SETTINGS, ...savedSettings },
    ichimoku: null,
    flats: [],
    flatsMeta: { count: 0, cppMs: 0, barsScanned: 0 },
    flatsConfig: {
      lines: { ...DEFAULT_FLATS_CFG.lines, ...(savedFlats.lines || {}) },
      minLen: Math.max(2, Number(savedFlats.minLen) || 25),
      penPct: savedFlats.penPct !== undefined ? Math.max(0, Number(savedFlats.penPct)) : 1,
      minR: savedFlats.minR !== undefined ? Math.max(0, Number(savedFlats.minR)) : 0,
      showRBoxes: savedFlats.showRBoxes !== undefined ? Boolean(savedFlats.showRBoxes) : true,
    },
    tips: [],
    tipsMeta: { count: 0, cppMs: 0, barsScanned: 0 },
    bermudas: [],
    bermudasMeta: { count: 0, cppMs: 0, barsScanned: 0 },
    bermudasConfig: {
      includeTouched: Boolean(savedBermudas.includeTouched),
    },
    positions: [],
    positionsMeta: { count: 0, stats: null },
    positionsConfig: {
      mode: savedPositions.mode || "portfolio",
      label: savedPositions.label || "KumoBO Base ★ · 4h+1w",
      marketFilter: savedPositions.marketFilter || "ALL",
      assetFilter: savedPositions.assetFilter || "ALL",
      setup: savedPositions.setup || "kumobo_base",
      exitMode: savedPositions.exitMode || "2stage_near_4r",
      tfs: Array.isArray(savedPositions.tfs) && savedPositions.tfs.length ? savedPositions.tfs : ["4h", "1w"],
      overlap: savedPositions.overlap || "per_symbol",
      htf: savedPositions.htf || "4h",
      ltf: savedPositions.ltf || "1h",
      sig: savedPositions.sig || "kumobo_base",
      trig: savedPositions.trig || "all5",
      year: savedPositions.year || "ALL",
      month: savedPositions.month || "ALL",
      idxLongOnly: Boolean(savedPositions.idxLongOnly),
    },
    atrTol: savedAtrTol.value !== undefined ? Math.max(0, Math.min(5, Number(savedAtrTol.value))) : 0.20,
    tipsConfig: {
      lines: { ...DEFAULT_TIPS_CFG.lines, ...(savedTips.lines || {}) },
      penPct: savedTips.penPct !== undefined ? Math.max(0, Number(savedTips.penPct)) : 1,
      minR: savedTips.minR !== undefined ? Math.max(0, Number(savedTips.minR)) : 0,
      showRBoxes: savedTips.showRBoxes !== undefined ? Boolean(savedTips.showRBoxes) : true,
    },
  };

  function isObjectVisible(id, defaultVisible = false) {
    return Object.prototype.hasOwnProperty.call(state.objectVisibility, id)
      ? Boolean(state.objectVisibility[id])
      : defaultVisible;
  }

  function splitPair(symbol, market) {
    const s = String(symbol || "").toUpperCase();
    if (market === "index" || NON_PAIR_SYMBOLS.has(s)) {
      return { base: s.toLowerCase(), quote: "", isPair: false };
    }
    for (const q of QUOTES) {
      if (s.endsWith(q) && s.length > q.length) {
        return { base: s.slice(0, -q.length).toLowerCase(), quote: q.toLowerCase(), isPair: true };
      }
    }
    if (s.length === 6) {
      return { base: s.slice(0, 3).toLowerCase(), quote: s.slice(3).toLowerCase(), isPair: true };
    }
    return { base: s.toLowerCase(), quote: "", isPair: false };
  }

  function pairIconHtml(symbol, market) {
    const { base, quote, isPair } = splitPair(symbol, market);
    if (!isPair) {
      const tag = String(symbol || "").slice(0, 3).toUpperCase();
      return `<span class="pair-icons"><span class="coin-icon mono-badge">${tag}</span></span>`;
    }
    const baseImg = KNOWN_ICONS.has(base)
      ? `<img class="coin-icon base" src="/icons/${base}.svg" alt="${base.toUpperCase()}" loading="lazy" />`
      : `<span class="coin-icon base fallback">${base.slice(0, 2).toUpperCase()}</span>`;
    const quoteImg = KNOWN_ICONS.has(quote)
      ? `<img class="coin-icon quote" src="/icons/${quote}.svg" alt="${quote.toUpperCase()}" loading="lazy" />`
      : `<span class="coin-icon quote fallback">${quote.slice(0, 1).toUpperCase()}</span>`;
    return `<span class="pair-icons">${baseImg}${quoteImg}</span>`;
  }

  function fmtPrice(p) {
    if (p == null || Number.isNaN(p)) return "—";
    if (p >= 1000) return p.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (p >= 1) return p.toFixed(4);
    return p.toFixed(6);
  }

  function fmtCount(n) {
    if (!n) return "0";
    if (n >= 1e6) return (n / 1e6).toFixed(2) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
    return String(n);
  }

  root.TradeApp = {
    KEYS,
    TF_SECONDS,
    DEFAULT_SETTINGS,
    LEVEL_COLORS,
    MARKET_META,
    SYMBOL_TITLES,
    state,
    saveVisibility: () => writeJson(KEYS.objects, state.objectVisibility),
    saveFlatsConfig: () => writeJson(KEYS.flats, state.flatsConfig),
    saveTipsConfig: () => writeJson(KEYS.tips, state.tipsConfig),
    saveBermudasConfig: () => writeJson(KEYS.bermudas, state.bermudasConfig),
    savePositionsConfig: () => writeJson(KEYS.positions, state.positionsConfig),
    saveAtrTol: () => writeJson(KEYS.atrTol, { value: state.atrTol }),
    saveSettings: () => writeJson(KEYS.settings, state.settings),
    isObjectVisible,
    splitPair,
    pairIconHtml,
    fmtPrice,
    fmtCount,
  };
})(window);
