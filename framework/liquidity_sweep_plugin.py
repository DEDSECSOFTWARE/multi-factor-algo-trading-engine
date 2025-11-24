import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class LiquiditySweepPlugin(StrategyPlugin):
    """Detects sweeps of previous day's high/low followed by rejection.
    - Track previous day high/low using 1H data.
    - If current hour's wick breaches prev_day_high and closes back below it -> short (failed breakout) OR long reversal? We'll choose reversal long after sweeping low and closing back above low; and short after sweeping high and closing back below.
    - Conviction scales with size of rejection (distance from breached level to close) relative to daily range.
    """
    def __init__(self, min_range=1e-4):
        super().__init__()
        # Minimum previous day range threshold to evaluate sweeps; fixes missing attribute error
        self.min_range = min_range
        self.prev_day_high = {}
        self.prev_day_low = {}
        self.current_day = {}
        self.day_high = {}
        self.day_low = {}

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            dtobj = h1.datetime.datetime(0)
            day = dtobj.date()
            prev_day = self.current_day.get(symbol)
            if prev_day is None:
                self.current_day[symbol] = day
                self.day_high[symbol] = h1.high[0]
                self.day_low[symbol] = h1.low[0]
                continue
            if day != prev_day:
                # rollover
                self.prev_day_high[symbol] = self.day_high.get(symbol, h1.high[0])
                self.prev_day_low[symbol] = self.day_low.get(symbol, h1.low[0])
                self.current_day[symbol] = day
                self.day_high[symbol] = h1.high[0]
                self.day_low[symbol] = h1.low[0]
            else:
                self.day_high[symbol] = max(self.day_high.get(symbol, h1.high[0]), h1.high[0])
                self.day_low[symbol] = min(self.day_low.get(symbol, h1.low[0]), h1.low[0])
            if symbol not in self.prev_day_high or symbol not in self.prev_day_low:
                continue
            pdh = self.prev_day_high[symbol]
            pdl = self.prev_day_low[symbol]
            rng = pdh - pdl
            if rng < self.min_range:
                continue
            high = h1.high[0]
            low = h1.low[0]
            close = h1.close[0]
            direction = 0
            reason = None
            # Sweep high then rejection (close back below high) => short
            if high > pdh and close < pdh:
                direction = -1
                rejection = pdh - close
                reason = 'liquidity-sweep-high'
            # Sweep low then rejection (close back above low) => long
            elif low < pdl and close > pdl:
                direction = 1
                rejection = close - pdl
                reason = 'liquidity-sweep-low'
            else:
                continue
            conviction = min(1.0, rejection / (rng + 1e-9))
            signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
