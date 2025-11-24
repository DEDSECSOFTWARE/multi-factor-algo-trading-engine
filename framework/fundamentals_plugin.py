import json, os, random, datetime as dt
from typing import List, Dict
from .base_plugin import StrategyPlugin, Signal

DATA_CACHE = 'fundamentals_cache.json'

class FundamentalsPlugin(StrategyPlugin):
    """Generates slower-frequency fundamental signals.

    Improvements:
        - Optionally emit only once per day per symbol to avoid flooding ensemble with repeated identical signals.
        - Exposes latest_composite for other components.
    """
    def __init__(self, upper_threshold=0.6, lower_threshold=0.4,
                 w_growth=0.40, w_quality=0.40, w_leverage=0.10, w_revision=0.10,
                 daily_signal_only=True):
        super().__init__()
        self.upper = upper_threshold
        self.lower = lower_threshold
        self.w_growth = w_growth
        self.w_quality = w_quality
        self.w_leverage = w_leverage
        self.w_revision = w_revision
        self.last_refresh_day: Dict[str, dt.date] = {}
        self.last_signal_day: Dict[str, dt.date] = {}
        self.fundamentals: Dict[str, Dict] = {}
        self.latest_composite: Dict[str, float] = {}
        self.adaptive_leverage_scale = 1.0  # could adjust downward if leverage penalty harms performance
        self.daily_signal_only = daily_signal_only

    def _cache_path(self, base_dir):
        return os.path.join(base_dir, DATA_CACHE)

    def _load_or_create_cache(self, symbols: List[str], base_dir: str):
        path = self._cache_path(base_dir)
        if os.path.exists(path):
            try:
                with open(path,'r') as f:
                    data = json.load(f)
                # minimal validation
                if all(s in data for s in symbols):
                    return data
            except Exception:
                pass
        data = self._generate_synthetic_fundamentals(symbols)
        os.makedirs(base_dir, exist_ok=True)
        with open(path,'w') as f:
            json.dump(data,f,indent=2)
        return data

    def _generate_synthetic_fundamentals(self, symbols: List[str]):
        out = {}
        for s in symbols:
            rnd = random.Random(hash(s) % (2**32 - 1))
            rev_yoy = rnd.uniform(-0.15, 0.40)
            eps_yoy = rnd.uniform(-0.20, 0.50)
            roic = rnd.uniform(0.02, 0.25)
            gross_margin = rnd.uniform(0.20, 0.85)
            debt_ebitda = rnd.uniform(0.0, 4.0)
            revision_score = rnd.uniform(-0.5, 0.5)  # analyst revisions synthetic
            out[s] = dict(
                rev_yoy=rev_yoy,
                eps_yoy=eps_yoy,
                roic=roic,
                gross_margin=gross_margin,
                debt_ebitda=debt_ebitda,
                revision_score=revision_score,
            )
        return out

    def _compute_composite(self, f: Dict) -> float:
        growth = (f['rev_yoy'] + f['eps_yoy']) / 2.0
        quality = (f['roic'] + f['gross_margin']) / 2.0
        leverage_penalty = (f['debt_ebitda'] / 5.0) * self.adaptive_leverage_scale
        revision = f['revision_score']
        raw = (
            self.w_growth * growth +
            self.w_quality * quality -
            self.w_leverage * leverage_penalty +
            self.w_revision * revision
        )
        # Sigmoid normalization centered near 0.25 raw with slope k
        k = 3.0
        center = 0.25
        norm = 1.0 / (1.0 + pow(2.718281828, -k * (raw - center)))  # logistic
        return max(0.0, min(1.0, norm))

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        symbols = list(ctx['data_map'].keys())
        base_dir = os.path.join(os.path.dirname(__file__), '..', 'data')
        # Lazy load cache once
        if not self.fundamentals:
            self.fundamentals = self._load_or_create_cache(symbols, base_dir)
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            dtobj = h1.datetime.datetime(0)
            day = dtobj.date()
            if self.last_refresh_day.get(symbol) != day:
                # refresh daily: optionally regenerate revision_score randomness
                self.fundamentals[symbol]['revision_score'] += random.uniform(-0.05,0.05)
                self.fundamentals[symbol]['revision_score'] = max(-0.6, min(0.6, self.fundamentals[symbol]['revision_score']))
                self.last_refresh_day[symbol] = day
            f = self.fundamentals.get(symbol)
            if not f:
                continue
            composite = self._compute_composite(f)
            self.latest_composite[symbol] = composite
            direction = 0
            reason = None
            if composite >= self.upper:
                direction = 1
                reason = 'fundamentals-long'
            elif composite <= self.lower:
                direction = -1
                reason = 'fundamentals-short'
            # Emit only once per day if flag enabled
            if self.daily_signal_only and self.last_signal_day.get(symbol) == day:
                direction = 0
            if direction != 0:
                # Conviction scaled around mid 0.5
                mid = 0.5
                dist = abs(composite - mid) / 0.5
                conviction = max(0.3, min(1.0, dist))  # floor to ensure influence
                signals.append(Signal(symbol=symbol, direction=direction, conviction=conviction,
                                      reason=reason, timeframe='1H', plugin_name=self.name))
                self.last_signal_day[symbol] = day
        return signals
