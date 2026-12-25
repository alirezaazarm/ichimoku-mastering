/* LightweightCharts setup, price-scale gear menu, and chart settings modal. */
(function (root) {
  "use strict";

  root.TradeApp.initChart = function initChart(el, onOverlayDirty, onLoadMore) {
    const { state, DEFAULT_SETTINGS, TF_SECONDS, saveSettings } = root.TradeApp;

    const chart = LightweightCharts.createChart(el.chartContainer, {
      layout: {
        background: { type: "solid", color: "#050505" },
        textColor: "#9aa6b8",
        fontFamily: "'JetBrains Mono', ui-monospace, monospace",
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: "rgba(148, 163, 184, 0.06)", visible: state.settings.showGrid },
        horzLines: { color: "rgba(148, 163, 184, 0.06)", visible: state.settings.showGrid },
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: {
          color: "rgba(245, 158, 11, 0.45)",
          width: 1,
          style: LightweightCharts.LineStyle.Dashed,
          labelBackgroundColor: "#1a2230",
        },
        horzLine: {
          color: "rgba(245, 158, 11, 0.45)",
          width: 1,
          style: LightweightCharts.LineStyle.Dashed,
          labelBackgroundColor: "#1a2230",
        },
      },
      rightPriceScale: {
        borderColor: "rgba(148, 163, 184, 0.14)",
        scaleMargins: { top: 0.08, bottom: 0.08 },
        mode: state.settings.scaleMode,
        autoScale: state.settings.autoScale,
        invertScale: state.settings.invertScale,
      },
      timeScale: {
        borderColor: "rgba(148, 163, 184, 0.14)",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 10,
        barSpacing: 6,
      },
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: state.settings.upColor,
      downColor: state.settings.downColor,
      borderUpColor: state.settings.upColor,
      borderDownColor: state.settings.downColor,
      wickUpColor: state.settings.wickColor,
      wickDownColor: state.settings.wickColor,
    });

    function positionAxisGear() {
      try {
        const w = Math.max(46, Math.round(chart.priceScale("right").width() || 60));
        el.priceScaleGearBtn.style.width = `${w}px`;
      } catch { /* ignore */ }
    }

    function syncScaleMenuUI() {
      const s = state.settings;
      el.priceScaleMenu.querySelectorAll("[data-scale-mode]").forEach((btn) => {
        btn.classList.toggle("checked", Number(btn.dataset.scaleMode) === Number(s.scaleMode));
      });
      const autoBtn = el.priceScaleMenu.querySelector('[data-scale-action="auto"]');
      if (autoBtn) autoBtn.classList.toggle("checked", Boolean(s.autoScale));
      const invBtn = el.priceScaleMenu.querySelector('[data-scale-action="invert"]');
      if (invBtn) invBtn.classList.toggle("checked", Boolean(s.invertScale));
      el.priceScaleGearBtn.classList.toggle("log-active", Number(s.scaleMode) === 1);
    }

    function syncSettingsModalUI() {
      const s = state.settings;
      el.settingScaleMode.value = String(s.scaleMode);
      el.settingAutoScale.checked = Boolean(s.autoScale);
      el.settingInvertScale.checked = Boolean(s.invertScale);
      el.settingShowGrid.checked = Boolean(s.showGrid);
      el.settingUpColor.value = s.upColor;
      el.settingDownColor.value = s.downColor;
    }

    function applySettings() {
      const s = state.settings;
      chart.priceScale("right").applyOptions({
        mode: Number(s.scaleMode),
        autoScale: Boolean(s.autoScale),
        invertScale: Boolean(s.invertScale),
      });
      chart.applyOptions({
        grid: {
          vertLines: { color: "rgba(148, 163, 184, 0.06)", visible: Boolean(s.showGrid) },
          horzLines: { color: "rgba(148, 163, 184, 0.06)", visible: Boolean(s.showGrid) },
        },
      });
      candleSeries.applyOptions({
        upColor: s.upColor,
        downColor: s.downColor,
        borderUpColor: s.upColor,
        borderDownColor: s.downColor,
        wickUpColor: s.wickColor || "#d1d5db",
        wickDownColor: s.wickColor || "#d1d5db",
      });
      syncScaleMenuUI();
      syncSettingsModalUI();
      saveSettings();
      positionAxisGear();
    }

    function closeScaleMenu() {
      el.priceScaleMenu.classList.add("hidden");
      el.priceScaleGearBtn.setAttribute("aria-expanded", "false");
      el.priceScaleGearBtn.classList.remove("open");
    }

    function timeToX(ts) {
      if (!state.bars.length) return null;
      const direct = chart.timeScale().timeToCoordinate(ts);
      if (direct !== null && direct !== undefined) return direct;
      const step = TF_SECONDS[state.tf] || 60;
      const first = state.bars[0];
      const last = state.bars[state.bars.length - 1];
      const fx = chart.timeScale().timeToCoordinate(first.time);
      const lx = chart.timeScale().timeToCoordinate(last.time);
      const range = chart.timeScale().getVisibleLogicalRange();
      const pxPerBar = (state.bars.length > 1 && fx !== null && lx !== null)
        ? (lx - fx) / (state.bars.length - 1)
        : (range && range.to > range.from ? (el.overlayCanvas.clientWidth || 800) / (range.to - range.from) : 6);
      if (ts < first.time) return fx === null ? -10000 : fx + ((ts - first.time) / step) * pxPerBar;
      if (ts > last.time) return lx === null ? 100000 : lx + ((ts - last.time) / step) * pxPerBar;

      let lo = 0, hi = state.bars.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (state.bars[mid].time < ts) lo = mid + 1;
        else hi = mid;
      }
      return chart.timeScale().timeToCoordinate(state.bars[lo].time);
    }

    // Bind gear & settings modal
    el.priceScaleGearBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = el.priceScaleMenu.classList.contains("hidden");
      el.priceScaleMenu.classList.toggle("hidden", !willOpen);
      el.priceScaleGearBtn.setAttribute("aria-expanded", String(willOpen));
      el.priceScaleGearBtn.classList.toggle("open", willOpen);
      if (willOpen) syncScaleMenuUI();
    });

    el.priceScaleMenu.addEventListener("click", (e) => {
      const btn = e.target.closest(".axis-menu-item");
      if (!btn) return;
      e.stopPropagation();
      if (btn.dataset.scaleMode !== undefined) {
        state.settings.scaleMode = Number(btn.dataset.scaleMode);
        applySettings();
        closeScaleMenu();
        return;
      }
      const action = btn.dataset.scaleAction;
      if (action === "auto") {
        state.settings.autoScale = !state.settings.autoScale;
        applySettings();
      } else if (action === "invert") {
        state.settings.invertScale = !state.settings.invertScale;
        applySettings();
      } else if (action === "settings") {
        closeScaleMenu();
        syncSettingsModalUI();
        el.chartSettingsModal.classList.remove("hidden");
      }
    });

    document.addEventListener("click", (e) => {
      if (!el.priceScaleMenu.classList.contains("hidden") &&
          !el.priceScaleMenu.contains(e.target) &&
          !el.priceScaleGearBtn.contains(e.target)) {
        closeScaleMenu();
      }
    });

    el.chartSettingsClose.addEventListener("click", () => el.chartSettingsModal.classList.add("hidden"));
    el.settingsDoneBtn.addEventListener("click", () => el.chartSettingsModal.classList.add("hidden"));
    el.chartSettingsModal.addEventListener("click", (e) => {
      if (e.target === el.chartSettingsModal) el.chartSettingsModal.classList.add("hidden");
    });
    el.settingScaleMode.addEventListener("change", () => { state.settings.scaleMode = Number(el.settingScaleMode.value); applySettings(); });
    el.settingAutoScale.addEventListener("change", () => { state.settings.autoScale = el.settingAutoScale.checked; applySettings(); });
    el.settingInvertScale.addEventListener("change", () => { state.settings.invertScale = el.settingInvertScale.checked; applySettings(); });
    el.settingShowGrid.addEventListener("change", () => { state.settings.showGrid = el.settingShowGrid.checked; applySettings(); });
    el.settingUpColor.addEventListener("input", () => { state.settings.upColor = el.settingUpColor.value; applySettings(); });
    el.settingDownColor.addEventListener("input", () => { state.settings.downColor = el.settingDownColor.value; applySettings(); });
    el.settingsResetBtn.addEventListener("click", () => { state.settings = { ...DEFAULT_SETTINGS }; applySettings(); });

    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      onOverlayDirty();
      if (!range || state.loading || !state.hasMore || !state.bars.length) return;
      if (range.from < 80) onLoadMore();
    });

    return {
      chart,
      candleSeries,
      timeToX,
      logicalToX: (idx) => chart.timeScale().logicalToCoordinate(idx),
      priceToY: (price) => candleSeries.priceToCoordinate(price),
      positionAxisGear,
      applySettings,
      closeScaleMenu,
      fitLatest: () => {
        const len = state.bars.length;
        if (len) chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, len - 220), to: len + 18 });
      },
    };
  };
})(window);
