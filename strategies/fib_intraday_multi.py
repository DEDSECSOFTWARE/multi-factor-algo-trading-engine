import backtrader as bt
import datetime as dt

# DEPRECATED: Multi-symbol Fibonacci strategy superseded by ensemble approach.
# Execution blocked intentionally.
raise RuntimeError("Deprecated strategy 'fib_intraday_multi.py'. Use ensemble plugins instead.")

class FibIntradayMulti(bt.Strategy):  # unreachable due to RuntimeError above; retained for diff reference
    params = dict(
        risk_per_trade=0.10,
        london_start_utc=9,
        london_end_utc=11,
        ny_start_utc=14,
        ny_end_utc=16,
        fib_lower=0.62,
        fib_upper=0.70,
        high_touch_threshold=0.98,   # near previous day high for long, near previous day low for short triggers
        low_touch_threshold=0.02,    # threshold for near low short entry
        max_trades_per_day=6,
        min_range_pips=1e-4,
        use_prev_day_range=True,     # (C) freeze previous day range for today's trading
        conventional_long_exits=True,# (A) TP at high, SL at low for longs
        enable_shorts=True,          # (E) activate short-side logic
        use_4h_signal=True,          # (F) entries decided on 4H resampled data
        trend_filter=True,           # Only long if price > SMA, short if price < SMA (4H)
        sma_period=20,               # Period for 4H SMA trend filter
        atr_period=14,               # ATR period (hourly) for volatility filter
        min_atr=0.0005,              # Minimum ATR required to take trades
        desired_rr=1.5,              # Target risk-reward multiple for dynamic exits
        allow_target_extension=True, # Permit target beyond previous day high/low
        debug=False,
    )

    def __init__(self):
        # Track previous day extremes for each base (hourly) data
        self.prev_day_high = {}
        self.prev_day_low = {}
        self.current_day = {}
        self.prev_p = {}
        self.trades_today = {}
        self.accepted_trades = 0
        self.order_refs = {}  # active bracket orders per executable (hourly) data
        self.trades_log = []  # (symbol, dt, side, entry, size, tp, sl, reason)
        # Map 4H signal data to its underlying hourly executable data
        self.signal_to_exec = {}
        # Intraday accumulators for the CURRENT day (per hourly data)
        self.day_intraday_high = {}
        self.day_intraday_low = {}
        # Build mapping: assume hourly feeds loaded first, then resampled 4H added afterwards in runner
        # We detect by timeframe attribute
        for d in self.datas:
            if d._timeframe == bt.TimeFrame.Minutes and d._compression == 60:
                # Initialize day state
                self.current_day[d] = None
                self.prev_p[d] = None
                self.trades_today[d] = 0
        # Build dictionaries for 4H and hourly separation & indicators
        self.fourh_datas = {}
        self.hourly_datas = {}
        for d in self.datas:
            if d._timeframe == bt.TimeFrame.Minutes and d._compression == 240:
                self.fourh_datas[d._name] = d
            elif d._timeframe == bt.TimeFrame.Minutes and d._compression == 60:
                self.hourly_datas[d._name] = d
        # 4H SMA for trend filter
        self.sma4h = {}
        if self.p.trend_filter:
            for name, d in self.fourh_datas.items():
                self.sma4h[name] = bt.indicators.SimpleMovingAverage(d.close, period=self.p.sma_period)
        # Hourly ATR for volatility filter
        self.atr_hourly = {}
        for name, d in self.hourly_datas.items():
            self.atr_hourly[name] = bt.indicators.AverageTrueRange(d, period=self.p.atr_period)
        # Track per-symbol pnl
        self.symbol_pnl = {}


    def log(self, txt):
        if self.p.debug:
            dtn = self.datas[0].datetime.datetime(0)
            print(f"{dtn.isoformat()} {txt}")

    def _in_trading_window(self, dtobj):
        h = dtobj.hour
        return ((self.p.london_start_utc <= h < self.p.london_end_utc) or
                (self.p.ny_start_utc <= h < self.p.ny_end_utc))

    def _update_prev_day(self, data):
        dtobj = data.datetime.datetime(0)
        day = dtobj.date()
        prev_day = self.current_day.get(data)
        # First encounter of this data
        if prev_day is None:
            self.current_day[data] = day
            self.day_intraday_high[data] = data.high[0]
            self.day_intraday_low[data] = data.low[0]
            return
        # Day rollover
        if day != prev_day:
            # Store completed previous day's extremes for use today
            self.prev_day_high[data] = self.day_intraday_high.get(data, data.high[0])
            self.prev_day_low[data] = self.day_intraday_low.get(data, data.low[0])
            # Reset accumulators for new day
            self.current_day[data] = day
            self.day_intraday_high[data] = data.high[0]
            self.day_intraday_low[data] = data.low[0]
            self.prev_p[data] = None
            self.trades_today[data] = 0
        else:
            # Same day: update intraday extremes
            self.day_intraday_high[data] = max(self.day_intraday_high.get(data, data.high[0]), data.high[0])
            self.day_intraday_low[data] = min(self.day_intraday_low.get(data, data.low[0]), data.low[0])

    def next(self):
        for data in self.datas:
            # Use only 4H signal feeds for entry decisions if configured
            if self.p.use_4h_signal and not (data._timeframe == bt.TimeFrame.Minutes and data._compression == 240):
                continue
            # Determine executable hourly data: if using 4H signals, find matching hourly by name
            exec_data = None
            if self.p.use_4h_signal:
                name = data._name
                for d in self.datas:
                    if d._timeframe == bt.TimeFrame.Minutes and d._compression == 60 and d._name == name:
                        exec_data = d
                        break
                if exec_data is None:
                    continue
            else:
                exec_data = data
            self._update_prev_day(exec_data)
            name = exec_data._name
            # Trend filter
            if self.p.trend_filter and name in self.sma4h:
                sma_v = self.sma4h[name][0]
                fourh_close = data.close[0] if data._compression == 240 else exec_data.close[0]
                trend_up = fourh_close > sma_v
                trend_down = fourh_close < sma_v
            # Need previous day range for today's trades
            if self.p.use_prev_day_range:
                if exec_data not in self.prev_day_high or exec_data not in self.prev_day_low:
                    # Skip first day until we have yesterday's range
                    continue
                dhigh = self.prev_day_high[exec_data]
                dlow = self.prev_day_low[exec_data]
            else:
                # Fallback to current intraday extremes
                dhigh = self.day_intraday_high.get(exec_data, exec_data.high[0])
                dlow = self.day_intraday_low.get(exec_data, exec_data.low[0])
            rng = dhigh - dlow
            if rng < self.p.min_range_pips:
                continue
            close = exec_data.close[0]
            p = (close - dlow) / rng if rng > 0 else 0
            # ATR filter
            if name in self.atr_hourly and self.atr_hourly[name][0] < self.p.min_atr:
                continue
            dtobj = exec_data.datetime.datetime(0)
            if self.p.debug and self._in_trading_window(dtobj):
                self.log(f"{exec_data._name} p={p:.4f} rng={rng:.5f} low={dlow:.5f} high={dhigh:.5f}")
            # Entry logic (long + optional short)
            position = self.getposition(exec_data)
            if (not position and exec_data not in self.order_refs and
                    self._in_trading_window(dtobj) and self.trades_today.get(exec_data, 0) < self.p.max_trades_per_day):
                # LONG conditions
                if (not self.p.trend_filter) or (self.p.trend_filter and trend_up):
                    if self.prev_p.get(exec_data) is None or not (self.p.fib_lower <= self.prev_p[exec_data] <= self.p.fib_upper):
                        if self.p.fib_lower <= p <= self.p.fib_upper:
                            self._enter(exec_data, close, dlow, dhigh, p, side='long', reason='band-entry')
                    elif self.prev_p[exec_data] < self.p.fib_lower <= p <= self.p.fib_upper:
                        self._enter(exec_data, close, dlow, dhigh, p, side='long', reason='band-break-up')
                    elif p >= self.p.high_touch_threshold:
                        self._enter(exec_data, close, dlow, dhigh, p, side='long', reason='near-high-touch')
                # SHORT conditions (E) - guard against same-bar dual entry
                if self.p.enable_shorts and exec_data not in self.order_refs:
                    if (not self.p.trend_filter) or (self.p.trend_filter and trend_down):
                        if self.prev_p.get(exec_data) is None or not (self.p.fib_lower <= self.prev_p[exec_data] <= self.p.fib_upper):
                            # Require some deterioration: p dropping or near low
                            if self.p.fib_lower <= p <= self.p.fib_upper and p < self.prev_p.get(exec_data, 1):
                                self._enter(exec_data, close, dlow, dhigh, p, side='short', reason='band-entry-short')
                            elif p <= self.p.low_touch_threshold:
                                self._enter(exec_data, close, dlow, dhigh, p, side='short', reason='near-low-touch')
                        elif self.prev_p[exec_data] > self.p.fib_upper >= p >= self.p.fib_lower:
                            self._enter(exec_data, close, dlow, dhigh, p, side='short', reason='band-break-down')
                        elif p <= self.p.low_touch_threshold:
                            self._enter(exec_data, close, dlow, dhigh, p, side='short', reason='near-low-touch')
            self.prev_p[exec_data] = p

    def _enter(self, data, price, dlow, dhigh, p, side='long', reason=''):
        if side == 'long':
            # Dynamic RR based exits if conventional_long_exits True
            if self.p.conventional_long_exits:
                risk_dist = price - dlow
                if risk_dist <= 0:
                    return
                tp_price = price + self.p.desired_rr * risk_dist
                # Optionally cap target at previous day high unless extension allowed
                if not self.p.allow_target_extension:
                    tp_price = min(tp_price, dhigh)
                stop_price = dlow
            else:
                # legacy inverted spec kept for completeness
                tp_price = dlow
                stop_price = dhigh
        else:  # short
            # Short conventional: risk = dhigh - price; target scaled by desired_rr
            risk_dist = dhigh - price
            if risk_dist <= 0:
                return
            tp_price = price - self.p.desired_rr * risk_dist
            if not self.p.allow_target_extension:
                tp_price = max(tp_price, dlow)
            stop_price = dhigh
        cash = self.broker.getvalue()
        risk_cash = cash * self.p.risk_per_trade
        risk_per_unit = abs(stop_price - price)
        if risk_per_unit <= 0:
            return
        desired = risk_cash / risk_per_unit
        max_affordable = (cash / price) * 0.95
        size = int(min(desired, max_affordable))
        if size < 1:
            return
        if self.p.debug:
            self.log(f"{data._name} ENTER {side.upper()} {reason} entry={price:.5f} tp={tp_price:.5f} sl={stop_price:.5f} size={size} p={p:.4f}")
        if side == 'long':
            o = self.buy_bracket(data=data, price=price, size=size, limitprice=tp_price, stopprice=stop_price)
        else:
            # For shorts, sell_bracket
            o = self.sell_bracket(data=data, price=price, size=size, limitprice=tp_price, stopprice=stop_price)
        self.order_refs[data] = o
        self.trades_log.append((data._name, data.datetime.datetime(0), side, price, size, tp_price, stop_price, reason))
        self.trades_today[data] = self.trades_today.get(data, 0) + 1

    def notify_order(self, order):
        if order.status == order.Accepted and (order.isbuy() or order.issell()):
            self.accepted_trades += 1
        if order.status in [order.Completed, order.Canceled, order.Rejected]:
            # Identify which data the order belonged to
            target_data = order.data
            pos = self.getposition(target_data)
            if not pos:
                # Clear bracket reference if flat
                if target_data in self.order_refs:
                    del self.order_refs[target_data]

    def notify_trade(self, trade):
        if trade.isclosed:
            # accumulate per-symbol pnl
            sym = trade.data._name
            self.symbol_pnl[sym] = self.symbol_pnl.get(sym, 0) + trade.pnlcomm
            if self.p.debug:
                self.log(f"{sym} TRADE CLOSED pnl={trade.pnl:.2f} net={trade.pnlcomm:.2f}")

    def stop(self):
        total_pnl = self.broker.getvalue() - 5000.0
        print("\n===== Multi Strategy Summary =====")
        print(f"Final Value: {self.broker.getvalue():.2f}")
        print(f"Net PnL: {total_pnl:.2f}")
        print(f"Accepted Entry Orders: {self.accepted_trades}")
        print(f"Total Trades Logged: {len(self.trades_log)}")
        reasons = {}
        symbols = {}
        long_count = 0
        short_count = 0
        for sym, dtobj, side, entry, size, tp, sl, r in self.trades_log:
            reasons[r] = reasons.get(r, 0) + 1
            symbols[sym] = symbols.get(sym, 0) + 1
            if side == 'long':
                long_count += 1
            else:
                short_count += 1
        print("Entry Reasons Count:", reasons)
        print("Trades per Symbol:", symbols)
        print(f"Long Trades: {long_count} Short Trades: {short_count}")
        if len(self.trades_log) == 0:
            print("Note: No trades executed across symbols.")
        else:
            print("Per Symbol Net PnL (closed trades):")
            for sym, pnl in sorted(self.symbol_pnl.items()):
                print(f"  {sym}: {pnl:.2f}")
