import backtrader as bt
import datetime

# DEPRECATED: This legacy Fibonacci intraday strategy file is no longer used.
# It remains only as a placeholder. Importing or executing will raise to prevent accidental usage.
raise RuntimeError("Deprecated strategy 'fib_intraday.py'. Use the ensemble framework in 'framework/ensemble_strategy.py'.")

class FibIntradayStrategy(bt.Strategy):  # unreachable due to RuntimeError above; retained for reference
    params = dict(
        risk_per_trade=0.10,  # 10% of equity risked (approx) per trade (user request)
        london_start_utc=9,   # 10:00 London (BST assumed => UTC+1)
        london_end_utc=11,    # end hour (exclusive)
        ny_start_utc=14,      # 10:00 NY (UTC-4)
        ny_end_utc=16,
        min_range_pips=1e-4,  # lower threshold to allow trades on small synthetic ranges
        fib_lower=0.62,
        fib_upper=0.70,
        high_touch_threshold=0.98,  # allow near-high entries inside windows
        one_trade_per_day=False,  # allow multiple trades per day now
        max_trades_per_day=6,     # safety cap
        debug=False,
    )

    def __init__(self):
        # Track daily high/low
        self.day_high = None
        self.day_low = None
        self.current_day = None
        self.order = None
        self.trades = []  # store (datetime, entry, size, tp, sl, reason)
        self.prev_p = None
        self.trade_taken_today = False
        self.accepted_trades = 0
        self.trades_today = 0

    def log(self, txt):
        if self.p.debug:
            dt = self.datas[0].datetime.datetime(0)
            print(f"{dt.isoformat()} {txt}")

    def _in_trading_window(self, dt):
        hour = dt.hour
        return ((self.p.london_start_utc <= hour < self.p.london_end_utc) or
                (self.p.ny_start_utc <= hour < self.p.ny_end_utc))

    def _update_daily_levels(self, dt):
        # Reset at day boundary
        day = dt.date()
        if self.current_day != day:
            self.current_day = day
            self.day_high = self.data.high[0]
            self.day_low = self.data.low[0]
            self.prev_p = None
            self.trade_taken_today = False
            self.trades_today = 0
        else:
            # Expand range
            if self.day_high is None or self.data.high[0] > self.day_high:
                self.day_high = self.data.high[0]
            if self.day_low is None or self.data.low[0] < self.day_low:
                self.day_low = self.data.low[0]

    def next(self):
        dt = self.datas[0].datetime.datetime(0)
        self._update_daily_levels(dt)

        if self.day_high is None or self.day_low is None:
            return
        rng = self.day_high - self.day_low
        if rng < self.p.min_range_pips:
            return  # skip tiny range days

        close = self.data.close[0]
        # Normalized position between 0 and 1 relative to low->high
        if rng > 0:
            p = (close - self.day_low) / rng
        else:
            return

        # Diagnostic log of normalized position in trading windows
        if self.p.debug and self._in_trading_window(dt):
            self.log(f"p={p:.4f} rng={rng:.5f} day_low={self.day_low:.5f} day_high={self.day_high:.5f}")

        # Only enter in time window & if flat & no pending order
        if not self.position and self.order is None and self._in_trading_window(dt):
            fib_lower = self.p.fib_lower
            fib_upper = self.p.fib_upper
            # Enforce max trades per day cap
            if self.trades_today >= self.p.max_trades_per_day:
                self.prev_p = p
                return
            # Condition A: first time inside band (prev outside) during trading window
            if (not self.trade_taken_today or not self.p.one_trade_per_day) and fib_lower <= p <= fib_upper:
                if self.prev_p is None or not (fib_lower <= self.prev_p <= fib_upper):
                    self._enter_long(close, reason="band-entry")
            # Condition B: crossing upward inside window
            elif self.prev_p is not None and self.prev_p < fib_lower <= p <= fib_upper and (not self.trade_taken_today or not self.p.one_trade_per_day):
                self._enter_long(close, reason="band-break-up")
            # Condition C: near daily high inside window
            elif p >= self.p.high_touch_threshold and (not self.trade_taken_today or not self.p.one_trade_per_day):
                self._enter_long(close, reason="near-high-touch")
        self.prev_p = p

    def _enter_long(self, price, reason):
        # SL at daily high (1), TP at daily low (0) per user spec (note: unfavorable R:R)
        stop_price = self.day_high
        tp_price = self.day_low
        # Size: approximate so that risk (stop - entry)*size ≈ risk_per_trade * equity
        cash = self.broker.getvalue()
        risk_cash = cash * self.p.risk_per_trade
        risk_per_unit = abs(stop_price - price)
        if risk_per_unit <= 0:
            return
        # Initial size based on risk target
        desired_size = risk_cash / risk_per_unit
        # Cap size so that notional cost does not exceed available cash (simple spot model)
        max_affordable = (cash / price) * 0.95  # keep 5% buffer
        size = int(min(desired_size, max_affordable))
        if size < 1:
            return
        # Bracket order (entry at market, limit = tp, stop = stop)
        self.log(f"ENTER LONG reason={reason} entry={price:.5f} tp={tp_price:.5f} sl={stop_price:.5f} size={size}")
        o = self.buy_bracket(price=price,
                             size=size,
                             limitprice=tp_price,
                             stopprice=stop_price)
        # buy_bracket returns a tuple of orders (entry, limit, stop)
        self.order = o
        self.trades.append((self.datas[0].datetime.datetime(0), price, size, tp_price, stop_price, reason))
        self.trade_taken_today = True
        self.trades_today += 1

    def notify_order(self, order):
        statuses = {order.Submitted: 'Submitted', order.Accepted: 'Accepted', order.Completed: 'Completed',
                    order.Canceled: 'Canceled', order.Rejected: 'Rejected'}
        self.log(f"ORDER status={statuses.get(order.status, order.status)} ref={order.ref} size={order.size} price={getattr(order, 'price', None)}")
        if order.status == order.Accepted and order.isbuy():
            # Count accepted parent entry orders only
            self.accepted_trades += 1
        if order.status in [order.Completed, order.Canceled, order.Rejected]:
            # When any part of bracket finishes we clear reference if position flat
            if not self.position:
                self.order = None

    def notify_trade(self, trade):
        if trade.isclosed:
            self.log(f"TRADE CLOSED pnl={trade.pnl:.2f} net={trade.pnlcomm:.2f}")

    def stop(self):
        # Summary
        total_pnl = self.broker.getvalue() - 5000.0
        print("\n===== Strategy Summary =====")
        print(f"Final Value: {self.broker.getvalue():.2f}")
        print(f"Net PnL: {total_pnl:.2f}")
        print(f"Trades Taken: {len(self.trades)}")
        print(f"Accepted Entry Orders: {self.accepted_trades}")
        print(f"Trades Today (last day): {self.trades_today}")
        reasons = {}
        for t in self.trades:
            reasons[t[5]] = reasons.get(t[5], 0) + 1
        print("Entry Reasons Count:", reasons)
        if len(self.trades) == 0:
            print("Note: No trades executed. Consider adjusting fib levels, trading windows, or volatility assumptions.")
