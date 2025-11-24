import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class OpeningRangeBreakoutPlugin(StrategyPlugin):
    """US equities opening range breakout plugin.
    Logic:
      - For each symbol, define opening range as first N bars of session (default 2 hours on 1H data -> first 2 bars).
      - After range established (once bar index >= N), if price breaks above opening high -> long signal; below opening low -> short signal.
      - Avoid repeat signals if already triggered that session.
      - Conviction scales with distance from breakout level relative to range size.
    Limitations: Using hourly data simplifies session logic; assumes UTC hours mapping (US market ~14:30-20:00 UTC). With hourly bars we approximate starting at 14:00 or 15:00 UTC depending on DST; here we treat 14 and 15 as opening window with compression=60.
    """
    def __init__(self, opening_bars=2):
        super().__init__()
        self.opening_bars = opening_bars
        self.session_day = {}
        self.session_index = {}
        self.open_high = {}
        self.open_low = {}
        self.triggered_long = {}
        self.triggered_short = {}

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            dtobj = h1.datetime.datetime(0)
            day = dtobj.date()
            current_hour = dtobj.hour
            # US market approx hours 14:30-20:00 UTC; using hour >=14 and <21
            in_session = 14 <= current_hour < 21
            prev_day = self.session_day.get(symbol)
            if prev_day != day:
                # reset at new day
                self.session_day[symbol] = day
                self.session_index[symbol] = 0
                self.open_high[symbol] = None
                self.open_low[symbol] = None
                self.triggered_long[symbol] = False
                self.triggered_short[symbol] = False
            if not in_session:
                continue
            idx = self.session_index.get(symbol, 0)
            high = h1.high[0]
            low = h1.low[0]
            close = h1.close[0]
            # Accumulate opening range
            if idx < self.opening_bars:
                if self.open_high[symbol] is None:
                    self.open_high[symbol] = high
                    self.open_low[symbol] = low
                else:
                    self.open_high[symbol] = max(self.open_high[symbol], high)
                    self.open_low[symbol] = min(self.open_low[symbol], low)
                self.session_index[symbol] = idx + 1
                continue
            # After opening range set
            rng = (self.open_high[symbol] - self.open_low[symbol]) if (self.open_high[symbol] is not None and self.open_low[symbol] is not None) else 0
            if rng <= 0:
                continue
            direction = 0
            reason = None
            if close > self.open_high[symbol] and not self.triggered_long[symbol]:
                direction = 1
                reason = 'open-range-breakout-long'
                self.triggered_long[symbol] = True
            elif close < self.open_low[symbol] and not self.triggered_short[symbol]:
                direction = -1
                reason = 'open-range-breakout-short'
                self.triggered_short[symbol] = True
            if direction != 0:
                distance = abs(close - (self.open_high[symbol] if direction == 1 else self.open_low[symbol]))
                conviction = min(1.0, distance / (rng + 1e-9))
                signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
