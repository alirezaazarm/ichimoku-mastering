# Ichimoku Mastering

A high-speed, zero-leak quantitative research terminal and strategy lab built purely around **Ichimoku Kinko Hyo** — powered by **DuckDB + Hive-partitioned Parquet**, a **C++17 (`-O3`) engine**, **FastAPI**, and a **zero-build TradingView-style Canvas UI**.

All experiments are logged chronologically in [`docs/RESEARCH_JOURNAL.md`](docs/RESEARCH_JOURNAL.md) (`Exp 01` → `Exp 22`).

---

## Key Research Highlights (Zero-Leak · Cross-Market)

Evaluated strictly with **bar-close causality**, **single-use objects** (first touch only), **SL checked before TP**, **next-bar open market entries**, and **market-realistic round-trip fees** (`crypto: 0.08%`, `forex: 0.01%`, `commodity/index: 0.02%`) across **24 assets**:

- **Crypto (7):** `BTCUSD`, `ETHUSD`, `XRPUSD`, `DOGEUSDT`, `TRXUSD`, `DASHUSD`, `ZECUSD` (`2011–2026`)
- **Forex (7):** `AUDUSD`, `EURUSD`, `GBPUSD`, `NZDUSD`, `USDCAD`, `USDCHF`, `USDJPY` (`2024–2026`)
- **Commodity (5):** `NATGAS`, `UKOIL`, `USOIL`, `XAGUSD`, `XAUUSD` (`2024–2026`)
- **Index (5):** `DE40`, `NDX100`, `SPX500`, `UK100`, `US30` (`2024–2026`)

| Rank | Strategy (`Kumo Trail` exit) | `n` | `WR%` | `avgR` | `PF` | `Total R` | `Max DD` | `Assets+` | Crypto | Forex | Cmd | Index |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **1** | **`4h KumoBO MID [0.5–1.2 ATR]`** (`SL=1.5`) | 2,431 | 27.7% | **+0.651R** | **1.99** | **+1,583.5R** | -52.4R | **17/24** | **+0.83R** | **+0.19R** | -0.01R | **+0.34R** |
| **2** | `4h KumoBO MID + FutKumo+` (`SL=2.0 + BE@+1R`) | 1,415 | 27.8% | +0.495R | 1.98 | +701.0R | **-24.4R** | 15/24 | +0.67R | -0.12R | **+0.10R** | +0.07R |
| **3** | `4h KumoBO MID + FutKumo+` (`SL=2.0`) | 1,387 | **32.3%** | +0.556R | 1.99 | +771.1R | -29.9R | 15/24 | +0.76R | -0.12R | +0.05R | +0.01R |
| **4** | `4h KumoBO MID + Fut+ + ChikouSky` | 704 | 26.6% | +0.711R | 2.33 | +500.7R | -21.5R | 12/24 | +0.98R | +0.01R | -0.11R | -0.44R |
| **5** | `4h Proj Tips` (`San≥2 + clen≤15 + vel3<1.8`) | 153 | 27.5% | **+0.907R** | **2.37** | +138.7R | **-14.8R** | 11/22 | **+1.32R** | 0.00R | -0.07R | -0.67R |

**Core take-away:** Heavy filters tuned on crypto hurt out-of-sample Forex/Index generalization. The simplest pure-Ichimoku rule — **`4h KumoBO MID [0.5, 1.2) ATR` with `Kumo Trail`** — was the only strategy profitable across Crypto, Forex, and Indices simultaneously (`17/24` assets positive, `R/DD = 30.2`).

---

## Architecture

```text
ichimoku-mastering/
├── Makefile                        # build / run / check / restart / clean
├── pyproject.toml                  # Python dependencies (uv)
├── .env.example                    # Environment variable template
├── docs/
│   └── RESEARCH_JOURNAL.md         # Full experiment log (Exp 01 → Exp 22)
├── src/
│   ├── trade_data/                 # Market ingestion & Parquet builders
│   ├── trade_ichimoku/             # C++17 (-O3) engine + ctypes bindings
│   │   ├── ichimoku_engine.cpp     # O(N) Donchian, ATR events, 1m barrier resolver
│   │   ├── engine.py               # Python ctypes wrapper
│   │   └── __init__.py             # Public API
│   ├── trade_analysis/             # Zero-leak research & backtest suite
│   │   ├── equity_curve.py         # 24-asset cross-market Equity Curve builder
│   │   ├── ichimoku_exits.py       # Dynamic Kumo/Kijun/Tenkan trail & chart positions
│   │   ├── phase1.py / phase2.py   # MTF causal event studies (1m-exact)
│   │   ├── high_r_anatomy.py       # >=5R vs Blow-through feature pruning
│   │   ├── bermuda_study.py        # Deep Bermuda feature study
│   │   ├── sniper_ichimoku.py      # Classic Ichimoku alignment filters
│   │   └── full_mtf_projected_tips.py
│   └── trade_web/                  # Modular FastAPI backend
│       ├── app.py                  # App factory & router registration
│       ├── config.py               # Paths, timeframes, env settings
│       ├── auth.py                 # Signed HTTP-only cookie session helpers
│       ├── market_repo.py          # DuckDB / Parquet reader
│       └── routes/                 # health, auth, market, ichimoku routers
└── web/                            # Zero-build static frontend
    ├── index.html
    ├── styles.css
    ├── js/
    │   ├── state.js                # Config, palette, persistence, state
    │   ├── api.js                  # Backend API client
    │   ├── chart.js                # LightweightCharts & scale settings
    │   ├── overlay.js              # HiDPI Canvas renderer (Flats/Tips/Bermuda/Positions)
    │   ├── stats.js                # Full-screen Research & 24-asset Equity Curve page
    │   └── main.js                 # UI wiring, watchlist, bottom nav, boot
    ├── icons/                      # Local SVG icons
    └── vendor/                     # LightweightCharts standalone bundle
```

> **Note:** Market data (`data/`), secrets (`.env`), virtual environments (`.venv/`), and compiled binaries (`*.so`) are intentionally excluded via `.gitignore`.

---

## Quick Start

```bash
# 1. Configure environment
cp .env.example .env

# 2. Install Python dependencies
uv sync

# 3. Compile the C++17 Ichimoku engine
make build

# 4. Run syntax & import checks
make check

# 5. Start the API + web terminal
make run
```

To rebuild the 24-asset equity curves once Parquet market data is populated under `data/parquet/`:

```bash
PYTHONPATH=src .venv/bin/python -m trade_analysis.equity_curve
```

---

## Implemented Features & Objects

- **Ichimoku overlays:** `Tenkan (9)`, `Kijun (26)`, `Kumo (Span A / Span B 52, +26)`.
- **Objects:** `Flats`, `Tips` (including causal `+26` Projected Cloud Tips), and `Bermudas` — all with configurable **ATR touch tolerance** (`0 | 0.20 | 0.35 ATR`).
- **Live Positions Overlay:** Synced 1-to-1 with `Research → Equity` (entry, stop loss, target, and orange stepped trailing SL path).
- **Dedicated Research Page:** Full-screen interactive **Equity Curve & Drawdown** explorer with **Market (`ALL 24 | Crypto | Forex | Commodity | Index`)**, Asset, Setup, Exit, TF, and `Cum R / 1% Comp` toggles, plus `Summary`, `High-R (≥5R)`, and `Features` tabs.

---

## Contributors

- **Alireza Azar** ([@alirezaazarm](https://github.com/alirezaazarm)) — Project lead, trading hypotheses, strategy design, domain intuition.
- **Antigravity** (*Google DeepMind — Gemini*) — AI research & engineering partner (C++17 engine, zero-leak backtesting framework, visual chart audits, FastAPI/Canvas UI, and Research Journal).
