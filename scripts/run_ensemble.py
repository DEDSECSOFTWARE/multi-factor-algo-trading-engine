import os, sys, csv, random, datetime as dt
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

DATA_DIR = os.path.join(PROJECT_ROOT, 'data')
PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD"]
START_CASH = 5000.0
START_DATE = dt.datetime(2024, 1, 1)
END_DATE = dt.datetime(2024, 12, 31, 23, 0, 0)

seed_prices = {
    "EURUSD": 1.1000,
    "GBPUSD": 1.2500,
    "USDJPY": 150.00,
    "AUDUSD": 0.6500,
    "USDCAD": 1.3500,
    "USDCHF": 0.9000,
    "NZDUSD": 0.6000,
}

def regenerate(path, seed):
    random.seed(hash(path) % (2**32 - 1))
    price = seed
    rows = [("datetime","open","high","low","close","volume")]
    cur = START_DATE
    while cur <= END_DATE:
        drift = random.uniform(-0.0010, 0.0010)
        o = price
        c = max(0.3, o + drift)
        spread = random.uniform(0.0003, 0.0012)
        high = max(o,c) + spread * random.uniform(0.4,0.8)
        low = min(o,c) - spread * random.uniform(0.4,0.8)
        vol = random.randint(1000,5000)
        rows.append((cur.strftime('%Y-%m-%d %H:%M:%S'), f"{o:.5f}", f"{high:.5f}", f"{low:.5f}", f"{c:.5f}", str(vol)))
        price = c
        cur += dt.timedelta(hours=1)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(path,'w',newline='') as f:
        csv.writer(f).writerows(rows)


def run():
    paths = {}
    for pair in PAIRS:
        fpath = os.path.join(DATA_DIR, f"{pair.lower()}_hourly_2024.csv")
        regenerate(fpath, seed_prices[pair])
        paths[pair] = fpath
    cerebro = bt.Cerebro()
    cerebro.broker.setcash(START_CASH)

    for pair, fpath in paths.items():
        # Name feeds with explicit timeframe suffix so EnsembleStrategy can map them
        data_h1 = bt.feeds.GenericCSVData(
            dataname=fpath,
            dtformat='%Y-%m-%d %H:%M:%S',
            timeframe=bt.TimeFrame.Minutes,
            compression=60,
            openinterest=-1,
            datetime=0, open=1, high=2, low=3, close=4, volume=5,
            header=True,
            name=f"{pair}_1H",
        )
        cerebro.adddata(data_h1)
        # Resample to 4H and suffix name for mapping
        cerebro.resampledata(data_h1, timeframe=bt.TimeFrame.Minutes, compression=240, name=f"{pair}_4H")

    plugins = [FibPlugin(), TrendBreakoutPlugin(), MeanReversionPlugin(), VolatilitySqueezePlugin(), LiquiditySweepPlugin()]
    cerebro.addstrategy(EnsembleStrategy, plugins=plugins, debug=False)
    cerebro.broker.setcommission(commission=0.0002)
    cerebro.broker.set_slippage_perc(perc=0.00005)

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
