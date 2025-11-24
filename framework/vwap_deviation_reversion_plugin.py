import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal
from collections import defaultdict

class VWAPDeviationReversionPlugin(StrategyPlugin):
    """Mean reversion toward session VWAP when price deviates excessively.

    Logic:
      - Maintain intraday VWAP per symbol (reset daily).
      - Compute rolling stdev of price over lookback to gauge typical volatility.
      - Long if price < VWAP - dev_mult*stdev with decreasing downside range vs prior bar.
      - Short symmetric condition.
      - Conviction scales with normalized deviation and volatility quality.
    """
    def __init__(self, lookback=20, dev_mult=1.5, min_stdev=1e-6):
        super().__init__()
        self.lookback = lookback
        self.dev_mult = dev_mult
        self.min_stdev = min_stdev
        self.session_day = {}
        self.cum_pv = defaultdict(float)
        self.cum_vol = defaultdict(float)
        self.prices = defaultdict(list)
        self.prev_range = {}

    def _reset_session(self, symbol):
        self.cum_pv[symbol] = 0.0
        self.cum_vol[symbol] = 0.0
        self.prices[symbol] = []

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            dtobj = h1.datetime.datetime(0)
            day = dtobj.date()
            if self.session_day.get(symbol) != day:
                self.session_day[symbol] = day
                self._reset_session(symbol)
            close = h1.close[0]
            vol = h1.volume[0] if hasattr(h1, 'volume') else 1.0
            self.cum_pv[symbol] += close * vol
            self.cum_vol[symbol] += vol
            if self.cum_vol[symbol] <= 0:
                continue
            vwap = self.cum_pv[symbol] / self.cum_vol[symbol]
            prices_list = self.prices[symbol]
            prices_list.append(close)
            if len(prices_list) > self.lookback:
                del prices_list[0]
            if len(prices_list) < self.lookback:
                continue
            # stdev
            mean_p = sum(prices_list) / len(prices_list)
            variance = sum((p - mean_p)**2 for p in prices_list) / len(prices_list)
            stdev = variance**0.5
            if stdev < self.min_stdev:
                continue
            deviation = close - vwap
            prev_r = self.prev_range.get(symbol, stdev)
            current_range = h1.high[0] - h1.low[0]
            # condition
            direction = 0
            reason = None
            if deviation < -self.dev_mult * stdev and current_range <= prev_r:  # oversold and shrinking range
                direction = 1
                reason = 'vwap-dev-long'
            elif deviation > self.dev_mult * stdev and current_range <= prev_r:
                direction = -1
                reason = 'vwap-dev-short'
            self.prev_range[symbol] = current_range
            if direction != 0:
                norm_dev = min(3.0, abs(deviation) / (stdev + 1e-9)) / 3.0
                range_quality = 1.0 - min(1.0, current_range / (prev_r + 1e-9))
                conviction = self._bounded(0.6 * norm_dev + 0.4 * range_quality)
                signals.append(Signal(symbol=symbol, direction=direction, conviction=conviction, reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
