import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class MeanReversionPlugin(StrategyPlugin):
    """Generates contrarian signals when price deviates strongly from its rolling mean.

    Logic:
      - Compute rolling SMA and StdDev on 1H data.
      - z = (close - sma) / std.
      - If z <= -z_enter -> long (expect reversion up).
      - If z >= z_enter -> short (expect reversion down).
      - Avoid signals if std extremely low (volatility filter).
      - Conviction scales with |z| up to z_cap.
    """
    def __init__(self, period: int = 48, z_enter: float = 2.0, z_exit: float = 0.5, z_cap: float = 3.0, min_std: float = 1e-5):
        super().__init__()
        self.period = period
        self.z_enter = z_enter
        self.z_exit = z_exit
        self.z_cap = z_cap
        self.min_std = min_std
        self.sma_map = {}
        self.std_map = {}
        self.last_direction = {}  # Track active bias per symbol (+1/-1/0)

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            # Lazy indicator creation
            if symbol not in self.sma_map:
                self.sma_map[symbol] = bt.indicators.SimpleMovingAverage(h1.close, period=self.period)
                self.std_map[symbol] = bt.indicators.StandardDeviation(h1.close, period=self.period)
            sma = self.sma_map[symbol][0]
            std = self.std_map[symbol][0]
            if std < self.min_std:
                continue  # skip meaningless low vol periods
            close = h1.close[0]
            z = (close - sma) / std
            direction = 0
            reason = None
            prev_bias = self.last_direction.get(symbol, 0)
            # Entry conditions
            if z <= -self.z_enter and prev_bias != 1:
                direction = 1
                reason = 'mr-long-enter'
                self.last_direction[symbol] = 1
            elif z >= self.z_enter and prev_bias != -1:
                direction = -1
                reason = 'mr-short-enter'
                self.last_direction[symbol] = -1
            # Exit bias reset (not an order, just allow opposite future signal)
            elif abs(z) <= self.z_exit and prev_bias != 0:
                # neutralize bias to permit new entries later
                self.last_direction[symbol] = 0
            if direction != 0:
                conviction = min(1.0, abs(z) / self.z_cap)
                signals.append(Signal(symbol=symbol, direction=direction, conviction=self._bounded(conviction), reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
