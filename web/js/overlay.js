/* HiDPI Canvas overlay renderer for Ichimoku, Flats, Tips, and Max-R boxes. */
(function (root) {
  "use strict";

  function computeIchimoku(bars, tenkanP = 9, kijunP = 26, senkouBP = 52, disp = 26) {
    const n = bars.length;
    const tenkan = new Float64Array(n).fill(NaN);
    const kijun = new Float64Array(n).fill(NaN);
    const spanA = new Float64Array(n + disp).fill(NaN);
    const spanB = new Float64Array(n + disp).fill(NaN);

    const mid = (end, period) => {
      let hi = -Infinity, lo = Infinity;
      for (let i = end - period + 1; i <= end; i++) {
        if (bars[i].high > hi) hi = bars[i].high;
        if (bars[i].low < lo) lo = bars[i].low;
      }
      return (hi + lo) * 0.5;
    };

    for (let i = 0; i < n; i++) {
      if (i >= tenkanP - 1) tenkan[i] = mid(i, tenkanP);
      if (i >= kijunP - 1) kijun[i] = mid(i, kijunP);
      if (i >= kijunP - 1 && !Number.isNaN(tenkan[i])) spanA[i + disp] = (tenkan[i] + kijun[i]) * 0.5;
      if (i >= senkouBP - 1) spanB[i + disp] = mid(i, senkouBP);
    }
    return { tenkan, kijun, spanA, spanB, disp, length: n };
  }

  root.TradeApp.computeIchimoku = computeIchimoku;

  root.TradeApp.initOverlay = function initOverlay(canvas, chartApi) {
    const { state, LEVEL_COLORS, isObjectVisible } = root.TradeApp;
    const ctx = canvas.getContext("2d");
    let rafPending = false;

    function drawLineSeries(arr, fromIdx, toIdx, color, width = 1.2) {
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      let started = false;
      for (let i = fromIdx; i <= toIdx; i++) {
        const v = arr[i];
        if (v == null || Number.isNaN(v)) { started = false; continue; }
        const x = chartApi.logicalToX(i);
        const y = chartApi.priceToY(v);
        if (x == null || y == null) { started = false; continue; }
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    function renderIchimoku(fromIdx, toIdx) {
      const ich = state.ichimoku;
      if (!ich || !ich.length) return;
      const maxCloud = ich.spanA.length - 1;
      const cFrom = Math.max(0, fromIdx - 1);
      const cTo = Math.min(maxCloud, toIdx + 1);

      for (let i = cFrom; i < cTo; i++) {
        const a0 = ich.spanA[i], b0 = ich.spanB[i];
        const a1 = ich.spanA[i + 1], b1 = ich.spanB[i + 1];
        if (Number.isNaN(a0) || Number.isNaN(b0) || Number.isNaN(a1) || Number.isNaN(b1)) continue;
        const x0 = chartApi.logicalToX(i), x1 = chartApi.logicalToX(i + 1);
        const ya0 = chartApi.priceToY(a0), yb0 = chartApi.priceToY(b0);
        const ya1 = chartApi.priceToY(a1), yb1 = chartApi.priceToY(b1);
        if (x0 == null || x1 == null || ya0 == null || yb0 == null || ya1 == null || yb1 == null) continue;
        ctx.beginPath();
        ctx.moveTo(x0, ya0);
        ctx.lineTo(x1, ya1);
        ctx.lineTo(x1, yb1);
        ctx.lineTo(x0, yb0);
        ctx.closePath();
        ctx.fillStyle = a1 >= b1 ? "rgba(60, 120, 70, 0.14)" : "rgba(120, 40, 35, 0.18)";
        ctx.fill();
      }

      drawLineSeries(ich.spanA, cFrom, cTo, "#6f8a62", 1);
      drawLineSeries(ich.spanB, cFrom, cTo, "#a19660", 1);

      const lFrom = Math.max(0, fromIdx - 1);
      const lTo = Math.min(ich.length - 1, toIdx + 1);
      drawLineSeries(ich.tenkan, lFrom, lTo, "#3b64c9", 1.25);
      drawLineSeries(ich.kijun, lFrom, lTo, "#9e3e3e", 1.25);
    }

    function renderRBox(f, xTouch, y, w) {
      if (!f.mitigated || f.touchTime == null || f.peakTime == null || f.maxR <= 0) return;
      const x1 = xTouch;
      const x2Raw = chartApi.timeToX(f.peakTime);
      if (x2Raw == null) return;
      const x2 = Math.max(x1 + 10, x2Raw);
      if (x2 < -20 || x1 > w + 20) return;
      const ySl = chartApi.priceToY(f.slPrice);
      const yTp = chartApi.priceToY(f.tpPrice);
      if (ySl == null || yTp == null) return;

      const boxW = x2 - x1;
      const tpTop = Math.min(y, yTp);
      const tpH = Math.max(2, Math.abs(yTp - y));
      ctx.fillStyle = "rgba(108, 155, 255, 0.16)";
      ctx.fillRect(x1, tpTop, boxW, tpH);
      ctx.strokeStyle = "rgba(108, 155, 255, 0.55)";
      ctx.lineWidth = 1;
      ctx.strokeRect(x1, tpTop, boxW, tpH);

      const slTop = Math.min(y, ySl);
      const slH = Math.max(2, Math.abs(ySl - y));
      ctx.fillStyle = "rgba(245, 157, 61, 0.18)";
      ctx.fillRect(x1, slTop, boxW, slH);
      ctx.strokeStyle = "rgba(245, 157, 61, 0.55)";
      ctx.lineWidth = 1;
      ctx.strokeRect(x1, slTop, boxW, slH);

      ctx.beginPath();
      ctx.strokeStyle = "rgba(230, 237, 243, 0.65)";
      ctx.lineWidth = 1;
      ctx.moveTo(x1, y);
      ctx.lineTo(x2, y);
      ctx.stroke();

      const rLabel = `${Number(f.maxR).toFixed(f.maxR >= 10 ? 1 : 2)}R`;
      ctx.font = "600 10.5px 'JetBrains Mono', monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const labelX = Math.max(x1 + 18, Math.min(x2 - 18, x1 + boxW * 0.5));
      const labelY = tpH >= 18 ? tpTop + tpH * 0.5 : (f.isLong ? tpTop - 9 : tpTop + tpH + 9);
      const tw = ctx.measureText(rLabel).width;
      ctx.fillStyle = "rgba(5, 5, 5, 0.78)";
      ctx.fillRect(labelX - tw * 0.5 - 4, labelY - 7, tw + 8, 14);
      ctx.fillStyle = "#9bb8ff";
      ctx.fillText(rLabel, labelX, labelY + 0.5);
    }

    function renderLevels(items, showRBoxes, isTip) {
      if (!items || !items.length || !state.bars.length) return;
      const w = canvas.clientWidth || 0;
      const h = canvas.clientHeight || 0;
      const rightEdgeTs = state.bars[state.bars.length - 1].time;
      const rightEdgeX = Math.min(w, chartApi.timeToX(rightEdgeTs) ?? w);

      for (let i = 0; i < items.length; i++) {
        const f = items[i];
        const y = chartApi.priceToY(f.price);
        if (y == null || y < -20 || y > h + 20) continue;

        const xStart = chartApi.timeToX(f.startTime);
        const xEnd = chartApi.timeToX(f.endTime);
        const xTouch = f.mitigated && f.touchTime != null ? chartApi.timeToX(f.touchTime) : rightEdgeX;
        if (xStart == null || xTouch == null) continue;
        if (xTouch < -20 || xStart > w + 20) continue;

        const pal = LEVEL_COLORS[f.line] || LEVEL_COLORS.span_b;
        const drawStartX = Math.max(-20, xStart);
        const drawEndRunX = isTip
          ? drawStartX
          : (xEnd != null ? Math.min(w + 20, Math.max(drawStartX, Math.min(xEnd, xTouch))) : drawStartX);
        const drawTouchX = Math.min(w + 20, Math.max(drawEndRunX, xTouch));

        if (!isTip) {
          ctx.beginPath();
          ctx.setLineDash([]);
          ctx.strokeStyle = pal.solid;
          ctx.lineWidth = 1.6;
          ctx.moveTo(drawStartX, y);
          ctx.lineTo(drawEndRunX, y);
          ctx.stroke();
        }

        if (drawTouchX > drawEndRunX) {
          ctx.beginPath();
          ctx.setLineDash(isTip ? [3, 3] : (f.mitigated ? [4, 3] : [6, 4]));
          ctx.strokeStyle = isTip ? pal.solid : pal.ray;
          ctx.lineWidth = 1.1;
          ctx.moveTo(drawEndRunX, y);
          ctx.lineTo(drawTouchX, y);
          ctx.stroke();
          ctx.setLineDash([]);
        }

        if (xStart >= -6 && xStart <= w + 6) {
          ctx.beginPath();
          ctx.fillStyle = pal.dot;
          if (isTip) {
            const s = 3.6;
            ctx.moveTo(xStart, y - s);
            ctx.lineTo(xStart + s, y);
            ctx.lineTo(xStart, y + s);
            ctx.lineTo(xStart - s, y);
            ctx.closePath();
            ctx.fill();
          } else {
            ctx.arc(xStart, y, 2.3, 0, Math.PI * 2);
            ctx.fill();
          }
        }

        if (f.mitigated && xTouch >= -6 && xTouch <= w + 6) {
          ctx.beginPath();
          ctx.strokeStyle = pal.dot;
          ctx.lineWidth = 1.2;
          ctx.arc(xTouch, y, 2.6, 0, Math.PI * 2);
          ctx.stroke();
        }

        if (showRBoxes) renderRBox(f, xTouch, y, w);
      }
    }

    function renderBermudas() {
      const items = state.bermudas;
      if (!items || !items.length || !state.bars.length) return;
      const w = canvas.clientWidth || 0;
      const h = canvas.clientHeight || 0;

      const firstBarTs = state.bars[0].time;
      const lastBarTs = state.bars[state.bars.length - 1].time;
      const rightEdgeX = Math.min(w, chartApi.timeToX(lastBarTs) ?? w);

      for (let i = 0; i < items.length; i++) {
        const b = items[i];
        const yHigh = chartApi.priceToY(b.highPrice);
        const yLow = chartApi.priceToY(b.lowPrice);
        if (yHigh == null || yLow == null) continue;

        const top = Math.min(yHigh, yLow);
        const boxH = Math.max(1.5, Math.abs(yLow - yHigh));
        if (top > h + 20 || top + boxH < -20) continue;

        // End of zone: first touch bar when mitigated, otherwise the latest candle.
        let zoneEndX;
        if (b.mitigated && b.touchTime != null) {
          if (b.touchTime < firstBarTs) continue;
          const xTouchRaw = b.touchTime > lastBarTs ? rightEdgeX : chartApi.timeToX(b.touchTime);
          if (xTouchRaw == null) continue;
          zoneEndX = Math.min(rightEdgeX, xTouchRaw);
        } else {
          zoneEndX = rightEdgeX;
        }

        const startedBeforeLoaded = b.startTime < firstBarTs;
        const xStartRaw = startedBeforeLoaded ? -20 : chartApi.timeToX(b.startTime);
        if (xStartRaw == null || xStartRaw > zoneEndX) continue;
        if (zoneEndX < -20) continue;

        const xStart = Math.max(-20, xStartRaw);
        let xOriginEnd;
        if (b.endTime < firstBarTs) {
          xOriginEnd = -20;
        } else if (b.endTime > lastBarTs) {
          xOriginEnd = zoneEndX;
        } else {
          const xEndRaw = chartApi.timeToX(b.endTime);
          xOriginEnd = xEndRaw != null ? Math.min(zoneEndX, Math.max(xStart, xEndRaw)) : xStart;
        }

        const alphaScale = b.mitigated ? 0.6 : 1.0;
        const zoneFill = b.isBullish
          ? `rgba(60, 120, 70, ${(0.12 * alphaScale).toFixed(3)})`
          : `rgba(135, 45, 40, ${(0.13 * alphaScale).toFixed(3)})`;
        const originFill = b.isBullish
          ? `rgba(60, 120, 70, ${(0.24 * alphaScale).toFixed(3)})`
          : `rgba(135, 45, 40, ${(0.25 * alphaScale).toFixed(3)})`;
        const border = b.isBullish
          ? `rgba(111, 138, 98, ${(0.72 * alphaScale).toFixed(3)})`
          : `rgba(175, 78, 72, ${(0.75 * alphaScale).toFixed(3)})`;
        const rayBorder = b.isBullish
          ? `rgba(111, 138, 98, ${(0.42 * alphaScale).toFixed(3)})`
          : `rgba(175, 78, 72, ${(0.45 * alphaScale).toFixed(3)})`;

        // Extended Bermuda zone up to touch bar (if mitigated) or latest candle (if open).
        if (zoneEndX > xOriginEnd) {
          ctx.fillStyle = zoneFill;
          ctx.fillRect(xOriginEnd, top, zoneEndX - xOriginEnd, boxH);
          ctx.beginPath();
          ctx.setLineDash([4, 4]);
          ctx.strokeStyle = rayBorder;
          ctx.lineWidth = 1;
          ctx.moveTo(xOriginEnd, top);
          ctx.lineTo(zoneEndX, top);
          ctx.moveTo(xOriginEnd, top + boxH);
          ctx.lineTo(zoneEndX, top + boxH);
          if (b.mitigated) {
            ctx.moveTo(zoneEndX, top);
            ctx.lineTo(zoneEndX, top + boxH);
          }
          ctx.stroke();
          ctx.setLineDash([]);
        }

        // Origin cloud segment highlight box.
        if (xOriginEnd > xStart) {
          ctx.fillStyle = originFill;
          ctx.fillRect(xStart, top, xOriginEnd - xStart, boxH);
          ctx.strokeStyle = border;
          ctx.lineWidth = 1;
          ctx.strokeRect(xStart, top, xOriginEnd - xStart, boxH);
        }
      }
    }

    function render() {
      const w = canvas.clientWidth || 0;
      const h = canvas.clientHeight || 0;
      ctx.clearRect(0, 0, w, h);
      if (!state.bars.length) return;
      const range = chartApi.chart.timeScale().getVisibleLogicalRange();
      if (!range) return;
      const fromIdx = Math.floor(range.from) - 2;
      const toIdx = Math.ceil(range.to) + 2;

      if (isObjectVisible("bermudas", true)) renderBermudas();
      if (isObjectVisible("ichimoku", false)) renderIchimoku(fromIdx, toIdx);
      if (isObjectVisible("flats", true)) renderLevels(state.flats, state.flatsConfig.showRBoxes, false);
      if (isObjectVisible("tips", false)) renderLevels(state.tips, state.tipsConfig.showRBoxes, true);
      if (isObjectVisible("positions", false)) renderPositions();
    }

    function timeToXSnap(ts) {
      const direct = chartApi.timeToX(ts);
      if (direct != null) return direct;
      const bars = state.bars;
      if (!bars || !bars.length) return null;
      let lo = 0, hi = bars.length - 1;
      if (ts <= bars[0].time) return chartApi.timeToX(bars[0].time);
      if (ts >= bars[hi].time) return chartApi.timeToX(bars[hi].time);
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (bars[mid].time <= ts) lo = mid;
        else hi = mid - 1;
      }
      return chartApi.timeToX(bars[lo].time);
    }

    function renderPositions() {
      const items = state.positions;
      if (!items || !items.length || !state.bars.length) return;
      const w = canvas.clientWidth || 0;
      const h = canvas.clientHeight || 0;
      const firstTs = state.bars[0].time;
      const lastTs = state.bars[state.bars.length - 1].time;
      const rightEdgeX = Math.min(w, timeToXSnap(lastTs) ?? w);

      for (let i = 0; i < items.length; i++) {
        const p = items[i];
        if (p.exitTime < firstTs || p.entryTime > lastTs) continue;
        const x1Raw = p.entryTime < firstTs ? -20 : timeToXSnap(p.entryTime);
        const x2Raw = p.exitTime > lastTs ? rightEdgeX : timeToXSnap(p.exitTime);
        if (x1Raw == null || x2Raw == null) continue;
        const x1 = Math.max(-20, x1Raw);
        const x2 = Math.min(w + 20, Math.max(x1 + 10, x2Raw));
        if (x2 < -20 || x1 > w + 20) continue;

        const yE = chartApi.priceToY(p.entryPrice);
        const ySl = chartApi.priceToY(p.initSlPrice);
        const yExit = chartApi.priceToY(p.exitPrice);
        const yTp = p.tpPrice != null ? chartApi.priceToY(p.tpPrice) : null;
        if (yE == null || ySl == null || yExit == null) continue;

        const isWin = p.rGross > 0;
        const boxW = x2 - x1;

        // 1) Initial risk zone (red/amber tint)
        const slTop = Math.min(yE, ySl);
        const slH = Math.max(2, Math.abs(ySl - yE));
        ctx.fillStyle = "rgba(239, 68, 68, 0.14)";
        ctx.fillRect(x1, slTop, boxW, slH);
        ctx.strokeStyle = "rgba(239, 68, 68, 0.55)";
        ctx.lineWidth = 1;
        ctx.strokeRect(x1, slTop, boxW, slH);

        // 2) Profit / target zone (emerald if profit or target box)
        const targetY = yTp != null ? yTp : yExit;
        const favSameSide = p.isLong ? (p.exitPrice > p.entryPrice) : (p.exitPrice < p.entryPrice);
        if (yTp != null || favSameSide) {
          const tpTop = Math.min(yE, targetY);
          const tpH = Math.max(2, Math.abs(targetY - yE));
          ctx.fillStyle = isWin ? "rgba(16, 185, 129, 0.18)" : "rgba(16, 185, 129, 0.07)";
          ctx.fillRect(x1, tpTop, boxW, tpH);
          ctx.strokeStyle = isWin ? "rgba(16, 185, 129, 0.72)" : "rgba(16, 185, 129, 0.35)";
          ctx.lineWidth = 1;
          ctx.strokeRect(x1, tpTop, boxW, tpH);
        }

        // 3) Entry line (crisp white dashed)
        ctx.beginPath();
        ctx.setLineDash([4, 3]);
        ctx.strokeStyle = "rgba(230, 237, 243, 0.85)";
        ctx.lineWidth = 1.1;
        ctx.moveTo(x1, yE);
        ctx.lineTo(x2, yE);
        ctx.stroke();
        ctx.setLineDash([]);

        // 4) Dynamic stepped trailing SL path (Kumo / Kijun / Tenkan trail!)
        if (p.trail && p.trail.length > 1) {
          ctx.beginPath();
          ctx.strokeStyle = "#f59e0b";
          ctx.lineWidth = 1.4;
          let started = false;
          let prevY = null;
          for (let k = 0; k < p.trail.length; k++) {
            const [ts, slp] = p.trail[k];
            const xt = chartApi.timeToX(ts);
            const yt = chartApi.priceToY(slp);
            if (xt == null || yt == null) continue;
            if (!started) { ctx.moveTo(xt, yt); started = true; }
            else { ctx.lineTo(xt, prevY); ctx.lineTo(xt, yt); }
            prevY = yt;
          }
          ctx.stroke();
        }

        // 5) Exit marker dot
        if (x2 >= -6 && x2 <= w + 6 && yExit >= -6 && yExit <= h + 6) {
          ctx.beginPath();
          ctx.fillStyle = isWin ? "#10b981" : "#ef4444";
          ctx.arc(x2, yExit, 3.2, 0, Math.PI * 2);
          ctx.fill();
        }

        // 6) Crisp R badge (includes TF tag when coming from Equity setup)
        const rNum = `${p.rGross >= 0 ? "+" : ""}${Number(p.rGross).toFixed(p.rGross >= 10 || p.rGross <= -10 ? 1 : 2)}R`;
        const rTxt = p.tfLabel ? `${p.tfLabel} ${rNum}` : rNum;
        ctx.font = "600 10px 'JetBrains Mono', monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        const tw = ctx.measureText(rTxt).width;
        const lx = Math.max(x1 + tw * 0.5 + 4, Math.min(x2 - tw * 0.5 - 4, (x1 + x2) * 0.5));
        const ly = p.isLong ? Math.min(yE, targetY) - 9 : Math.max(yE, targetY) + 9;
        if (ly > 8 && ly < h - 8) {
          ctx.fillStyle = "rgba(5, 5, 5, 0.85)";
          ctx.fillRect(lx - tw * 0.5 - 4, ly - 7, tw + 8, 14);
          ctx.fillStyle = isWin ? "#10b981" : "#ef4444";
          ctx.fillText(rTxt, lx, ly + 0.5);
        }
      }
    }

    function schedule() {
      if (rafPending) return;
      rafPending = true;
      requestAnimationFrame(() => {
        rafPending = false;
        render();
      });
    }

    function resize(w, h) {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.floor(w * dpr));
      canvas.height = Math.max(1, Math.floor(h * dpr));
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      schedule();
    }

    return { render, schedule, resize };
  };
})(window);
