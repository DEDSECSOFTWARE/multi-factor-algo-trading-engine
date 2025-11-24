import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class VolatilitySqueezePlugin(StrategyPlugin):
    """Detect low volatility (Bollinger Band squeeze) and issue breakout signals.
    Logic:
      - Use 1H data: Bollinger Bands (period, devfactor).
      - Compute band_width = (upper - lower) / mid.
      - Maintain rolling percentile of width (simple min/max scaling over lookback).
      - If width < squeeze_threshold (e.g., low quantile) and price breaks above prior hour high -> long.
        Similarly for downside breakout -> short.
      - Conviction grows with (squeeze_threshold - width) and breakout magnitude.
    """
    def __init__(self, period=20, devfactor=2.0, squeeze_threshold=0.003, lookback=100):
        super().__init__()
        self.period = period
        self.devfactor = devfactor
        self.squeeze_threshold = squeeze_threshold
        self.lookback = lookback
        self.bb_map = {}
        self.width_history = {}
        self.prev_high = {}
        self.prev_low = {}
        self.prev_dt = {}

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            if symbol not in self.bb_map:
                self.bb_map[symbol] = bt.indicators.BollingerBands(h1.close, period=self.period, devfactor=self.devfactor)
                self.width_history[symbol] = []
            bb = self.bb_map[symbol]
            upper = bb.top[0]
            lower = bb.bot[0]
            mid = bb.mid[0]
            if mid == 0:
                continue
            width = (upper - lower) / mid
            hist = self.width_history[symbol]
            hist.append(width)
            if len(hist) > self.lookback:
                del hist[0]
            dtobj = h1.datetime.datetime(0)
            # Track previous hour high/low for breakout reference
            prev_dt = self.prev_dt.get(symbol)
            if prev_dt != dtobj:
                if len(h1) > 1:
                    self.prev_high[symbol] = h1.high[-1]
                    self.prev_low[symbol] = h1.low[-1]
                else:
                    self.prev_high[symbol] = h1.high[0]
                    self.prev_low[symbol] = h1.low[0]
                self.prev_dt[symbol] = dtobj
            ph = self.prev_high.get(symbol, h1.high[0])
            pl = self.prev_low.get(symbol, h1.low[0])
            close = h1.close[0]
            direction = 0
            reason = None
            if width < self.squeeze_threshold:
                # Breakout conditions
                if close > ph:
                    direction = 1
                    reason = 'squeeze-up-break'
                elif close < pl:
                    direction = -1
                    reason = 'squeeze-down-break'
            if direction != 0:
                # Conviction: how deep is squeeze * breakout magnitude
                squeeze_intensity = max(0.0, (self.squeeze_threshold - width) / self.squeeze_threshold)
                breakout_mag = abs(close - (ph if direction == 1 else pl)) / (mid + 1e-9)
                conviction = min(1.0, squeeze_intensity + breakout_mag)
                signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
