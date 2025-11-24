import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class FibPlugin(StrategyPlugin):
    def __init__(self, fib_lower=0.62, fib_upper=0.70):
        super().__init__()
        self.fib_lower = fib_lower
        self.fib_upper = fib_upper
        self.prev_p = {}
        self.prev_day_high = {}
        self.prev_day_low = {}
        self.current_day = {}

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
                self.prev_day_high[symbol] = h1.high[0]
                self.prev_day_low[symbol] = h1.low[0]
                continue
            if day != prev_day:
                self.prev_day_high[symbol] = getattr(self, 'day_high_'+symbol, h1.high[0])
                self.prev_day_low[symbol] = getattr(self, 'day_low_'+symbol, h1.low[0])
                self.current_day[symbol] = day
                setattr(self, 'day_high_'+symbol, h1.high[0])
                setattr(self, 'day_low_'+symbol, h1.low[0])
                self.prev_p[symbol] = None
            else:
                setattr(self, 'day_high_'+symbol, max(getattr(self, 'day_high_'+symbol, h1.high[0]), h1.high[0]))
                setattr(self, 'day_low_'+symbol, min(getattr(self, 'day_low_'+symbol, h1.low[0]), h1.low[0]))
            if symbol not in self.prev_day_high or symbol not in self.prev_day_low:
                continue
            dhigh = self.prev_day_high[symbol]
            dlow = self.prev_day_low[symbol]
            rng = dhigh - dlow
            if rng <= 0:
                continue
            close = h1.close[0]
            p = (close - dlow) / rng
            prev = self.prev_p.get(symbol)
            reason = None
            direction = 0
            if self.fib_lower <= p <= self.fib_upper:
                if prev is None or not (self.fib_lower <= prev <= self.fib_upper):
                    direction = 1 if p < 0.5 else 1
                    reason = 'fib-band-entry'
                elif prev < self.fib_lower:
                    direction = 1
                    reason = 'fib-break-up'
            elif p < self.fib_lower and prev is not None and prev > self.fib_upper:
                direction = -1
                reason = 'fib-break-down'
            self.prev_p[symbol] = p
            if direction != 0 and reason:
                conviction = 1.0 - abs((p - (self.fib_lower + self.fib_upper)/2)) / ((self.fib_upper - self.fib_lower)/2 + 1e-9)
                signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='1H', plugin_name=self.name))
        if ctx.get('debug'):
            print(f"[PLUGIN:FibPlugin] {ctx['datetime']} generated {len(signals)} signals: {[f'{s.symbol}:{s.direction}:{s.conviction:.2f}' for s in signals]}")
        return signals
