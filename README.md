# Ensemble Multi-Factor Trading Framework (Backtrader)

Un framework algoritmic extensibil pentru tranzacționare pe acțiuni (și ușor adaptabil FX/crypto) construit peste **Backtrader**. Îmbină mai multe plugin‑uri de semnal într-un scor agregat per simbol, aplică controale riguroase de risc, instrumentație de integritate a capitalului și logare forensic a motivelor de skip.

> Bilingual: Romanian (RO) descriptions first, concise English (EN) mirrors inline.

## 1. Overview (RO)
Arhitectură „ensemble”: fiecare plugin produce semnale (direcție + conviction). Strat central agregă, aplică filtre (fereastră orară, volatilitate, expected value, expunere, fundamentale), calculează dimensiunea poziției adaptiv și execută bracket-uri (parțial + runner) cu trailing multi‑stage. Fără artificii de rescriere a equity: rezultatele sunt „pure”.

## 1. Overview (EN)
Multi-factor ensemble: plugins emit signals; core aggregates + risk filters (session window, volatility, EV, exposure, fundamentals), adaptive position sizing, split bracket (partial/runner) & multi-stage trailing. No synthetic equity restores.

## Quick Run / Rulare rapidă
RO: Rulează un backtest standard (an 2023 întreg) cu descărcare automată de date dacă lipsesc.
EN: Run a standard full-year (2023) backtest with auto data download if missing.

RO (Prerechizite): Înainte de orice rulare instalează dependențele proiectului:
```powershell
pip install -r requirements.txt
```
EN (Prerequisites): Before running, install dependencies:
```powershell
pip install -r requirements.txt
```

```powershell
python .\scripts\run_equities_ensemble.py 2023
```

Pentru un interval specific (ex: prima săptămână din ianuarie):
For a specific date range (e.g. first week of January):
```powershell
python .\scripts\run_equities_ensemble.py 2023 2023-01-02 2023-01-10
```

## 2. Key Features
- Multi-timeframe feeds: 1H + auto 4H resample.
- 9 plugins: Fundamentals, NewsSentiment, Fib, MeanReversion, VolatilitySqueeze, LiquiditySweep, OpeningRangeBreakout, OrderBlockRetest, VWAPDeviationReversion.
- Dynamic conviction threshold & plugin win‑rate weighting.
- Adaptive sizing: risk % equity, notional cap frac, fallback min size (elimină `size<1` skips).
- Equity integrity: ghost component diagnostic, hard halt sub `balance_stop_threshold` (default 10) – fără „restore cash”.
- Skip reason tracking (e.g. `no-signals`, `equity_floor`, `exposure_cap`, `fundamentals_conflict`, `risk_dist_dynamic`).
- Partial + runner brackets (scaling) cu breakeven și trailing etajat.
- Exposure cap global (`exposure_cap_frac`).
- ATR + price-frac risk distance caps.

## 3. Repository Layout
- `framework/ensemble_strategy.py` – nucleu agregare + execuție.
- `framework/*_plugin.py` – plugin-uri de semnal (independente, ușor de adăugat / exclus).
- `scripts/run_equities_ensemble.py` – loader date + runner backtest (interval dinamic via CLI / env).
- `data/` – CSV-uri hourly sau daily fallback (yfinance). Se descarcă automat dacă lipsesc.
- `requirements.txt` – dependențe (Backtrader, yfinance, etc.).

## 4. Installation & Setup
RO: Instalează dependențele, apoi rulează backtestul. Recomandat într-un virtual environment.
EN: Install dependencies first, then run a backtest. A virtual environment is recommended.

```powershell
pip install -r requirements.txt
python .\scripts\run_equities_ensemble.py 2023 2023-01-02 2023-01-10
```

Optional (venv example):
```powershell
python -m venv .venv
./.venv/Scripts/Activate.ps1
pip install -r requirements.txt
```
Optional date range via env:
```powershell
$env:BACKTEST_YEAR="2023"; $env:BACKTEST_START_DATE="2023-05-01"; $env:BACKTEST_END_DATE="2023-05-15"; python .\scripts\run_equities_ensemble.py
```

## 5. Config Highlights (Strategy Params)
| Param | Role |
|-------|------|
| `risk_per_trade`, `risk_per_trade_daily` | Cash risk fraction (hourly vs daily fallback). |
| `trade_notional_cap_frac` | Per-symbol notional cap vs initial equity. |
| `exposure_cap_frac` | Portofoliu – sumă notionale active vs equity. |
| `conviction_threshold` | Prag agregat scor intrare. |
| `require_min_plugins` | Nr. minim plugin-uri contributoare (relaxabil dacă scor foarte puternic). |
| `balance_stop_threshold` | Halt complet când equity sau cash sub prag. |
| `equity_floor_frac` | Nu deschide poziții dacă equity sub fracția inițială. |
| `trail_levels`, `trail_offsets` | Etaje trailing multi-stage. |

## 6. Running Backtests
CLI format: `python scripts/run_equities_ensemble.py YEAR [START_DATE] [END_DATE]` (YYYY-MM-DD). Dacă fișierele pentru anul cerut lipsesc sunt descărcate (hourly; fallback la daily pentru istorice > ~730 zile).

## 7. Skip Reasons & Diagnostics
Strategia loghează motive agregate pe zi: `no-signals`, `size<=0`, `size<1`, `equity_floor`, `exposure_cap`, `fundamentals_conflict`, `risk_dist_dynamic`, `data_anomaly`, `halted`, etc. Instrumentație `[EQUITY-DIAG]` raportează value, cash, sumă contribuție poziții și ghost (diferența – trebuie să rămână ≈0). Acest layer facilitează forensics și evită interpretări greșite ale equity curve.

## 8. Current State (Experiments Jan 2023 Slice)
- Equity stabil (5000 inițial) fără discrepanțe ghost.
- `size<1` skip eliminat prin fallback adaptiv.
- 0 tranzacții în fereastra scurtă testată → densitate redusă semnale + filtre orare; patch ulterior: trecere la market brackets pentru creșterea fill-urilor.
- Următoare acțiuni: warmup guards plugin, extindere ferestre US core, diagnostic notificări order/trade, tuning EV.

## 9. Extending
Adaugă un plugin nou: creează fișier în `framework/` care implementează metoda `generate(ctx)` și returnează listă de `Signal`. Include-l în lista `plugins` din runner. Win-rate tracking începe odată cu închiderea tranzacțiilor atribuite.

## 10. Limitations & Next Steps
- Fill reliability încă în lucru (market vs limit, latență intrare bar).  
- Lipsă warmup checks explicite în unele plugin-uri (pot produce erori silențioase early).  
- Fereastră orară poate subestima oportunități (ajustare dinamică necesară).  
- Lipsesc metri factori suplimentari: Sharpe, Sortino, Drawdown detaliat multi-horizon.  

Plan scurt: (1) Warmup guards, (2) richer order/trade notify logging, (3) dynamic conviction adaptat la volatilitate zilnică, (4) plug-in pruning pe KPI (winrate <30% + pnl negativ).  

## 11. Disclaimer
Nu reprezintă recomandare de investiții. Datele yfinance pot avea latențe/anomalii. Rezultatele “pure” (fără rescrieri de cash) pot include perioade fără tranzacții – asta indică densitatea reală a semnalelor, nu un bug.

## 12. Quick English Summary
Modular Backtrader ensemble: 9 signal plugins, adaptive sizing, strict risk & exposure caps, equity integrity (no synthetic restores), forensic skip reason logging. Jan 2023 slice shows stable equity but low signal density → next iterations focus on plugin warmup & execution fill improvements.

---
Pentru întrebări / colaborări: deschide un issue sau contactează autorul. Sugestii welcome.
