import json, os, random, datetime as dt
from typing import List, Dict
from .base_plugin import StrategyPlugin, Signal

NEWS_CACHE = 'news_sentiment_cache.json'

class NewsSentimentPlugin(StrategyPlugin):
    """Generates sentiment-based signals from synthetic news data.

    In production: replace synthetic generation with real API ingestion & NLP.
    Logic:
      - Maintain rolling window of headline sentiment per symbol.
      - Long if avg_sentiment > pos_threshold; Short if < neg_threshold.
      - Conviction scales with distance from threshold and headline count quality.
    """
    def __init__(self, window=12, pos_threshold=0.25, neg_threshold=-0.25):
        super().__init__()
        self.window = window
        self.pos_threshold = pos_threshold
        self.neg_threshold = neg_threshold
        self.headlines: Dict[str, List[Dict]] = {}
        self.last_hour: Dict[str, int] = {}

    def _cache_path(self, base_dir):
        return os.path.join(base_dir, NEWS_CACHE)

    def _load_or_create_cache(self, symbols: List[str], base_dir: str):
        path = self._cache_path(base_dir)
        if os.path.exists(path):
            try:
                with open(path,'r') as f:
                    data = json.load(f)
                if all(s in data for s in symbols):
                    return data
            except Exception:
                pass
        data = {}
        for s in symbols:
            data[s] = []
        os.makedirs(base_dir, exist_ok=True)
        with open(path,'w') as f:
            json.dump(data,f)
        return data

    def _append_synthetic_headlines(self, symbol: str, dtobj: dt.datetime):
        # generate 0-2 synthetic headlines with random sentiment
        count = random.randint(0,2)
        for _ in range(count):
            sentiment = random.uniform(-0.6,0.6)
            self.headlines[symbol].append({'ts': dtobj.isoformat(), 'sentiment': sentiment})
        # prune
        if len(self.headlines[symbol]) > 200:
            self.headlines[symbol] = self.headlines[symbol][-200:]

    def generate(self, ctx) -> List[Signal]:
        signals: List[Signal] = []
        symbols = list(ctx['data_map'].keys())
        base_dir = os.path.join(os.path.dirname(__file__), '..', 'data')
        if not self.headlines:
            self.headlines = self._load_or_create_cache(symbols, base_dir)
        for symbol, feeds in ctx['data_map'].items():
            h1 = feeds.get('1H')
            if h1 is None:
                continue
            dtobj = h1.datetime.datetime(0)
            hour = dtobj.hour
            if self.last_hour.get(symbol) != hour:
                self._append_synthetic_headlines(symbol, dtobj)
                self.last_hour[symbol] = hour
            # compute rolling window average sentiment
            window_cut = dtobj - dt.timedelta(hours=self.window)
            recent = [h for h in self.headlines[symbol] if dt.datetime.fromisoformat(h['ts']) >= window_cut]
            if not recent:
                continue
            avg_sent = sum(h['sentiment'] for h in recent) / len(recent)
            direction = 0
            reason = None
            if avg_sent > self.pos_threshold:
                direction = 1
                reason = 'news-sentiment-long'
            elif avg_sent < self.neg_threshold:
                direction = -1
                reason = 'news-sentiment-short'
            if direction != 0:
                # Conviction: scaled by (|avg_sent - threshold| / 0.6) and headline density
                base_thresh = self.pos_threshold if direction == 1 else abs(self.neg_threshold)
                dist = abs(avg_sent - base_thresh)
                conviction = min(1.0, 0.5 + dist / 0.6 + min(0.5, len(recent)/20.0))
                signals.append(Signal(symbol=symbol, direction=direction, conviction=conviction,
                                      reason=reason, timeframe='1H', plugin_name=self.name))
        return signals
