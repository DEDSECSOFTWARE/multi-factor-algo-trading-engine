import os
import sys
import csv
import random
import math
import datetime as dt
import backtrader as bt

# DEPRECATED runner: superseded by 'scripts/run_equities_ensemble.py'.
# Prevent accidental execution.
raise RuntimeError("Deprecated script 'run_backtest.py'. Use run_equities_ensemble.py instead.")

# Ensure project root is on sys.path so 'strategies' can be imported when running as a script
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    from strategies.fib_intraday_multi import FibIntradayMulti
except ModuleNotFoundError as e:
    print("Import error:", e)
    print("Hint: Run the script from the project root: 'python .\\scripts\\run_backtest.py' or ensure '__init__.py' exists in 'strategies'.")
    raise

DATA_DIR = os.path.join(os.path.dirname(__file__), '..', 'data')
PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD"]

START_CASH = 5000.0
START_DATE = dt.datetime(2025, 1, 1)
END_DATE = dt.datetime(2025, 12, 31, 23, 0, 0)


def regenerate_pair(path, seed_price):
    random.seed(hash(path) % (2**32 - 1))
    price = seed_price
    rows = [("datetime", "open", "high", "low", "close", "volume")]
    current = START_DATE
    while current <= END_DATE:
        drift = random.uniform(-0.0012, 0.0012)  # higher volatility
        o = price
        c = max(0.3, o + drift)
        spread = random.uniform(0.0004, 0.0016)
        high = max(o, c) + spread * random.uniform(0.4, 0.8)
        low = min(o, c) - spread * random.uniform(0.4, 0.8)
        volume = random.randint(1500, 6000)
        rows.append((current.strftime('%Y-%m-%d %H:%M:%S'), f"{o:.5f}", f"{high:.5f}", f"{low:.5f}", f"{c:.5f}", str(volume)))
        price = c
        current += dt.timedelta(hours=1)
    with open(path, 'w', newline='') as f:
        csv.writer(f).writerows(rows)


def run():
    # Force regeneration for each pair
    os.makedirs(DATA_DIR, exist_ok=True)
    seed_prices = {
        "EURUSD": 1.1000,
        "GBPUSD": 1.2500,
        "USDJPY": 150.00,
        "AUDUSD": 0.6500,
        "USDCAD": 1.3500,
        "USDCHF": 0.9000,
        "NZDUSD": 0.6000,
    }
    paths = {}
    for pair in PAIRS:
        fpath = os.path.join(DATA_DIR, f"{pair.lower()}_hourly_2025.csv")
        regenerate_pair(fpath, seed_prices[pair])
        paths[pair] = fpath

    cerebro = bt.Cerebro()
    cerebro.broker.setcash(START_CASH)

    for pair, fpath in paths.items():
        data = bt.feeds.GenericCSVData(
            dataname=fpath,
            dtformat='%Y-%m-%d %H:%M:%S',
            timeframe=bt.TimeFrame.Minutes,
            compression=60,
            openinterest=-1,
            datetime=0,
            open=1,
            high=2,
            low=3,
            close=4,
            volume=5,
            header=True,
            name=pair,
        )
        cerebro.adddata(data)
        # Resample to 4H for signal timeframe (F)
        cerebro.resampledata(data, timeframe=bt.TimeFrame.Minutes, compression=240, name=pair)

    cerebro.addstrategy(FibIntradayMulti, debug=False, risk_per_trade=0.10, max_trades_per_day=6,
                        conventional_long_exits=True, enable_shorts=True, use_prev_day_range=True, use_4h_signal=True)

    # (G) Commission & slippage approximation
    cerebro.broker.setcommission(commission=0.0002)  # 0.02%
    cerebro.broker.set_slippage_perc(perc=0.00005)

    # Add analyzers for more detailed stats
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='ta')
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='dd')

    # Run
    results = cerebro.run()
    strat = results[0]
    print(f"Final Portfolio Value: {cerebro.broker.getvalue():.2f}")
    # Analyzer outputs
    if hasattr(strat, 'analyzers'):
        try:
            ta = strat.analyzers.ta.get_analysis()
            dd = strat.analyzers.dd.get_analysis()
            print("\nTrade Analyzer Summary:")
            for k, v in ta.items():
                print(f"  {k}: {v}")
            print("\nDrawDown:")
            for k, v in dd.items():
                print(f"  {k}: {v}")
        except Exception as e:
            print("Analyzer retrieval failed:", e)


if __name__ == '__main__':
    run()
