import backtrader as bt
from typing import List
from .base_plugin import StrategyPlugin, Signal

class OrderBlockRetestPlugin(StrategyPlugin):
    """Identify displacement (impulse) candles and create an order block zone; signal on first clean retest.

    Simplified heuristic:
      - Impulse candle if true range >= impulse_mult * ATR and close near extremity (body_bias threshold).
      - Store block: for bullish impulse use candle low..open; bearish use candle high..open.
      - On subsequent bars, if price returns into block and prints small body (< small_body_frac * range) and rejects (close away from midpoint) -> entry in impulse direction.
      - Conviction combines impulse strength and retest cleanliness.
    """
    def __init__(self, atr_period=14, impulse_mult=1.5, body_bias=0.6, small_body_frac=0.3, max_blocks=3):
        super().__init__()
        self.atr_period = atr_period
        self.impulse_mult = impulse_mult
        self.body_bias = body_bias
        self.small_body_frac = small_body_frac
        self.max_blocks = max_blocks
        self.atr_map = {}
        self.blocks = {}  # symbol -> list of dicts {direction, low, high, strength}
        self.cooldown = {}  # symbol -> bars since last signal

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            if symbol not in self.atr_map:
                self.atr_map[symbol] = bt.indicators.ATR(h1, period=self.atr_period)
            atr = self.atr_map[symbol][0]
            if atr <= 0:
                continue
            self.blocks.setdefault(symbol, [])
            self.cooldown.setdefault(symbol, 0)
            high = h1.high[0]
            low = h1.low[0]
            open_ = h1.open[0]
            close = h1.close[0]
            tr = high - low
            # Detect impulse candle
            body_dir = 1 if close > open_ else -1
            body_size = abs(close - open_)
            if tr >= self.impulse_mult * atr and body_size >= self.body_bias * tr:
                # form block
                if body_dir == 1:
                    block_low, block_high = low, open_
                else:
                    block_low, block_high = open_, high
                strength = tr / atr
                self.blocks[symbol].insert(0, {'direction': body_dir, 'low': block_low, 'high': block_high, 'strength': strength})
                if len(self.blocks[symbol]) > self.max_blocks:
                    self.blocks[symbol] = self.blocks[symbol][:self.max_blocks]
            emitted = False
            # Skip if no blocks
            if not self.blocks[symbol]:
                self.cooldown[symbol] += 1
                continue
            # Evaluate retest against first (most recent) block
            block = self.blocks[symbol][0]
            direction = block['direction']
            if self.cooldown[symbol] < 2:  # minimal cooldown after signal
                self.cooldown[symbol] += 1
                continue
            # Price inside block?
            if low <= block['high'] and high >= block['low'] and block['low'] <= close <= block['high']:
                # Small body retest
                if body_size <= self.small_body_frac * tr and tr > 0:
                    # rejection: close favoring impulse continuation side
                    if (direction == 1 and close > (block['low'] + block['high'])/2) or (direction == -1 and close < (block['low'] + block['high'])/2):
                        # Conviction: combine strength and body cleanliness
                        cleanliness = 1.0 - (body_size / (tr + 1e-9))
                        conviction = self._bounded(0.5 * min(1.0, block['strength']/self.impulse_mult) + 0.5 * cleanliness)
                        signals.append(Signal(symbol=symbol, direction=direction, conviction=conviction, reason='order-block-retest', timeframe='1H', plugin_name=self.name))
                        self.cooldown[symbol] = 0
                        emitted = True
            if not emitted:
                self.cooldown[symbol] += 1
        return signals
