import os, sys, csv, datetime as dt
import subprocess
import importlib
import backtrader as bt

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from framework.ensemble_strategy import EnsembleStrategy
from framework.fib_plugin import FibPlugin
from framework.trend_breakout_plugin import TrendBreakoutPlugin
from framework.mean_reversion_plugin import MeanReversionPlugin
from framework.volatility_squeeze_plugin import VolatilitySqueezePlugin
from framework.liquidity_sweep_plugin import LiquiditySweepPlugin
from framework.opening_range_plugin import OpeningRangeBreakoutPlugin
from framework.order_block_retest_plugin import OrderBlockRetestPlugin
from framework.vwap_deviation_reversion_plugin import VWAPDeviationReversionPlugin
from framework.fundamentals_plugin import FundamentalsPlugin
from framework.news_sentiment_plugin import NewsSentimentPlugin


DATA_DIR = os.path.join(PROJECT_ROOT, 'data')

# Expanded US large-cap tickers (60 total)
TICKERS = [
    "AAPL", "MSFT", "AMZN", "GOOGL", "META", "NVDA", "TSLA", "JPM", "BAC", "XOM",
    "UNH", "V", "LLY", "HD", "MA", "PG", "AVGO", "COST", "MRK", "ABBV",
    "PEP", "ADBE", "CVX", "WMT", "KO", "ACN", "CSCO", "MCD", "DHR", "LIN",
    "NFLX", "TMO", "ABT", "DIS", "CRM", "NKE", "TXN", "VZ", "NEE", "WFC",
    "BMY", "PM", "INTC", "MDT", "AMGN", "HON", "UNP", "QCOM", "LOW", "IBM",
    "SBUX", "RTX", "GS", "CAT", "BLK", "GE", "AMAT", "DE", "LMT", "SPGI"
]
# Optional subset override via BACKTEST_TICKERS env (comma-separated list)
env_subset = os.environ.get("BACKTEST_TICKERS")
if env_subset:
    parsed = [t.strip().upper() for t in env_subset.split(',') if t.strip()]
    if parsed:
        TICKERS = parsed
START_CASH = 5000.0
import pytz
UTC = pytz.UTC

# Allow dynamic YEAR selection via CLI arg or environment variable BACKTEST_YEAR; default to 2020 per user request
def _resolve_year():
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        return int(sys.argv[1])
    env_year = os.environ.get("BACKTEST_YEAR")
    if env_year and env_year.isdigit():
        return int(env_year)
    return 2020

YEAR = _resolve_year()

# Optional CLI / env date range overrides for focused anomaly investigation
# Usage examples:
#   python run_equities_ensemble.py 2023 2023-09-07 2023-09-12
# or set BACKTEST_START_DATE / BACKTEST_END_DATE env vars (YYYY-MM-DD)
def _parse_date(s: str):
    try:
        return dt.datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=UTC)
    except Exception:
        return None

start_override = None
end_override = None
if len(sys.argv) >= 3:
    start_override = _parse_date(sys.argv[2])
if len(sys.argv) >= 4:
    end_override = _parse_date(sys.argv[3])
env_start = os.environ.get('BACKTEST_START_DATE')
env_end = os.environ.get('BACKTEST_END_DATE')
if not start_override and env_start:
    start_override = _parse_date(env_start)
if not end_override and env_end:
    end_override = _parse_date(env_end)

START_DATE = start_override or dt.datetime(YEAR, 1, 1, tzinfo=UTC)
END_DATE = end_override or dt.datetime(YEAR, 12, 31, 23, 0, 0, tzinfo=UTC)
print(f"[DATE-RANGE] YEAR={YEAR} START={START_DATE} END={END_DATE}")

# Ensure yfinance is installed
def ensure_yfinance():
    try:
        importlib.import_module('yfinance')
    except ImportError:
        print("yfinance not found, installing...")
        subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'yfinance'])

def download_to_csv(ticker, path, start, end):
    import yfinance as yf
    import pandas as pd
    import numpy as np
    # Attempt hourly first; if unavailable (older than 730 days) fallback to daily
    df = yf.download(ticker, start=start.strftime('%Y-%m-%d'), end=(end+dt.timedelta(days=1)).strftime('%Y-%m-%d'), interval='1h')
    if df.empty:
        print(f"[INFO] Hourly data unavailable for {ticker} {start.year}; falling back to daily interval.")
        df = yf.download(ticker, start=start.strftime('%Y-%m-%d'), end=(end+dt.timedelta(days=1)).strftime('%Y-%m-%d'), interval='1d')
        if df.empty:
            raise RuntimeError(f"No daily fallback data for {ticker} in {start} to {end}")
        fallback_daily = True
    else:
        fallback_daily = False
    # For hourly download, index name becomes 'Datetime'; for daily fallback it's 'Date'
    df = df.reset_index()
    time_col = 'Datetime' if 'Datetime' in df.columns else 'Date'
    # We want: datetime, open, high, low, close, volume
    rows = [("datetime","open","high","low","close","volume")]
    added = 0
    for _, r in df.iterrows():
        raw_dt = r[time_col]
        # Handle potential duplicate time_col labels returning a Series
        if isinstance(raw_dt, pd.Series):
            if not raw_dt.empty:
                raw_dt = raw_dt.iloc[0]
            else:
                continue
        elif isinstance(raw_dt, (list, tuple, np.ndarray)):
            if len(raw_dt) == 0:
                continue
            raw_dt = raw_dt[0]
        # Normalize to pandas Timestamp then UTC
        dtval = pd.to_datetime(raw_dt, errors='coerce')
        if dtval is None or pd.isna(dtval):
            continue
        if dtval.tzinfo is None:
            dtval = dtval.tz_localize(UTC)
        else:
            dtval = dtval.tz_convert(UTC)
        if dtval < start or dtval > end:
            continue
        if fallback_daily:
            dtval = dtval.replace(hour=16, minute=0, second=0)
        try:
            o = float(r['Open'])
            h = float(r['High'])
            l = float(r['Low'])
            c = float(r['Close'])
            v = int(float(r.get('Volume', 0)))
        except Exception:
            continue
        rows.append((dtval.strftime('%Y-%m-%d %H:%M:%S'), f"{o:.2f}", f"{h:.2f}", f"{l:.2f}", f"{c:.2f}", str(v)))
        added += 1
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(path,'w',newline='') as f:
        csv.writer(f).writerows(rows)
    if added == 0:
        print(f"[WARN] No rows written for {ticker} ({'daily fallback' if fallback_daily else 'hourly'})")
    else:
        print(f"[INFO] Wrote {added} rows for {ticker} ({'daily fallback' if fallback_daily else 'hourly'})")





def run():
    ensure_yfinance()
    paths = {}
    for ticker in TICKERS:
        fpath = os.path.join(DATA_DIR, f"{ticker.lower()}_hourly_equities_{YEAR}.csv")
        if not os.path.exists(fpath):
            print(f"Downloading {ticker}...")
            download_to_csv(ticker, fpath, START_DATE, END_DATE)
        else:
            print(f"Using cached data for {ticker}")
        # Validate CSV has data beyond header
        line_count = 0
        with open(fpath, 'r') as f:
            for _ in f:
                line_count += 1
        if line_count <= 1:
            print(f"[WARN] {ticker} CSV empty (only header). Attempting re-download...")
            download_to_csv(ticker, fpath, START_DATE, END_DATE)
            # recount
            line_count = sum(1 for _ in open(fpath, 'r'))
            if line_count <= 1:
                print(f"[ERROR] {ticker} still empty after re-download. Skipping symbol.")
                continue
        paths[ticker] = fpath
    cerebro = bt.Cerebro()
    cerebro.broker.setcash(START_CASH)

    for ticker, fpath in paths.items():
        # Add 1H feed with unique name
        data_1h = bt.feeds.GenericCSVData(
            dataname=fpath,
            dtformat='%Y-%m-%d %H:%M:%S',
            timeframe=bt.TimeFrame.Minutes,
            compression=60,
            openinterest=-1,
            datetime=0, open=1, high=2, low=3, close=4, volume=5,
            header=True,
            nullvalue=0.0,
            name=f"{ticker}_1H",
            fromdate=START_DATE,
            todate=END_DATE,
        )
        cerebro.adddata(data_1h)
        # Add 4H resampled feed with unique name
        data_4h = cerebro.resampledata(data_1h, timeframe=bt.TimeFrame.Minutes, compression=240, name=f"{ticker}_4H")

    # Post-load diagnostics
    print(f"\n=== Data Feed Diagnostics (YEAR={YEAR}) ===")
    for d in list(cerebro.datas):
        try:
            d_len = len(d)
            first_dt = d.datetime.datetime(0) if d_len > 0 else None
            last_dt = d.datetime.datetime(d_len-1) if d_len > 0 else None
            print(f"{d._name}: len={d_len} first={first_dt} last={last_dt}")
        except Exception as e:
            print(f"{d._name}: error {e}")

    plugins = [
        FundamentalsPlugin(),
        NewsSentimentPlugin(),
        FibPlugin(),
        MeanReversionPlugin(),
        VolatilitySqueezePlugin(),
        LiquiditySweepPlugin(),
        OpeningRangeBreakoutPlugin(),
        OrderBlockRetestPlugin(),
        VWAPDeviationReversionPlugin(),
    ]  # TrendBreakoutPlugin still excluded
    # Expanded trading window per request: 13:00–22:00 UTC (end exclusive => bars with hour 13..21). Max trades/day per symbol set to 40.
    cerebro.addstrategy(
        EnsembleStrategy,
        plugins=plugins,
        debug=True,  # Enable debug to print signal stats
        london_start_utc=13,
        london_end_utc=22,
        ny_start_utc=13,
        ny_end_utc=22,
        max_trades_per_day=3,  # per symbol cap aligned with quota
        conviction_threshold=0.3,  # Lowered for easier entry
        require_min_plugins=1,     # Allow single plugin to trigger
        target_trades_per_day=3,   # portfolio-level daily quota
        enforce_daily_quota=True,
        exclude_weekends=True,
    )

    cerebro.broker.setcommission(commission=0.0005)  # higher equity commission
    cerebro.broker.set_slippage_perc(perc=0.0002)

    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='ta')
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='dd')

    results = cerebro.run()
    strat = results[0]
    print(f"Final Portfolio Value: {cerebro.broker.getvalue():.2f}")
    try:
        ta = strat.analyzers.ta.get_analysis()
        dd = strat.analyzers.dd.get_analysis()
        print("\nTrade Analyzer Summary:")
        for k,v in ta.items():
            print(f"  {k}: {v}")
        print("\nDrawDown:")
        for k,v in dd.items():
            print(f"  {k}: {v}")
    except Exception as e:
        print("Analyzer retrieval failed", e)

if __name__ == '__main__':
    run()
