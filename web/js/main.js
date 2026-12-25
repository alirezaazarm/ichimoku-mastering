/* Main UI controller: wires DOM, watchlist, objects panel, tabs, and data loaders. */
(function (root) {
  "use strict";

  const App = root.TradeApp;
  const {
    state, api, isObjectVisible, saveVisibility, saveFlatsConfig, saveTipsConfig, saveBermudasConfig, savePositionsConfig, saveAtrTol,
    MARKET_META, SYMBOL_TITLES, splitPair, pairIconHtml, fmtPrice, fmtCount, computeIchimoku, renderStats,
  } = App;

  const SYRINGE_SVG = `<svg viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 2l4 4M17 7l3-3M19 9L8.7 19.3a1 1 0 0 1-1.4 0l-2.6-2.6a1 1 0 0 1 0-1.4L15 5M9 11l4 4M5 19l-3 3M14 4l6 6"/></svg>`;

  const OBJ_ICONS = {
    ichimoku: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 15.5c2.8-5.2 6.2-5.2 9.2-1.2 2.8 3.6 6.2 3.2 9.8-3.8"/><path d="M2.5 10.5c3.2-2.2 6.6-1.4 9.6 1.8 3 3.2 6.2 3.2 9.4-1.8" opacity="0.5"/></svg>`,
    flats:    `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 14l4.5-4h14.5L17 14z"/></svg>`,
    tips:     `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18.5L10.2 5.5l3.6 6.2 2.7-3.4L21 18.5z"/></svg>`,
    bermudas: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4.5l8.5 14.5h-17z"/></svg>`,
    positions: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="7" rx="1"/><rect x="3" y="13" width="18" height="7" rx="1"/></svg>`,
  };

  const el = {
    symbolPillBtn: document.getElementById("symbolPillBtn"),
    headerPairIcons: document.getElementById("headerPairIcons"),
    headerSymName: document.getElementById("headerSymName"),
    exchangeTag: document.getElementById("exchangeTag"),
    tfGroup: document.getElementById("tfGroup"),
    fitBtn: document.getElementById("fitBtn"),
    objectsToggleBtn: document.getElementById("objectsToggleBtn"),
    researchToggleBtn: document.getElementById("researchToggleBtn"),
    researchView: document.getElementById("researchView"),
    drawerCloseBtn: document.getElementById("drawerCloseBtn"),
    objectsDrawer: document.getElementById("objectsDrawer"),
    tabObjectsBtn: document.getElementById("tabObjectsBtn"),
    tabWatchlistBtn: document.getElementById("tabWatchlistBtn"),
    objectsPane: document.getElementById("objectsPane"),
    sidebarWatchlistPane: document.getElementById("sidebarWatchlistPane"),
    sidebarWatchlistList: document.getElementById("sidebarWatchlistList"),
    statsContent: document.getElementById("statsContent"),
    toggleAllObjectsBtn: document.getElementById("toggleAllObjectsBtn"),
    eyeAllOpen: document.getElementById("eyeAllOpen"),
    eyeAllClosed: document.getElementById("eyeAllClosed"),
    objectsList: document.getElementById("objectsList"),
    priceScaleGearBtn: document.getElementById("priceScaleGearBtn"),
    priceScaleMenu: document.getElementById("priceScaleMenu"),
    chartSettingsModal: document.getElementById("chartSettingsModal"),
    chartSettingsClose: document.getElementById("chartSettingsClose"),
    settingScaleMode: document.getElementById("settingScaleMode"),
    settingAutoScale: document.getElementById("settingAutoScale"),
    settingInvertScale: document.getElementById("settingInvertScale"),
    settingShowGrid: document.getElementById("settingShowGrid"),
    settingUpColor: document.getElementById("settingUpColor"),
    settingDownColor: document.getElementById("settingDownColor"),
    settingsResetBtn: document.getElementById("settingsResetBtn"),
    settingsDoneBtn: document.getElementById("settingsDoneBtn"),
    ownerBtn: document.getElementById("ownerBtn"),
    ownerBtnLabel: document.getElementById("ownerBtnLabel"),
    ownerModal: document.getElementById("ownerModal"),
    ownerModalClose: document.getElementById("ownerModalClose"),
    ownerLoginForm: document.getElementById("ownerLoginForm"),
    ownerSessionView: document.getElementById("ownerSessionView"),
    ownerPasswordInput: document.getElementById("ownerPasswordInput"),
    ownerLoginError: document.getElementById("ownerLoginError"),
    ownerLoginSubmit: document.getElementById("ownerLoginSubmit"),
    ownerLogoutBtn: document.getElementById("ownerLogoutBtn"),
    chartContainer: document.getElementById("chartContainer"),
    overlayCanvas: document.getElementById("overlayCanvas"),
    loadingPill: document.getElementById("loadingPill"),
    watchlistSheet: document.getElementById("watchlistSheet"),
    watchlistCloseBtn: document.getElementById("watchlistCloseBtn"),
    watchlistList: document.getElementById("watchlistList"),
    watchlistCount: document.getElementById("watchlistCount"),
    mNavWatchlist: document.getElementById("mNavWatchlist"),
    mNavChart: document.getElementById("mNavChart"),
    mNavResearch: document.getElementById("mNavResearch"),
    mNavObjects: document.getElementById("mNavObjects"),
  };

  let overlayApi = null;
  const chartApi = App.initChart(
    el,
    () => overlayApi && overlayApi.schedule(),
    () => loadMoreOlder(),
  );
  overlayApi = App.initOverlay(el.overlayCanvas, chartApi);

  new ResizeObserver(() => {
    const w = el.chartContainer.clientWidth;
    const h = el.chartContainer.clientHeight;
    chartApi.chart.applyOptions({ width: w, height: h });
    overlayApi.resize(w, h);
    chartApi.positionAxisGear();
  }).observe(el.chartContainer);

  function updateHeaderPair() {
    const { base, quote, isPair } = splitPair(state.symbol, state.market);
    el.headerPairIcons.innerHTML = pairIconHtml(state.symbol, state.market);
    el.headerSymName.textContent = isPair ? `${base.toUpperCase()}/${quote.toUpperCase()}` : state.symbol.toUpperCase();
    el.exchangeTag.textContent = state.source.toUpperCase();
  }

  function updateEyeAllIcon() {
    const anyOn = state.objects.some((o) => isObjectVisible(o.id, Boolean(o.defaultVisible)));
    el.eyeAllOpen.classList.toggle("hidden", !anyOn);
    el.eyeAllClosed.classList.toggle("hidden", anyOn);
  }

  function updateCountBadge(id, count) {
    const badge = el.objectsList.querySelector(`[data-count-for="${id}"]`);
    if (badge) badge.textContent = fmtCount(count);
  }

  function setResearchOpen(open) {
    state.researchOpen = Boolean(open);
    el.researchView.classList.toggle("hidden", !state.researchOpen);
    if (el.researchToggleBtn) el.researchToggleBtn.classList.toggle("active", state.researchOpen);
    if (state.researchOpen) {
      el.watchlistSheet.classList.add("hidden");
      if (document.documentElement.classList.contains("is-mobile")) {
        el.objectsDrawer.classList.add("hidden");
      }
      renderStats(el.statsContent);
    }
    el.mNavChart.classList.toggle("active", !state.researchOpen && el.watchlistSheet.classList.contains("hidden") && (el.objectsDrawer.classList.contains("hidden") || !document.documentElement.classList.contains("is-mobile")));
    if (el.mNavResearch) el.mNavResearch.classList.toggle("active", state.researchOpen);
    el.mNavWatchlist.classList.toggle("active", false);
    if (state.researchOpen) el.mNavObjects.classList.toggle("active", false);
    requestAnimationFrame(chartApi.positionAxisGear);
  }
  App.closeResearch = () => setResearchOpen(false);

  function setMobilePanel(panel) {
    const isWL = panel === "watchlist";
    const isRes = panel === "research";
    const isObj = panel === "objects";
    state.researchOpen = isRes;
    el.researchView.classList.toggle("hidden", !isRes);
    if (el.researchToggleBtn) el.researchToggleBtn.classList.toggle("active", isRes);
    el.watchlistSheet.classList.toggle("hidden", !isWL);
    if (document.documentElement.classList.contains("is-mobile")) {
      el.objectsDrawer.classList.toggle("hidden", !isObj);
    }
    el.mNavChart.classList.toggle("active", !isWL && !isRes && !isObj);
    el.mNavWatchlist.classList.toggle("active", isWL);
    if (el.mNavResearch) el.mNavResearch.classList.toggle("active", isRes);
    el.mNavObjects.classList.toggle("active", isObj);
    if (isWL) renderWatchlist();
    if (isRes) renderStats(el.statsContent);
    if (isObj) renderObjectsList();
    requestAnimationFrame(chartApi.positionAxisGear);
  }

  function setChartData(bars, preserveView = false) {
    const prevLogical = preserveView ? chartApi.chart.timeScale().getVisibleLogicalRange() : null;
    const addedCount = preserveView ? bars.length - state.bars.length : 0;
    state.bars = bars;
    state.ichimoku = bars.length ? computeIchimoku(bars) : null;
    chartApi.candleSeries.setData(
      bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }))
    );
    if (preserveView && prevLogical && addedCount > 0) {
      chartApi.chart.timeScale().setVisibleLogicalRange({
        from: prevLogical.from + addedCount,
        to: prevLogical.to + addedCount,
      });
    }
    updateHeaderPair();
    overlayApi.schedule();
    requestAnimationFrame(chartApi.positionAxisGear);
  }

  function renderObjectsList() {
    updateEyeAllIcon();

    const atrBarHtml = `
      <div class="obj-compact-row atr-global-row" title="ATR(14) touch tolerance applied to Flats, Tips, and Bermudas (0 = exact touch)">
        <span class="mf-k">Touch Tolerance</span>
        <div class="fields-group">
          <label class="mini-field"><span class="mf-k">ATR</span><input type="number" inputmode="decimal" id="globalAtrTolInput" class="mf-in" min="0" max="5" step="0.05" value="${state.atrTol}" style="width:40px" /></label>
          <button type="button" class="seg-btn ${state.atrTol === 0 ? "active" : ""}" id="atrExactBtn" title="Exact touch">0</button>
          <button type="button" class="seg-btn ${Math.abs(state.atrTol - 0.2) < 1e-6 ? "active" : ""}" id="atr020Btn" title="±0.20 ATR">0.2</button>
          <button type="button" class="seg-btn ${Math.abs(state.atrTol - 0.35) < 1e-6 ? "active" : ""}" id="atr035Btn" title="±0.35 ATR">0.35</button>
        </div>
      </div>`;

    el.objectsList.innerHTML = atrBarHtml + state.objects.map((obj) => {
      const checked = isObjectVisible(obj.id, Boolean(obj.defaultVisible));
      const countVal = obj.id === "flats"
        ? state.flatsMeta.count
        : (obj.id === "tips" ? state.tipsMeta.count : (obj.id === "bermudas" ? state.bermudasMeta.count : (obj.id === "positions" ? state.positionsMeta.count : null)));
      const countBadge = countVal != null ? `<span class="obj-count" data-count-for="${obj.id}">${fmtCount(countVal)}</span>` : "";

      let extraHtml = "";
      if (obj.id === "flats") {
        const l = state.flatsConfig.lines;
        extraHtml = `
          <div class="obj-compact-row ${checked ? "" : "dimmed"}">
            <div class="dot-group">
              <button type="button" class="color-dot-btn yellow ${l.span_b ? "active" : ""}" data-line-group="flats" data-line="span_b" title="Span B"></button>
              <button type="button" class="color-dot-btn blue ${l.tenkan ? "active" : ""}" data-line-group="flats" data-line="tenkan" title="Tenkan"></button>
              <button type="button" class="color-dot-btn red ${l.kijun ? "active" : ""}" data-line-group="flats" data-line="kijun" title="Kijun"></button>
            </div>
            <div class="fields-group">
              <label class="mini-field" title="Min length"><span class="mf-k">L</span><input type="number" inputmode="numeric" id="flatMinLenInput" class="mf-in" min="2" max="500" value="${state.flatsConfig.minLen}" /></label>
              <label class="mini-field" title="Penetration %"><span class="mf-k mf-icon">${SYRINGE_SVG}</span><input type="number" inputmode="decimal" id="flatPenPctInput" class="mf-in" min="0" max="100" step="0.1" value="${state.flatsConfig.penPct}" /></label>
              <label class="mini-field" title="Min Max-R"><span class="mf-k">R</span><input type="number" inputmode="decimal" id="flatMinRInput" class="mf-in" min="0" max="1000" step="0.5" value="${state.flatsConfig.minR}" /></label>
            </div>
          </div>`;
      } else if (obj.id === "tips") {
        const l = state.tipsConfig.lines;
        extraHtml = `
          <div class="obj-compact-row ${checked ? "" : "dimmed"}">
            <div class="dot-group">
              <button type="button" class="color-dot-btn yellow ${l.span_b ? "active" : ""}" data-line-group="tips" data-line="span_b" title="Span B"></button>
              <button type="button" class="color-dot-btn green ${l.span_a ? "active" : ""}" data-line-group="tips" data-line="span_a" title="Span A"></button>
              <button type="button" class="color-dot-btn blue ${l.tenkan ? "active" : ""}" data-line-group="tips" data-line="tenkan" title="Tenkan"></button>
              <button type="button" class="color-dot-btn red ${l.kijun ? "active" : ""}" data-line-group="tips" data-line="kijun" title="Kijun"></button>
            </div>
            <div class="fields-group">
              <label class="mini-field" title="Penetration %"><span class="mf-k mf-icon">${SYRINGE_SVG}</span><input type="number" inputmode="decimal" id="tipPenPctInput" class="mf-in" min="0" max="100" step="0.1" value="${state.tipsConfig.penPct}" /></label>
              <label class="mini-field" title="Min Max-R"><span class="mf-k">R</span><input type="number" inputmode="decimal" id="tipMinRInput" class="mf-in" min="0" max="1000" step="0.5" value="${state.tipsConfig.minR}" /></label>
            </div>
          </div>`;
      } else if (obj.id === "bermudas") {
        const inc = Boolean(state.bermudasConfig.includeTouched);
        extraHtml = `
          <div class="obj-compact-row ${checked ? "" : "dimmed"}">
            <div class="seg-toggle" role="group" aria-label="Bermuda filter">
              <button type="button" class="seg-btn ${!inc ? "active" : ""}" data-bermuda-mode="open">Untouched</button>
              <button type="button" class="seg-btn ${inc ? "active" : ""}" data-bermuda-mode="all">All</button>
            </div>
          </div>`;
      } else if (obj.id === "positions") {
        const pc = state.positionsConfig;
        const st = state.positionsMeta.stats;
        const stTxt = st && st.closed ? `${st.winRate}% · ${st.avgRGross >= 0 ? "+" : ""}${st.avgRGross}R · best ${st.bestR}R` : "—";
        extraHtml = `
          <div class="obj-compact-row pos-ctrl-row ${checked ? "" : "dimmed"}">
            <select id="posExitModeSel" class="setting-select pos-sel" title="Exit mode">
              <option value="kumo_trail" ${pc.exitMode === "kumo_trail" ? "selected" : ""}>Kumo Trail</option>
              <option value="kijun_trail" ${pc.exitMode === "kijun_trail" ? "selected" : ""}>Kijun Trail</option>
              <option value="tenkan_trail" ${pc.exitMode === "tenkan_trail" ? "selected" : ""}>Tenkan Trail</option>
              <option value="bermuda_tp" ${pc.exitMode === "bermuda_tp" ? "selected" : ""}>Bermuda TP</option>
              <option value="fixed_1_2" ${pc.exitMode === "fixed_1_2" ? "selected" : ""}>Fixed 1:2</option>
            </select>
            <select id="posObjFilterSel" class="setting-select pos-sel" title="Entry setup (matches Research → Equity)">
              <option value="dbl_ichi" ${pc.objFilter === "dbl_ichi" ? "selected" : ""}>Dbl Ichi ★</option>
              <option value="all5_align" ${pc.objFilter === "all5_align" ? "selected" : ""}>All-5 Align ★</option>
              <option value="double_pinch" ${pc.objFilter === "double_pinch" ? "selected" : ""}>Dbl Pinch</option>
              <option value="kumobo_base" ${pc.objFilter === "kumobo_base" ? "selected" : ""}>KumoBO Base ★</option>
              <option value="kumobo_mid" ${pc.objFilter === "kumobo_mid" ? "selected" : ""}>KumoBO MID ★</option>
              <option value="futsqueeze" ${pc.objFilter === "futsqueeze" ? "selected" : ""}>FutSqueeze</option>
              <option value="futtwist" ${pc.objFilter === "futtwist" ? "selected" : ""}>FutTwist</option>
              <option value="combined" ${pc.objFilter === "combined" ? "selected" : ""}>Combined</option>
              <option value="proj_tips" ${pc.objFilter === "proj_tips" ? "selected" : ""}>Proj Tips ★</option>
              <option value="bermuda" ${pc.objFilter === "bermuda" ? "selected" : ""}>Bermuda</option>
              <option value="flats" ${pc.objFilter === "flats" ? "selected" : ""}>Flats (SpanB ★)</option>
              <option value="all" ${pc.objFilter === "all" ? "selected" : ""}>All</option>
            </select>
            <div class="seg-toggle" style="width:100%;justify-content:center" role="group" aria-label="Sniper mode">
              <button type="button" class="seg-btn ${!pc.sniperOnly ? "active" : ""}" data-sniper-mode="all" style="flex:1">All</button>
              <button type="button" class="seg-btn ${pc.sniperOnly ? "active" : ""}" data-sniper-mode="sniper" style="flex:1">Sniper ★</button>
            </div>
            <div class="pos-mini-stat">${stTxt}</div>
          </div>`;
      }

      const rBoxToggle = (obj.id === "flats" || obj.id === "tips")
        ? `<button type="button" class="r-pos-toggle ${(obj.id === "flats" ? state.flatsConfig.showRBoxes : state.tipsConfig.showRBoxes) ? "active" : ""}" data-rbox-group="${obj.id}" title="Max-R boxes">R</button>`
        : "";

      const objIcon = OBJ_ICONS[obj.id] || `<span class="obj-swatch"></span>`;
      return `
        <div class="object-group">
          <div class="object-card compact ${checked ? "active" : ""}" data-id="${obj.id}">
            <label class="object-card-left">
              <span class="obj-icon">${objIcon}</span>
              <div class="object-name">${obj.name}</div>
            </label>
            <div class="object-card-right">
              ${rBoxToggle}
              ${countBadge}
              <label class="switch-wrap">
                <input type="checkbox" class="obj-toggle" data-obj-id="${obj.id}" ${checked ? "checked" : ""} />
                <span class="toggle-track"></span>
              </label>
            </div>
          </div>
          ${extraHtml}
        </div>`;
    }).join("");

    el.objectsList.querySelectorAll("[data-rbox-group]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const grp = btn.dataset.rboxGroup;
        const cfg = grp === "flats" ? state.flatsConfig : state.tipsConfig;
        cfg.showRBoxes = !cfg.showRBoxes;
        btn.classList.toggle("active", cfg.showRBoxes);
        if (grp === "flats") saveFlatsConfig(); else saveTipsConfig();
        overlayApi.schedule();
      });
    });

    el.objectsList.querySelectorAll(".obj-toggle").forEach((input) => {
      input.addEventListener("change", () => {
        const id = input.getAttribute("data-obj-id");
        state.objectVisibility[id] = input.checked;
        saveVisibility();
        renderObjectsList();
        if (id === "flats") loadFlats();
        if (id === "tips") loadTips();
        if (id === "bermudas") loadBermudas();
        if (id === "positions") loadPositions();
        overlayApi.schedule();
      });
    });

    el.objectsList.querySelectorAll("[data-line-group]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const grp = btn.dataset.lineGroup;
        const line = btn.dataset.line;
        const cfg = grp === "flats" ? state.flatsConfig : state.tipsConfig;
        cfg.lines[line] = !cfg.lines[line];
        btn.classList.toggle("active", cfg.lines[line]);
        if (grp === "flats") { saveFlatsConfig(); loadFlats(); }
        else { saveTipsConfig(); loadTips(); }
      });
    });

    const bindDebounced = (id, fn) => {
      const inp = document.getElementById(id);
      if (!inp) return;
      let timer = null;
      inp.addEventListener("input", () => {
        const raw = inp.value.trim();
        if (raw === "") return;
        const num = parseFloat(raw);
        if (Number.isNaN(num)) return;
        clearTimeout(timer);
        timer = setTimeout(() => fn(num), 220);
      });
    };

    bindDebounced("flatMinLenInput", (v) => { state.flatsConfig.minLen = Math.max(2, Math.min(500, Math.round(v))); saveFlatsConfig(); loadFlats(); });
    bindDebounced("flatPenPctInput", (v) => { state.flatsConfig.penPct = Math.max(0, Math.min(100, v)); saveFlatsConfig(); loadFlats(); });
    bindDebounced("flatMinRInput",   (v) => { state.flatsConfig.minR   = Math.max(0, Math.min(1000, v)); saveFlatsConfig(); loadFlats(); });
    bindDebounced("tipPenPctInput",  (v) => { state.tipsConfig.penPct  = Math.max(0, Math.min(100, v)); saveTipsConfig(); loadTips(); });
    bindDebounced("tipMinRInput",    (v) => { state.tipsConfig.minR    = Math.max(0, Math.min(1000, v)); saveTipsConfig(); loadTips(); });

    const applyAtrTol = (v) => {
      state.atrTol = Math.max(0, Math.min(5, Number(v) || 0));
      saveAtrTol();
      renderObjectsList();
      loadFlats();
      loadTips();
      loadBermudas();
      loadPositions();
    };
    bindDebounced("globalAtrTolInput", applyAtrTol);
    const b0 = document.getElementById("atrExactBtn"); if (b0) b0.addEventListener("click", () => applyAtrTol(0));
    const b2 = document.getElementById("atr020Btn"); if (b2) b2.addEventListener("click", () => applyAtrTol(0.2));
    const b35 = document.getElementById("atr035Btn"); if (b35) b35.addEventListener("click", () => applyAtrTol(0.35));

    const exitSel = document.getElementById("posExitModeSel");
    if (exitSel) exitSel.addEventListener("change", () => {
      state.positionsConfig.exitMode = exitSel.value;
      savePositionsConfig();
      loadPositions();
    });
    const objSel = document.getElementById("posObjFilterSel");
    if (objSel) objSel.addEventListener("change", () => {
      state.positionsConfig.objFilter = objSel.value;
      savePositionsConfig();
      loadPositions();
    });
    el.objectsList.querySelectorAll("[data-sniper-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = btn.dataset.sniperMode === "sniper";
        if (state.positionsConfig.sniperOnly === next) return;
        state.positionsConfig.sniperOnly = next;
        savePositionsConfig();
        el.objectsList.querySelectorAll("[data-sniper-mode]").forEach((b) => {
          b.classList.toggle("active", (b.dataset.sniperMode === "sniper") === next);
        });
        loadPositions();
      });
    });

    el.objectsList.querySelectorAll("[data-bermuda-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextInc = btn.dataset.bermudaMode === "all";
        if (state.bermudasConfig.includeTouched === nextInc) return;
        state.bermudasConfig.includeTouched = nextInc;
        saveBermudasConfig();
        el.objectsList.querySelectorAll("[data-bermuda-mode]").forEach((b) => {
          b.classList.toggle("active", (b.dataset.bermudaMode === "all") === nextInc);
        });
        loadBermudas();
      });
    });
  }

  function setDrawerTab(tab) {
    const isWL = tab === "watchlist";
    if (el.tabObjectsBtn) {
      el.tabObjectsBtn.classList.toggle("active", !isWL);
      el.tabObjectsBtn.setAttribute("aria-selected", String(!isWL));
    }
    if (el.tabWatchlistBtn) {
      el.tabWatchlistBtn.classList.toggle("active", isWL);
      el.tabWatchlistBtn.setAttribute("aria-selected", String(isWL));
    }
    if (el.objectsPane) el.objectsPane.classList.toggle("hidden", isWL);
    if (el.sidebarWatchlistPane) el.sidebarWatchlistPane.classList.toggle("hidden", !isWL);
    if (el.toggleAllObjectsBtn) el.toggleAllObjectsBtn.classList.toggle("hidden", isWL);
    if (isWL) renderWatchlist();
  }

  function renderWatchlist() {
    const items = state.symbolsMeta;
    const targets = [el.watchlistList, el.sidebarWatchlistList].filter(Boolean);
    if (el.watchlistCount) {
      el.watchlistCount.textContent = `${items.length} ${items.length === 1 ? "symbol" : "symbols"}`;
    }
    if (!items.length) {
      for (const box of targets) box.innerHTML = `<div class="empty-state">No pairs available.</div>`;
      return;
    }

    const filterKey = state.watchlistFilter || "all";
    const marketsPresent = Array.from(new Set(items.map((m) => m.market))).sort(
      (a, b) => (MARKET_META[a]?.order ?? 99) - (MARKET_META[b]?.order ?? 99)
    );
    const pills = [
      { key: "all", label: "All" },
      ...marketsPresent.map((mk) => ({ key: mk, label: MARKET_META[mk]?.label || mk })),
    ];
    const filterBarHtml = `
      <div class="wl-filters" role="tablist">
        ${pills.map((p) => `<button type="button" class="wl-pill ${filterKey === p.key ? "active" : ""}" data-wl-filter="${p.key}">${p.label}</button>`).join("")}
      </div>`;

    const filtered = filterKey === "all" ? items : items.filter((m) => m.market === filterKey);
    const groupedHtml = marketsPresent
      .filter((mk) => filterKey === "all" || mk === filterKey)
      .map((mk) => {
        const groupItems = filtered.filter((m) => m.market === mk);
        if (!groupItems.length) return "";
        const heading = filterKey === "all"
          ? `<div class="wl-group-hdr">${MARKET_META[mk]?.label || mk}<span>${groupItems.length}</span></div>`
          : "";
        const rows = groupItems.map((m) => {
          const isActive = m.market === state.market && m.source === state.source && m.symbol === state.symbol;
          const chg = m.change_pct;
          const chgClass = chg == null ? "" : chg >= 0 ? "up" : "down";
          const chgStr = chg == null ? "—" : `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`;
          const { base, quote, isPair } = splitPair(m.symbol, m.market);
          const symLabel = isPair
            ? `${base.toUpperCase()}<span class="wl-quote">/${quote.toUpperCase()}</span>`
            : `${m.symbol.toUpperCase()}`;
          const subLabel = SYMBOL_TITLES[m.symbol] ? `${SYMBOL_TITLES[m.symbol]} · ${m.source.toUpperCase()}` : m.source.toUpperCase();
          return `
            <button class="wl-row ${isActive ? "active" : ""}" type="button" data-key="${m.market}|${m.source}|${m.symbol}">
              <div class="wl-left">
                ${pairIconHtml(m.symbol, m.market)}
                <div class="wl-meta">
                  <div class="wl-sym">${symLabel}</div>
                  <div class="wl-src">${subLabel}</div>
                </div>
              </div>
              <div class="wl-right">
                <div class="wl-price">${m.last_price != null ? fmtPrice(m.last_price) : "—"}</div>
                <div class="wl-chg ${chgClass}">${chgStr}</div>
              </div>
            </button>`;
        }).join("");
        return heading + rows;
      }).join("");

    const html = filterBarHtml + groupedHtml;
    for (const box of targets) {
      box.innerHTML = html;
      box.querySelectorAll("[data-wl-filter]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.watchlistFilter = btn.dataset.wlFilter;
          renderWatchlist();
        });
      });
      box.querySelectorAll(".wl-row").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const [market, source, symbol] = btn.dataset.key.split("|");
          if (document.documentElement.classList.contains("is-mobile")) {
            setMobilePanel("chart");
          } else {
            el.watchlistSheet.classList.add("hidden");
          }
          if (market === state.market && source === state.source && symbol === state.symbol) return;
          state.market = market; state.source = source; state.symbol = symbol;
          updateHeaderPair();
          renderWatchlist();
          await loadInitialCandles();
        });
      });
    }
  }

  async function loadFlats() {
    if (!isObjectVisible("flats", true)) {
      state.flats = []; state.flatsMeta = { count: 0, cppMs: 0, barsScanned: 0 };
      updateCountBadge("flats", 0);
      overlayApi.schedule();
      return;
    }
    const lines = Object.entries(state.flatsConfig.lines).filter(([, on]) => on).map(([k]) => k);
    if (!lines.length) {
      state.flats = []; state.flatsMeta = { count: 0, cppMs: 0, barsScanned: 0 };
      updateCountBadge("flats", 0);
      overlayApi.schedule();
      return;
    }
    try {
      const data = await api.getFlats({
        market: state.market, source: state.source, symbol: state.symbol, tf: state.tf,
        lines, minLen: state.flatsConfig.minLen, penPct: state.flatsConfig.penPct, minR: state.flatsConfig.minR,
        tolAtr: state.atrTol,
      });
      state.flats = data.flats || [];
      state.flatsMeta = { count: data.count || 0, cppMs: data.cppMs || 0, barsScanned: data.barsScanned || 0 };
    } catch (err) {
      console.error(err);
      state.flats = []; state.flatsMeta.count = 0;
    } finally {
      updateCountBadge("flats", state.flatsMeta.count);
      overlayApi.schedule();
    }
  }

  async function loadTips() {
    if (!isObjectVisible("tips", false)) {
      state.tips = []; state.tipsMeta = { count: 0, cppMs: 0, barsScanned: 0 };
      updateCountBadge("tips", 0);
      overlayApi.schedule();
      return;
    }
    const lines = Object.entries(state.tipsConfig.lines).filter(([, on]) => on).map(([k]) => k);
    if (!lines.length) {
      state.tips = []; state.tipsMeta = { count: 0, cppMs: 0, barsScanned: 0 };
      updateCountBadge("tips", 0);
      overlayApi.schedule();
      return;
    }
    try {
      const data = await api.getTips({
        market: state.market, source: state.source, symbol: state.symbol, tf: state.tf,
        lines, penPct: state.tipsConfig.penPct, minR: state.tipsConfig.minR,
        tolAtr: state.atrTol,
      });
      state.tips = data.tips || [];
      state.tipsMeta = { count: data.count || 0, cppMs: data.cppMs || 0, barsScanned: data.barsScanned || 0 };
    } catch (err) {
      console.error(err);
      state.tips = []; state.tipsMeta.count = 0;
    } finally {
      updateCountBadge("tips", state.tipsMeta.count);
      overlayApi.schedule();
    }
  }

  async function loadBermudas() {
    if (!isObjectVisible("bermudas", true)) {
      state.bermudas = []; state.bermudasMeta = { count: 0, cppMs: 0, barsScanned: 0 };
      updateCountBadge("bermudas", 0);
      overlayApi.schedule();
      return;
    }
    try {
      const data = await api.getBermudas({
        market: state.market,
        source: state.source,
        symbol: state.symbol,
        tf: state.tf,
        includeTouched: state.bermudasConfig.includeTouched,
        tolAtr: state.atrTol,
      });
      state.bermudas = data.bermudas || [];
      state.bermudasMeta = { count: data.count || 0, cppMs: data.cppMs || 0, barsScanned: data.barsScanned || 0 };
    } catch (err) {
      console.error(err);
      state.bermudas = []; state.bermudasMeta.count = 0;
    } finally {
      updateCountBadge("bermudas", state.bermudasMeta.count);
      overlayApi.schedule();
    }
  }

  async function loadPositions() {
    if (!isObjectVisible("positions", false)) {
      state.positions = []; state.positionsMeta = { count: 0, stats: null };
      updateCountBadge("positions", 0);
      overlayApi.schedule();
      return;
    }
    try {
      const pc = state.positionsConfig;
      const data = await api.getPositions({
        market: state.market, source: state.source, symbol: state.symbol, tf: state.tf,
        exitMode: pc.exitMode, objFilter: pc.objFilter, sniperOnly: pc.sniperOnly, minLen: pc.minLen, tolAtr: state.atrTol,
      });
      state.positions = data.positions || [];
      state.positionsMeta = { count: (data.positions || []).length, stats: data.stats || null };
      const st = data.stats;
      const mini = el.objectsList.querySelector(".pos-mini-stat");
      if (mini) mini.textContent = st && st.closed ? `${st.winRate}% · ${st.avgRGross >= 0 ? "+" : ""}${st.avgRGross}R · best ${st.bestR}R` : "—";
    } catch (err) {
      console.error(err);
      state.positions = []; state.positionsMeta = { count: 0, stats: null };
    } finally {
      updateCountBadge("positions", state.positionsMeta.count);
      overlayApi.schedule();
    }
  }

  async function loadInitialCandles() {
    state.loading = true;
    state.hasMore = true;
    el.loadingPill.classList.add("visible");
    try {
      const data = await api.getCandles({
        market: state.market, source: state.source, symbol: state.symbol, tf: state.tf,
      });
      state.hasMore = Boolean(data.hasMore);
      setChartData(data.candles, false);
      chartApi.fitLatest();
      loadFlats();
      loadTips();
      loadBermudas();
      loadPositions();
    } catch (err) {
      console.error(err);
    } finally {
      state.loading = false;
      el.loadingPill.classList.remove("visible");
    }
  }

  async function loadMoreOlder() {
    if (state.loading || !state.hasMore || !state.bars.length) return;
    state.loading = true;
    el.loadingPill.classList.add("visible");
    try {
      const data = await api.getCandles({
        market: state.market, source: state.source, symbol: state.symbol, tf: state.tf,
        before: state.bars[0].time,
      });
      state.hasMore = Boolean(data.hasMore);
      if (data.candles.length) setChartData([...data.candles, ...state.bars], true);
    } catch (err) {
      console.error(err);
    } finally {
      state.loading = false;
      el.loadingPill.classList.remove("visible");
    }
  }

  async function loadSymbols() {
    try {
      const data = await api.getSymbols();
      state.symbolsMeta = data.symbols || [];
      if (state.symbolsMeta.length) {
        const hasDefault = state.symbolsMeta.some(
          (m) => m.market === state.market && m.source === state.source && m.symbol === state.symbol
        );
        if (!hasDefault) {
          const first = state.symbolsMeta[0];
          state.market = first.market; state.source = first.source; state.symbol = first.symbol;
        }
        updateHeaderPair();
        renderWatchlist();
      }
    } catch { /* ignore */ }
  }

  function updateOwnerUI() {
    if (el.ownerBtn) el.ownerBtn.classList.toggle("authed", state.isOwner);
    if (el.ownerBtnLabel) el.ownerBtnLabel.textContent = state.isOwner ? "Owner ✓" : "Owner";
    if (el.ownerLoginForm) el.ownerLoginForm.classList.toggle("hidden", state.isOwner);
    if (el.ownerSessionView) el.ownerSessionView.classList.toggle("hidden", !state.isOwner);
  }

  async function checkAuth() {
    try {
      const data = await api.checkAuth();
      state.isOwner = Boolean(data.authenticated);
      updateOwnerUI();
    } catch { /* ignore */ }
  }

  // Event bindings
  el.symbolPillBtn.addEventListener("click", () => {
    if (document.documentElement.classList.contains("is-mobile")) {
      setMobilePanel(el.watchlistSheet.classList.contains("hidden") ? "watchlist" : "chart");
    } else {
      if (state.researchOpen) setResearchOpen(false);
      el.objectsDrawer.classList.remove("hidden");
      el.objectsToggleBtn.classList.add("active");
      setDrawerTab("watchlist");
      requestAnimationFrame(chartApi.positionAxisGear);
    }
  });
  if (el.tabObjectsBtn) el.tabObjectsBtn.addEventListener("click", () => setDrawerTab("objects"));
  if (el.tabWatchlistBtn) el.tabWatchlistBtn.addEventListener("click", () => setDrawerTab("watchlist"));

  el.tfGroup.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tf = btn.dataset.tf;
      if (tf === state.tf) return;
      state.tf = tf;
      el.tfGroup.querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b.dataset.tf === tf));
      await loadInitialCandles();
    });
  });

  el.objectsToggleBtn.addEventListener("click", () => {
    if (state.researchOpen) setResearchOpen(false);
    const open = el.objectsDrawer.classList.contains("hidden");
    el.objectsDrawer.classList.toggle("hidden", !open);
    el.objectsToggleBtn.classList.toggle("active", open);
    requestAnimationFrame(chartApi.positionAxisGear);
  });
  if (el.researchToggleBtn) {
    el.researchToggleBtn.addEventListener("click", () => setResearchOpen(!state.researchOpen));
  }
  el.drawerCloseBtn.addEventListener("click", () => setMobilePanel("chart"));

  el.toggleAllObjectsBtn.addEventListener("click", () => {
    const anyOn = state.objects.some((o) => isObjectVisible(o.id, Boolean(o.defaultVisible)));
    const next = !anyOn;
    for (const o of state.objects) state.objectVisibility[o.id] = next;
    saveVisibility();
    renderObjectsList();
    loadFlats();
    loadTips();
    loadBermudas();
    loadPositions();
    overlayApi.schedule();
  });

  el.mNavWatchlist.addEventListener("click", () => setMobilePanel(el.watchlistSheet.classList.contains("hidden") ? "watchlist" : "chart"));
  el.mNavChart.addEventListener("click", () => setMobilePanel("chart"));
  if (el.mNavResearch) {
    el.mNavResearch.addEventListener("click", () => setMobilePanel(el.researchView.classList.contains("hidden") ? "research" : "chart"));
  }
  el.mNavObjects.addEventListener("click", () => setMobilePanel(el.objectsDrawer.classList.contains("hidden") ? "objects" : "chart"));
  el.watchlistCloseBtn.addEventListener("click", () => setMobilePanel("chart"));
  el.fitBtn.addEventListener("click", () => chartApi.fitLatest());

  if (el.ownerBtn) {
    el.ownerBtn.addEventListener("click", () => {
      el.ownerLoginError.classList.add("hidden");
      el.ownerModal.classList.remove("hidden");
      if (!state.isOwner) el.ownerPasswordInput.focus();
    });
  }
  el.ownerModalClose.addEventListener("click", () => el.ownerModal.classList.add("hidden"));
  el.ownerModal.addEventListener("click", (e) => { if (e.target === el.ownerModal) el.ownerModal.classList.add("hidden"); });

  async function submitOwnerLogin() {
    const password = el.ownerPasswordInput.value;
    if (!password) return;
    el.ownerLoginError.classList.add("hidden");
    const resp = await api.login(password);
    if (!resp.ok) {
      el.ownerLoginError.textContent = "Invalid password";
      el.ownerLoginError.classList.remove("hidden");
      return;
    }
    el.ownerPasswordInput.value = "";
    state.isOwner = true;
    updateOwnerUI();
    el.ownerModal.classList.add("hidden");
  }
  el.ownerLoginSubmit.addEventListener("click", submitOwnerLogin);
  el.ownerPasswordInput.addEventListener("keydown", (e) => { if (e.key === "Enter") submitOwnerLogin(); });
  el.ownerLogoutBtn.addEventListener("click", async () => {
    await api.logout();
    state.isOwner = false;
    updateOwnerUI();
    el.ownerModal.classList.add("hidden");
  });

  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
    const k = e.key.toLowerCase();
    if (k === "escape") {
      chartApi.closeScaleMenu();
      el.chartSettingsModal.classList.add("hidden");
      setMobilePanel("chart");
    } else if (k === "o") {
      el.objectsToggleBtn.click();
    } else if (k === "s") {
      setResearchOpen(!state.researchOpen);
    } else if (k === "r") {
      chartApi.fitLatest();
    }
  });

  if (document.documentElement.classList.contains("is-mobile")) {
    el.objectsDrawer.classList.add("hidden");
    el.objectsToggleBtn.classList.remove("active");
  } else {
    el.objectsToggleBtn.classList.add("active");
  }

  setInterval(() => {
    if ((isObjectVisible("ichimoku", false) || isObjectVisible("flats", true) || isObjectVisible("tips", false) || isObjectVisible("bermudas", true) || isObjectVisible("positions", false)) && state.bars.length) {
      overlayApi.schedule();
    }
  }, 150);

  (async () => {
    updateHeaderPair();
    chartApi.applySettings();
    renderObjectsList();
    await checkAuth();
    await loadSymbols();
    await loadInitialCandles();
  })();
})(window);
