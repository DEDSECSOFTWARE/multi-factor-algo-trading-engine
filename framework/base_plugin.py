import abc
from dataclasses import dataclass
from typing import List, Optional

@dataclass
class Signal:
    symbol: str
    direction: int  # +1 long, -1 short
    conviction: float  # 0..1
    reason: str
    timeframe: str  # e.g. '4H', '1H'
    plugin_name: str = ''  # originating plugin for attribution

class StrategyPlugin(abc.ABC):
    """Abstract plugin interface for generating trade signals.

    Plugins should be stateless across calls or manage internal rolling state themselves.
    """
    name: str

    def __init__(self):
        self.name = self.__class__.__name__

    @abc.abstractmethod
    def generate(self, ctx) -> List[Signal]:
        """Return list of Signal objects for current bar.
        ctx carries reference data: {'cerebro':..., 'data_map':{symbol:{'1H': data,...}}, 'datetime': dt}
        """
        raise NotImplementedError

    def _bounded(self, v: float, lo: float = 0.0, hi: float = 1.0) -> float:
        return max(lo, min(hi, v))
