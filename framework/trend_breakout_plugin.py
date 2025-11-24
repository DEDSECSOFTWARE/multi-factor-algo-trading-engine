import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class TrendBreakoutPlugin(StrategyPlugin):
    def __init__(self, sma_period=20):
        super().__init__()
        self.sma_period = sma_period
        self.sma_map = {}
        self.prev_high4h = {}
        self.prev_low4h = {}
        self.prev_dt4h = {}

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            f4 = feeds.get('4H')
            if f4 is None:
                continue
            # create SMA lazily
            if symbol not in self.sma_map:
                self.sma_map[symbol] = bt.indicators.SimpleMovingAverage(f4.close, period=self.sma_period)
            sma = self.sma_map[symbol][0]
            dtobj = f4.datetime.datetime(0)
            prev_dt = self.prev_dt4h.get(symbol)
            # track previous 4H high/low
            if prev_dt != dtobj:
                # new bar
                self.prev_high4h[symbol] = f4.high[-1] if len(f4) > 1 else f4.high[0]
                self.prev_low4h[symbol] = f4.low[-1] if len(f4) > 1 else f4.low[0]
                self.prev_dt4h[symbol] = dtobj
            prev_high = self.prev_high4h.get(symbol, f4.high[0])
            prev_low = self.prev_low4h.get(symbol, f4.low[0])
            close = f4.close[0]
            direction = 0
            reason = None
            if close > prev_high and close > sma:
                direction = 1
                reason = 'trend-breakout-long'
            elif close < prev_low and close < sma:
                direction = -1
                reason = 'trend-breakout-short'
            if direction != 0:
                range_span = max(1e-9, prev_high - prev_low)
                conviction = min(1.0, abs(close - sma) / range_span)
                signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='4H', plugin_name=self.name))
        return signals
