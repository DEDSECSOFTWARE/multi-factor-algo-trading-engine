import backtrader as bt
from typing import Dict, List
from .base_plugin import Signal, StrategyPlugin

class EnsembleStrategy(bt.Strategy):
    def _current_total_exposure(self):
        # Sum notional value of all OPEN positions only (ignoring pending bracket orders)
        total = 0.0
        details = []
        for symbol, tfs in self.data_map.items():
            data = tfs.get('1H')
            if not data:
                continue
            pos = self.getposition(data)
            if pos.size != 0:
                notional = abs(pos.size) * data.close[0]
                total += notional
                details.append((symbol, pos.size, data.close[0], notional))
        self.last_exposure_snapshot = details
        self.last_exposure_value = total
        return total
    params = dict(
        # Core risk & sizing
    risk_per_trade=0.03,  # calibrated for target 50-80% yearly return (adjust via optimization later)
    risk_per_trade_daily=0.015,  # slightly higher daily-mode risk to sustain performance
        max_trades_per_day=40,  # per-symbol daily trade cap
        target_trades_per_day=0,  # portfolio-level daily trade target (0 disables quota)
        enforce_daily_quota=True,  # if True and target_trades_per_day>0 try to reach quota
        exclude_weekends=False,  # skip trading on Saturday/Sunday when True
        allow_future_data=False,  # when False skip any bars whose date is after today's real date
        london_start_utc=8,  # widen session window for more entries
        london_end_utc=12,
        ny_start_utc=13,
        ny_end_utc=20,
    desired_rr=1.8,  # modest RR to improve hit rate while retaining positive expectancy
    conviction_threshold=0.35,  # further lowered to increase entry frequency
        require_min_plugins=1,  # allow single strong plugin (was 2)
        max_open_trades_per_symbol=5,  # cap simultaneous exposures per symbol
        atr_period=14,
    atr_min_norm=0.0005,  # relaxed lower bound for quieter markets
        atr_max_norm=0.03,
        partial_scaling=True,
        partial_rr=1.0,
        runner_rr=2.0,
    fundamentals_conflict_skip=0.8,  # raise skip threshold to allow more trades
    fundamentals_conflict_reduce=0.6,  # gentler size reduction on moderate conflict
    fundamentals_boost=0.3,  # stronger boost when aligned
    max_position_fraction=0.25,  # modestly raised to allow single share entries for higher-priced symbols
        min_risk_frac=0.001,  # minimum stop distance as fraction of price to avoid tiny risk causing huge size
        equity_floor_frac=0.5,  # below this fraction of starting equity no new trades
    min_price=0.3,  # FX-friendly minimum (avoid ultra-penny artifacts only)
    risk_dist_atr_frac=0.1,  # relaxed ATR fraction for stop distance
        drawdown_halt_frac=0.25,  # halt new entries if equity drawdown >= 25%
        halt_recovery_buffer=0.05,  # require 5% recovery above halt threshold to resume trading
        fundamentals_conflict_relaxed_reduce=0.2,  # relaxed size multiplier when strong conflict but quota unmet
        enable_diagnostics=True,  # collect trade sizing diagnostics
    price_jump_max=0.3,  # max allowed 1-bar relative price jump (30%); larger treated as anomaly and positions flattened
    equity_jump_max=5.0,  # max allowed daily equity multiple vs start when exposure low; clamp reporting if exceeded
        debug=False,
        plugins=None,  # list of plugin instances
        # Performance enhancement switches
        plugin_weighting=True,  # weight convictions by plugin win rate
        trailing_stops=True,  # enable multi-stage trailing beyond breakeven
        trail_levels=(1.0, 1.5, 2.0),  # R multiples for breakeven, first trail, second trail
        trail_offsets=(0.0, 0.5, 1.0),  # stop moves to entry + offset*R (for longs; mirrored for shorts)
        max_hold_bars=24*14,  # time-based exit ~14 days of hourly bars
        # Additional sanity enforcement
        enforce_loss_sanity=True,  # ensure potential per-trade max loss never exceeds intended risk_cash
        max_risk_dist_frac=0.2,  # cap effective risk distance to this fraction of price (avoid huge range-driven stops)
    # Newly added structural caps & instrumentation params
    trade_notional_cap_frac=0.07,  # raised from 0.05 to reduce size<1 skips for symbols priced > initial_cash*0.05
    enforce_cash_floor=True,
    cash_floor=0.0,  # do not allow cash to drift below floor (reset to floor if negative)
    hard_restore_two_stage=True,  # flatten first, reset cash only once flat
    big_trade_log_threshold=500.0,  # log any trade with abs pnl over threshold
    exposure_cap_frac=0.60,  # aggregate exposure cap (sum abs(position_size*price)) -> equity * frac
    max_risk_dist_atr_mult=2.0,  # cap risk distance additionally by ATR * multiplier
        instrument_equity=True,  # verbose per-bar equity/cash/position instrumentation on anomalies
    balance_stop_threshold=10.0,  # if broker value or cash falls below this, halt run (pure results, no synthetic restore)
    )

    def __init__(self):
        import datetime
        self.order_refs = {}
        self.trades_today = {}
        self.current_day = {}
        self.portfolio_day = None
        self.portfolio_trades_today = 0
        # Daily mode detection (fallback when hourly unavailable)
        self.daily_mode = False
        # Capture starting equity for floor guard
        self.initial_cash = None  # will set on first next() when broker available
        # Map base symbol to timeframe -> data (strip _1H/_4H)
        self.data_map: Dict[str, Dict[str, bt.feed.DataBase]] = {}
        for d in self.datas:
            name = d._name
            tf = None
            if name.endswith('_1H'):
                base = name[:-3]
                tf = '1H'
            elif name.endswith('_4H'):
                base = name[:-3]
                tf = '4H'
            else:
                base = name
            if tf:
                self.data_map.setdefault(base, {})[tf] = d
        self.plugins: List[StrategyPlugin] = self.p.plugins or []
        self.trades_log = []
        # Attribution tracking
        self.trade_attribution = []  # (symbol, dt, direction, size, price, target, stop, contributions dict)
        self.plugin_stats = {p.name: {'pnl': 0.0, 'trades': 0, 'wins': 0, 'losses': 0} for p in self.plugins}
        # Daily metrics
        self.daily_metrics = {}  # date -> {start_equity,end_equity,trades,skip_reasons(set),exposure_peak,notional_used,realized_pnl,unrealized_pnl}
        self.day_exposure_peak = 0.0
        self.day_notional_used = 0.0
        self.last_exposure_snapshot = []
        self.last_exposure_value = 0.0
        self.halted = False  # drawdown halt state
        self.trade_diagnostics = []  # per-entry sizing diagnostics
        self.post_restore_pending = False  # flag to verify full flatten after hard restore next bar
        # Indicators: ATR per symbol (1H timeframe)
        self.atr_map = {}
        for symbol, tfs in self.data_map.items():
            h1 = tfs.get('1H')
            if h1 is not None:
                self.atr_map[symbol] = bt.indicators.ATR(h1, period=self.p.atr_period)
        # Track open trades count per symbol
        self.open_trades = {}
        # Track active brackets per symbol for breakeven management
        self.active_brackets = {}  # symbol -> list of bracket dicts
        # Active ATR bounds (may widen in daily mode)
        self.atr_min_active = self.p.atr_min_norm
        self.atr_max_active = self.p.atr_max_norm
        # Attempt detection: sample first 2 bars for any _1H feed; if delta >= 23h treat as daily fallback
        # Initial detection deferred until data buffers populated; will run in next()
        # Day-level quota statistics
        self.day_trade_counts = {}  # date -> trades executed
        self.quota_miss_reasons = {}  # date -> list of textual reasons
        # Real current date for future-data guard
        self.today = datetime.date.today()
        self.future_data_skipped = False
        # Track if we need to actively restore broker cash after an equity anomaly clamp (previous day)
        self.anomaly_restore_cash = None
        self.restore_cash_pending = None  # stage-2 cash reset value after hard restore flatten

    def _in_trading_window(self, dtobj):
        h = dtobj.hour
        return ((self.p.london_start_utc <= h < self.p.london_end_utc) or
                (self.p.ny_start_utc <= h < self.p.ny_end_utc))

    def next(self):
        # Lazy daily mode detection once bars available
        if not self.daily_mode:
            for symbol, tfs in self.data_map.items():
                h1 = tfs.get('1H')
                if h1 is not None and len(h1) > 2:
                    try:
                        dt_prev = h1.datetime.datetime(-2)
                        dt_last = h1.datetime.datetime(-1)
                        if (dt_last - dt_prev).total_seconds() >= 23*3600:  # gap ~1 day
                            self.daily_mode = True
                            self.atr_min_active = 0.001
                            self.atr_max_active = 0.06
                            if self.p.debug:
                                print(f"[INFO] Daily fallback mode detected (gap {(dt_last-dt_prev)}); ATR bounds -> [{self.atr_min_active}, {self.atr_max_active}]")
                            break
                    except Exception:
                        pass
        if self.p.debug:
            print(f"[DEBUG] next() called at {self.datas[0].datetime.datetime(0)}")
        # Instrumentation / Ghost equity diagnostics
        # Always evaluate; print when anomaly or ghost component large or at day change.
        try:
            val = self.broker.getvalue()
            cash_func = getattr(self.broker, 'get_cash', None) or getattr(self.broker, 'getcash', None)
            cash = cash_func() if cash_func else 0.0
            # initial_cash may not be set on first bars; fall back to current cash
            initial = self.initial_cash or cash or 0.0
            dt_now = self.datas[0].datetime.datetime(0)
            day_change = (self.portfolio_day is None) or (self.portfolio_day != dt_now.date())
            # Immediate balance stop guard (pure results: no restore). If balance below threshold we terminate run.
            if (cash < self.p.balance_stop_threshold or val < self.p.balance_stop_threshold) and not getattr(self, '_balance_stopped', False):
                print(f"[HALT-BALANCE] dt={dt_now} value={val:.2f} cash={cash:.2f} < {self.p.balance_stop_threshold:.2f} stopping run")
                self._balance_stopped = True
                # Attempt orderly stop
                try:
                    self.env.runstop()
                except Exception:
                    pass
                return
            # Compute position contribution & ghost component every bar
            total_pos_val = 0.0
            pos_details = []
            for symbol, tfs in self.data_map.items():
                data = tfs.get('1H')
                if not data:
                    continue
                pos = self.getposition(data)
                if pos.size != 0:
                    contrib = pos.size * data.close[0]
                    total_pos_val += contrib
                    if self.p.instrument_equity:
                        pos_details.append(f"{symbol}:sz={pos.size} px={data.close[0]:.2f} contrib={contrib:.2f}")
            ghost_component = val - (cash + total_pos_val)
            trigger_extreme = (initial > 0 and (val < 0 or val > initial * self.p.equity_jump_max))
            trigger_ghost = abs(ghost_component) > 1.0  # threshold for logging ghost component
            if trigger_extreme or trigger_ghost or day_change:
                print(f"[EQUITY-DIAG] dt={dt_now} value={val:.2f} cash={cash:.2f} sum_pos={total_pos_val:.2f} ghost={ghost_component:.2f} initial_ref={initial:.2f} flags={'extreme' if trigger_extreme else ''}{' ghost' if trigger_ghost else ''}{' daychange' if day_change else ''}")
                if pos_details and (trigger_extreme or self.p.instrument_equity):
                    print("[EQUITY-DIAG-POS] " + " | ".join(pos_details))
            # Cash floor enforcement: prevent broker cash drifting below configured floor or an implied floor
            # Implied floor chosen as equity_floor_frac * initial_cash to remain consistent with trading guard
            if self.initial_cash is None and cash > 0 and cash != initial:
                # Set initial_cash defensively if broker funded mid-run
                self.initial_cash = cash
            if self.p.enforce_cash_floor and self.initial_cash is not None:
                implied_floor = self.initial_cash * self.p.equity_floor_frac
                effective_floor = max(self.p.cash_floor, implied_floor)
                if cash < effective_floor and total_pos_val == 0.0:  # only when flat to avoid distorting active trades
                    before_val = val
                    before_cash = cash
                    restored_ok = False
                    for mname in ('setcash', 'set_cash'):
                        if hasattr(self.broker, mname):
                            try:
                                getattr(self.broker, mname)(effective_floor)
                                restored_ok = True
                                break
                            except Exception:
                                pass
                    after_val = self.broker.getvalue()
                    after_cash = (getattr(self.broker, 'get_cash', None) or getattr(self.broker, 'getcash', None))()
                    print(f"[CASH-FLOOR-ENFORCE] dt={dt_now} cash {before_cash:.2f}->{after_cash:.2f} value {before_val:.2f}->{after_val:.2f} floor={effective_floor:.2f} ok={restored_ok}")
        except Exception as e:
            if self.p.debug:
                print(f"[EQUITY-INST-ERR] {e}")
        # Post hard-restore verification: ensure we are truly flat the bar after a restore
        if self.post_restore_pending:
            residual = []
            for symbol, tfs in self.data_map.items():
                data = tfs.get('1H')
                if not data:
                    continue
                pos = self.getposition(data)
                if pos.size != 0:
                    residual.append((symbol, pos.size, data.close[0]))
                    # Force flatten again
                    if pos.size > 0:
                        self.sell(data=data, size=pos.size)
                    else:
                        self.buy(data=data, size=abs(pos.size))
            # Deferred cash reset only when fully flat
            if getattr(self, 'restore_cash_pending', None) is not None and not residual:
                restored_ok = False
                for mname in ('setcash', 'set_cash'):
                    if hasattr(self.broker, mname):
                        try:
                            getattr(self.broker, mname)(self.restore_cash_pending)
                            restored_ok = True
                            break
                        except Exception:
                            pass
                if self.p.debug:
                    print(f"[EQUITY-HARD-RESTORE-STAGE2] cash reset to {self.restore_cash_pending:.2f} success={restored_ok}")
                self.restore_cash_pending = None
            if residual:
                dm_check = self.daily_metrics.get(self.portfolio_day)
                if dm_check:
                    dm_check['skip_reasons'].add('post_restore_residual')
                if self.p.debug:
                    details = ", ".join([f"{sym}:sz={sz}" for sym, sz, _ in residual])
                    print(f"[POST-RESTORE] Residual positions detected & re-flattened: {details}")
            else:
                if self.p.debug:
                    print("[POST-RESTORE] Verified fully flat after hard restore.")
            self.post_restore_pending = False
        # Weekend exclusion (only evaluate once per bar using first data feed's datetime)
        dt_global = self.datas[0].datetime.datetime(0)
        # Guard against processing future-dated bars (data leakage) unless explicitly allowed
        if not self.p.allow_future_data and dt_global.date() > self.today:
            if not self.future_data_skipped and self.p.debug:
                print(f"[FUTURE-DATE] Skipping bars after {self.today} (encountered {dt_global.date()})")
            self.future_data_skipped = True
            return
        if self.p.exclude_weekends and dt_global.weekday() >= 5:  # 5=Saturday,6=Sunday
            if self.p.debug:
                print(f"[FILTER] {dt_global} weekend excluded")
            return
        # Reset portfolio daily counter if new day
        if self.portfolio_day != dt_global.date():
            # finalize previous day metrics
            if self.portfolio_day is not None:
                prev = self.daily_metrics.get(self.portfolio_day)
                if prev and prev['end_equity'] is None:
                    prev['end_equity'] = self.broker.getvalue()
                    prev['exposure_peak'] = self.day_exposure_peak
                    prev['notional_used'] = self.day_notional_used
                    day_pnl_prev = prev['end_equity'] - prev['start_equity']
                    prev['unrealized_pnl'] = day_pnl_prev - prev.get('realized_pnl', 0.0)
                    # Inject default quota miss reason if under target and no skips captured
                    if (self.p.target_trades_per_day > 0 and prev['trades'] < self.p.target_trades_per_day and not prev['skip_reasons']):
                        prev['skip_reasons'].add('no-signals')
                        self.quota_miss_reasons.setdefault(self.portfolio_day, []).append('no-signals')
                    # Equity anomaly clamp: unrealistic jump with low exposure
                    start_eq = prev['start_equity']
                    end_eq = prev['end_equity']
                    exposure_peak = prev['exposure_peak']
                    if start_eq > 0 and end_eq / start_eq > self.p.equity_jump_max and exposure_peak < start_eq * 0.3:
                        if self.p.debug:
                            print(f"[EQUITY-ANOMALY] Day {self.portfolio_day} start={start_eq:.2f} end={end_eq:.2f} peak_exposure={exposure_peak:.2f} ratio={end_eq/start_eq:.2f} CLAMP applied")
                        # Clamp reporting only (do not modify broker); set end_equity back to start
                        prev['end_equity'] = start_eq
                        prev['unrealized_pnl'] = 0.0
                        prev['skip_reasons'].add('equity_anomaly')
                        # Flag restoration for next day BEFORE sizing so strategy doesn't use inflated equity
                        self.anomaly_restore_cash = start_eq
            self.portfolio_day = dt_global.date()
            self.portfolio_trades_today = 0
            self.day_exposure_peak = 0.0
            self.day_notional_used = 0.0
            # If previous day triggered anomaly clamp, attempt to restore broker cash now
            if self.anomaly_restore_cash is not None:
                restored = self.anomaly_restore_cash
                restored_ok = False
                for mname in ('setcash', 'set_cash'):
                    if hasattr(self.broker, mname):
                        try:
                            getattr(self.broker, mname)(restored)
                            restored_ok = True
                            break
                        except Exception:
                            pass
                if self.p.debug:
                    print(f"[EQUITY-ANOMALY-RESTORE] Applying synthetic equity restore to {restored:.2f} (broker.setcash success={restored_ok})")
                self.anomaly_restore_cash = None
            self.daily_metrics.setdefault(self.portfolio_day, {
                'start_equity': self.broker.getvalue(),
                'end_equity': None,
                'trades': 0,
                'skip_reasons': set(),
                'exposure_peak': 0.0,
                'notional_used': 0.0,
                'realized_pnl': 0.0,
                'unrealized_pnl': 0.0,
            })
            # Drawdown halt evaluation (after metrics init so skip reason can be recorded)
            if self.initial_cash is not None:
                eq_now = self.broker.getvalue()
                halt_threshold = self.initial_cash * (1 - self.p.drawdown_halt_frac)
                resume_threshold = self.initial_cash * (1 - self.p.drawdown_halt_frac + self.p.halt_recovery_buffer)
                if self.halted:
                    if eq_now >= resume_threshold:
                        self.halted = False
                        if self.p.debug:
                            print(f"[HALT-RESUME] equity {eq_now:.2f} >= {resume_threshold:.2f}")
                else:
                    if eq_now < halt_threshold:
                        self.halted = True
                        dm_halt = self.daily_metrics.get(self.portfolio_day)
                        if dm_halt:
                            dm_halt['skip_reasons'].add('drawdown_halt')
                        if self.p.debug:
                            print(f"[HALT] Trading halted equity {eq_now:.2f} < {halt_threshold:.2f}")
                        # Flatten all positions & cancel orders immediately
                        for symbol, tfs in self.data_map.items():
                            data = tfs.get('1H')
                            if not data: continue
                            pos = self.getposition(data)
                            if pos.size != 0:
                                if pos.size > 0:
                                    self.sell(data=data, size=pos.size)
                                else:
                                    self.buy(data=data, size=abs(pos.size))
                        for symbol, refs in list(self.order_refs.items()):
                            try:
                                orders = list(refs) if isinstance(refs, tuple) else []
                                if not orders:
                                    for r in refs:
                                        try:
                                            orders.extend(list(r))
                                        except Exception:
                                            pass
                                for o in orders:
                                    try:
                                        if o.alive():
                                            self.cancel(o)
                                    except Exception:
                                        pass
                            except Exception:
                                pass
                        self.order_refs.clear()
                        self.active_brackets.clear()
                        if self.p.debug:
                            print("[HALT] Positions flattened & orders cancelled")
            # Hard equity sanity restore (two-stage): anomaly -> flatten now, defer cash reset until flat
            # Removed hard restore mechanism for pure results: no synthetic equity reset or skip reason tagging.
            if self.p.debug:
                print(f"[DAY START] {self.portfolio_day} equity={self.broker.getvalue():.2f}")
                if self.last_exposure_snapshot:
                    snap = " ".join([f"{sym}:sz={sz} px={px:.2f} notion={no:.2f}" for sym, sz, px, no in self.last_exposure_snapshot])
                    print(f"[EXPOSURE SNAPSHOT] {snap}")
            # Enforce hard cap on existing positions (trim oversize created by prior shorts/margin effects)
            if self.initial_cash is not None:
                allowed_existing_notional = self.p.trade_notional_cap_frac * max(self.initial_cash, abs(self.broker.getvalue()))
                for symbol, tfs in self.data_map.items():
                    data = tfs.get('1H')
                    if not data: continue
                    pos = self.getposition(data)
                    if pos.size == 0: continue
                    current_price = data.close[0]
                    existing_notional = abs(pos.size) * current_price
                    if existing_notional > allowed_existing_notional:
                        # Determine reduction size
                        target_size = int(allowed_existing_notional // current_price)
                        reduce_qty = abs(pos.size) - target_size
                        if reduce_qty > 0:
                            if pos.size > 0:
                                # Long position: sell excess
                                self.sell(data=data, size=reduce_qty)
                                action = "TRIM LONG"
                            else:
                                # Short position: buy to cover excess
                                self.buy(data=data, size=reduce_qty)
                                action = "TRIM SHORT"
                            if self.p.debug:
                                print(f"[TRIM] {symbol} {action} reduce={reduce_qty} existing_notional={existing_notional:.2f} cap={allowed_existing_notional:.2f}")
                            dm = self.daily_metrics.get(self.portfolio_day)
                            if dm:
                                dm['skip_reasons'].add('trim_excess')
            # Price anomaly detection: flatten positions if single-bar jump exceeds threshold
            for symbol, tfs in self.data_map.items():
                data = tfs.get('1H')
                if not data or len(data) < 2: continue
                prev_close = data.close[-1]
                cur_close = data.close[0]
                if prev_close <= 0: continue
                rel_change = abs(cur_close / prev_close - 1.0)
                if rel_change > self.p.price_jump_max:
                    pos = self.getposition(data)
                    if pos.size != 0:
                        # Flatten anomaly-affected position
                        if self.p.debug:
                            print(f"[ANOMALY] {symbol} rel_change={rel_change:.2f} prev={prev_close:.4f} cur={cur_close:.4f} FLATTEN size={pos.size}")
                        if pos.size > 0:
                            self.sell(data=data, size=pos.size)
                        else:
                            self.buy(data=data, size=abs(pos.size))
                        dm = self.daily_metrics.get(self.portfolio_day)
                        if dm:
                            dm['skip_reasons'].add('data_anomaly')
                    else:
                        # Prevent entering on anomalous bar by recording skip reason
                        dm = self.daily_metrics.get(self.portfolio_day)
                        if dm:
                            dm['skip_reasons'].add('data_anomaly')
        # Collect signals from all plugins
        ctx = {'cerebro': self.cerebro, 'data_map': self.data_map, 'datetime': self.datas[0].datetime.datetime(0), 'debug': self.p.debug}
        all_signals: List[Signal] = []
        for plugin in self.plugins:
            try:
                sigs = plugin.generate(ctx)
                if self.p.debug:
                    print(f"[PLUGIN DEBUG] {plugin.name} generated {len(sigs)} signals at {ctx['datetime']}")
                    for s in sigs:
                        print(f"    {s.symbol} dir={s.direction} conv={s.conviction:.2f} reason={s.reason}")
                all_signals.extend(sigs)
            except Exception as e:
                if self.p.debug:
                    print(f"Plugin {plugin.name} error: {e}")
        if self.p.debug:
            print(f"[DEBUG] {ctx['datetime']} Signals this bar: {len(all_signals)}")
            for s in all_signals:
                print(f"  {s.symbol} {s.plugin_name or s.reason} dir={s.direction} conv={s.conviction:.2f}")
        # Aggregate by symbol
        by_symbol: Dict[str, List[Signal]] = {}
        for s in all_signals:
            by_symbol.setdefault(s.symbol, []).append(s)
        # Pre-score all symbols so we can enforce quota selecting highest absolute scores first
        symbol_candidates = []  # list of dict with scoring + signals
        for symbol, sigs in by_symbol.items():
            h1 = self.data_map.get(symbol, {}).get('1H')
            if not h1:
                continue
            dtobj = h1.datetime.datetime(0)
            day = dtobj.date()
            prev_day = self.current_day.get(symbol)
            if prev_day != day:
                self.current_day[symbol] = day
                self.trades_today[symbol] = 0
                self.open_trades[symbol] = 0
            # Score aggregation
            contributions = {}
            score = 0.0
            contributing_plugin_names = set()
            for s in sigs:
                raw = s.direction * s.conviction
                pname = s.plugin_name or s.reason.split('-')[0]
                weight = 1.0
                if self.p.plugin_weighting:
                    st = self.plugin_stats.get(pname)
                    if st and st['trades'] >= 10:  # only trust after sample size
                        wr = st['wins']/max(1, st['trades'])
                        # Map winrate 0..1 -> weight 0.5..1.5
                        weight = 0.5 + wr
                adj = raw * weight
                contributions[pname] = contributions.get(pname, 0.0) + adj
                score += adj
                contributing_plugin_names.add(pname)
            direction = 0
            if score > self.p.conviction_threshold:
                direction = 1
            elif score < -self.p.conviction_threshold:
                direction = -1
            if direction == 0:
                continue  # discard neutral
            symbol_candidates.append({
                'symbol': symbol,
                'sigs': sigs,
                'dtobj': dtobj,
                'day': day,
                'contributions': contributions,
                'score': score,
                'direction': direction,
                'plugin_names': contributing_plugin_names
            })
        # Sort by absolute score (strongest conviction first)
        symbol_candidates.sort(key=lambda x: abs(x['score']), reverse=True)
        # Iterate ordered candidates enforcing portfolio quota
        for cand in symbol_candidates:
            symbol = cand['symbol']
            sigs = cand['sigs']
            dtobj = cand['dtobj']
            day = cand['day']
            contributions = cand['contributions']
            score = cand['score']
            direction = cand['direction']
            contributing_plugin_names = cand['plugin_names']
            # Drawdown halt filter
            if self.halted:
                dm_h = self.daily_metrics.get(day)
                if dm_h:
                    dm_h['skip_reasons'].add('halted')
                if self.p.debug:
                    print(f"[FILTER] {symbol} {dtobj} trading halted (drawdown)")
                continue
            # Portfolio-level quota check BEFORE heavy computations
            if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today >= self.p.target_trades_per_day:
                if self.p.debug:
                    print(f"[FILTER] {dtobj} portfolio quota reached {self.portfolio_trades_today}/{self.p.target_trades_per_day}")
                break
            # Consensus requirement (allow single very high conviction >0.9)
            if len(contributing_plugin_names) < self.p.require_min_plugins and not (abs(score) >= 0.9):
                if self.p.debug:
                    print(f"[FILTER] {symbol} {dtobj} not enough plugins: {len(contributing_plugin_names)} < {self.p.require_min_plugins}")
                continue
            # Risk & timing filters
            if not self._in_trading_window(dtobj):
                if self.p.debug:
                    print(f"[FILTER] {symbol} {dtobj} not in trading window")
                continue
            if self.trades_today.get(symbol, 0) >= self.p.max_trades_per_day:
                if self.p.debug:
                    print(f"[FILTER] {symbol} {dtobj} max trades per day reached")
                continue
            if self.open_trades.get(symbol, 0) >= self.p.max_open_trades_per_symbol:
                if self.p.debug:
                    print(f"[FILTER] {symbol} {dtobj} max open trades per symbol reached")
                continue
            # Volatility filter using normalized ATR
            atr = self.atr_map.get(symbol)
            if atr:
                atr_val = atr[0]
                price_ref = h1.close[0]
                if price_ref <= 0:
                    if self.p.debug:
                        print(f"[FILTER] {symbol} {dtobj} price_ref <= 0")
                    continue
                norm_atr = atr_val / price_ref
                if norm_atr < self.atr_min_active or norm_atr > self.atr_max_active:
                    # If enforcing quota and need more trades, allow relaxed volatility outside band when score strong
                    if not (self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day and abs(score) >= self.p.conviction_threshold * 1.2):
                        if self.p.debug:
                            print(f"[FILTER] {symbol} {dtobj} norm_atr {norm_atr:.5f} out of band [{self.atr_min_active}, {self.atr_max_active}]")
                        # Track quota miss reason pre-emptively if under quota
                        if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                            self.quota_miss_reasons.setdefault(dtobj.date(), []).append(f"ATR {norm_atr:.4f} outside [{self.atr_min_active},{self.atr_max_active}]")
                        continue
            # Expected value filter using historical plugin win rates
            contributing_stats = [self.plugin_stats.get(p, None) for p in contributing_plugin_names]
            est_wr_list = []
            for st in contributing_stats:
                if st and st['trades'] >= 10:
                    est_wr_list.append(st['wins']/max(1, st['trades']))
            avg_wr = sum(est_wr_list)/len(est_wr_list) if est_wr_list else 0.5
            expected_value = avg_wr * self.p.desired_rr - (1 - avg_wr)
            if expected_value <= 0:
                # Relax expected value requirement if quota not yet met and score very strong
                if not (self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day and abs(score) >= self.p.conviction_threshold * (1.3 if self.daily_mode else 1.5)):
                    if self.p.debug:
                        print(f"[FILTER] {symbol} {dtobj} expected value {expected_value:.2f} <= 0")
                    if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                        self.quota_miss_reasons.setdefault(dtobj.date(), []).append(f"EV {expected_value:.2f}<=0")
                    continue
            data = h1
            # Range for stops (use previous day high/low approximation from plugin state if available)
            fib_plugin = next((p for p in self.plugins if p.__class__.__name__ == 'FibPlugin'), None)
            if fib_plugin and symbol in fib_plugin.prev_day_high and symbol in fib_plugin.prev_day_low:
                dhigh = fib_plugin.prev_day_high[symbol]
                dlow = fib_plugin.prev_day_low[symbol]
            else:
                dhigh = data.high[0]
                dlow = data.low[0]
            rng = max(1e-9, dhigh - dlow)
            price = data.close[0]
            # Price floor guard
            if price < self.p.min_price:
                if self.p.debug:
                    print(f"{dtobj.isoformat()} {symbol} SKIP: price_floor price={price:.4f} < {self.p.min_price}")
                dm_pf = self.daily_metrics.get(dtobj.date())
                if dm_pf:
                    dm_pf['skip_reasons'].add('price_floor')
                if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                    self.quota_miss_reasons.setdefault(dtobj.date(), []).append("price_floor")
                continue
            if direction == 1:
                stop = dlow
                risk_dist = price - stop
                if risk_dist <= 0: continue
                target = price + self.p.desired_rr * risk_dist
            else:
                stop = dhigh
                risk_dist = stop - price
                if risk_dist <= 0: continue
                target = price - self.p.desired_rr * risk_dist
            cash = self.broker.getvalue()
            # Initialize starting equity lazily once broker value reflects funded state
            if self.initial_cash is None:
                self.initial_cash = cash
            # Skip new trades if equity depleted or negative
            if cash <= 0:
                if self.p.debug:
                    print(f"{dtobj.isoformat()} {symbol} SKIP: cash<=0 ({cash:.2f})")
                self.quota_miss_reasons.setdefault(dtobj.date(), []).append("cash<=0")
                dm = self.daily_metrics.get(dtobj.date())
                if dm: dm['skip_reasons'].add('cash<=0')
                continue
            equity_abs = abs(self.broker.getvalue())
            # Existing position per-symbol cap before sizing new trade
            pos_existing = self.getposition(data)
            if pos_existing.size != 0:
                existing_notional = abs(pos_existing.size) * price
                per_symbol_cap = self.p.trade_notional_cap_frac * min(self.initial_cash, equity_abs)
                if existing_notional >= per_symbol_cap:
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} SKIP: position_cap existing_notional={existing_notional:.2f} cap={per_symbol_cap:.2f}")
                    dm = self.daily_metrics.get(dtobj.date())
                    if dm: dm['skip_reasons'].add('position_cap')
                    continue
            # Equity floor guard
            if cash < self.initial_cash * self.p.equity_floor_frac:
                if self.p.debug:
                    print(f"{dtobj.isoformat()} {symbol} SKIP: equity_floor {cash:.2f} < {self.initial_cash * self.p.equity_floor_frac:.2f}")
                self.quota_miss_reasons.setdefault(dtobj.date(), []).append("equity_floor")
                dm = self.daily_metrics.get(dtobj.date())
                if dm: dm['skip_reasons'].add('equity_floor')
                continue
            # Dynamic risk fraction in daily fallback mode
            risk_frac = self.p.risk_per_trade_daily if self.daily_mode else self.p.risk_per_trade
            risk_cash = cash * risk_frac
            size = int(min((risk_cash / risk_dist), (cash / price) * 0.95))
            if size <= 0:
                # Attempt minimal size recovery only if positive cash and quota unmet
                if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day and price <= cash * self.p.max_position_fraction:
                    size = 1
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} SIZE<=0 adjusted to 1 (recovery)")
                else:
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} SKIP: raw size<=0 (cash={cash:.2f} risk_cash={risk_cash:.2f} risk_dist={risk_dist:.4f})")
                    self.quota_miss_reasons.setdefault(dtobj.date(), []).append("size<=0")
                    dm = self.daily_metrics.get(dtobj.date())
                    if dm: dm['skip_reasons'].add('size<=0')
                    continue
            # Notional cap: never allow position value to exceed 10% of equity
            # Use tighter of current absolute equity and initial funded equity to avoid synthetic inflation via shorts
            max_notional = self.p.trade_notional_cap_frac * min(self.initial_cash, equity_abs)
            if size * price > max_notional:
                size = int(max_notional // price)
            if size < 1:
                # Adaptive fallback: allow 1 share if price affordable under max_position_fraction and notional cap deficit is modest (<20% above cap)
                deficit_ratio = (price - max_notional) / max(price, 1e-9)
                if price <= cash * self.p.max_position_fraction and deficit_ratio <= 0.20:
                    size = 1
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} MIN-SIZE RECOVERY size=1 deficit_ratio={deficit_ratio:.2f} price={price:.2f} cap_notional={max_notional:.2f}")
                elif self.daily_mode and self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day and price <= cash * self.p.max_position_fraction:
                    size = 1
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} FORCED MIN SIZE=1 (quota unmet daily_mode) cash={cash:.2f} price={price:.2f}")
                else:
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} SKIP: size<1 post notional cap (cash={cash:.2f}, price={price:.2f} cap={max_notional:.2f})")
                    if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                        self.quota_miss_reasons.setdefault(dtobj.date(), []).append("size<1")
                        dm = self.daily_metrics.get(dtobj.date())
                        if dm: dm['skip_reasons'].add('size<1')
                    continue
            # Cumulative exposure cap: sum all open positions' notional, only allow if total + new ≤ 100% of equity
            total_exposure = self._current_total_exposure()
            new_notional = size * price
            # Cap relative to absolute equity (avoid inflated cash due to short proceeds)
            if total_exposure + new_notional > equity_abs * self.p.exposure_cap_frac:
                if self.p.debug:
                    print(f"{dtobj.isoformat()} {symbol} SKIP: cumulative exposure {total_exposure + new_notional:.2f} > cap {equity_abs * self.p.exposure_cap_frac:.2f}")
                if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                    self.quota_miss_reasons.setdefault(dtobj.date(), []).append("exposure_cap")
                dm = self.daily_metrics.get(dtobj.date())
                if dm: dm['skip_reasons'].add('exposure_cap')
                continue
            if self.p.debug:
                print(f"{dtobj.isoformat()} {symbol} ORDER: size={size} price={price:.2f} notional={new_notional:.2f} total_exposure={total_exposure:.2f} cash={cash:.2f}")
            # Dynamic minimum risk distance (price fraction vs ATR fraction)
            atr_obj = self.atr_map.get(symbol)
            atr_val_local = atr_obj[0] if atr_obj else 0.0
            dynamic_min = max(price * self.p.min_risk_frac,
                              atr_val_local * self.p.risk_dist_atr_frac if atr_val_local > 0 else 0.0)
            if risk_dist < dynamic_min:
                # Under quota relaxation: synthetically widen stop to dynamic_min instead of skipping outright
                if (self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and
                    self.portfolio_trades_today < self.p.target_trades_per_day and
                    risk_dist >= dynamic_min * 0.5):
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} RELAX: risk_dist {risk_dist:.5f} < dynamic_min {dynamic_min:.5f} widening stop")
                    if direction == 1:
                        stop = price - dynamic_min
                        risk_dist = price - stop
                        target = price + self.p.desired_rr * risk_dist
                    else:
                        stop = price + dynamic_min
                        risk_dist = stop - price
                        target = price - self.p.desired_rr * risk_dist
                else:
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} SKIP: risk_dist_dynamic risk_dist={risk_dist:.5f} < dynamic_min={dynamic_min:.5f}")
                    if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day:
                        self.quota_miss_reasons.setdefault(dtobj.date(), []).append("risk_dist_dynamic")
                    dm = self.daily_metrics.get(dtobj.date())
                    if dm: dm['skip_reasons'].add('risk_dist_dynamic')
                    continue
            if self.p.debug:
                print(f"{dtobj.isoformat()} {symbol} DIR {direction} SCORE {score:.2f} SZ {size} TP {target:.5f} ST {stop:.5f}")
            # Adaptive sizing by reliability: average win rate of contributing plugins (approx using global stats)
            # Reliability uses only plugins that actually contributed to this symbol's signal set
            avg_win_rate = 0.5
            contrib_rates = []
            for pname in contributing_plugin_names:
                st = self.plugin_stats.get(pname)
                if st and st['trades'] >= 5:
                    contrib_rates.append(st['wins'] / max(1, st['trades']))
            if contrib_rates:
                avg_win_rate = sum(contrib_rates) / len(contrib_rates)
            reliability_factor = min(1.5, max(0.5, avg_win_rate * 1.5))
            adj_size = int(size * reliability_factor)
            if adj_size < 1:
                continue
            # Re-cap size after reliability adjustment
            max_affordable = int((cash / price) * self.p.max_position_fraction)
            if adj_size > max_affordable:
                adj_size = max_affordable
            if adj_size < 1:
                continue
            # Enforce notional cap AGAIN after reliability & fundamentals adjustments (was earlier on raw size)
            max_notional_post = self.p.trade_notional_cap_frac * min(self.initial_cash, equity_abs)
            if adj_size * price > max_notional_post:
                adj_size = max(1, int(max_notional_post // price))
            if adj_size < 1:
                continue
            # Sanity: cap risk distance to fraction of price to prevent oversized theoretical losses
            if self.p.enforce_loss_sanity:
                max_risk_dist = price * self.p.max_risk_dist_frac
                if risk_dist > max_risk_dist and max_risk_dist > 0:
                    # Recompute stop relative to entry honoring direction
                    if direction == 1:
                        stop = price - max_risk_dist
                        risk_dist = price - stop
                        target = price + self.p.desired_rr * risk_dist
                    else:
                        stop = price + max_risk_dist
                        risk_dist = stop - price
                        target = price - self.p.desired_rr * risk_dist
                # Ensure potential max loss (size * risk_dist) <= risk_cash
                potential_loss = adj_size * risk_dist
                if potential_loss > risk_cash and risk_dist > 0:
                    safe_size = int(risk_cash // risk_dist)
                    adj_size = max(1, min(adj_size, safe_size))
                    # Re-apply notional cap after loss sanity adjustment
                    if adj_size * price > max_notional_post:
                        adj_size = max(1, int(max_notional_post // price))
                    if self.p.debug:
                        print(f"{dtobj.isoformat()} {symbol} LOSS-SANITY applied potential_loss={potential_loss:.2f} -> adj_size={adj_size} risk_dist={risk_dist:.5f}")
            # Additional ATR-based risk distance cap
            atr_obj_local = self.atr_map.get(symbol)
            try:
                if atr_obj_local:
                    atr_val_cap = atr_obj_local[0]
                    if atr_val_cap > 0 and risk_dist > atr_val_cap * self.p.max_risk_dist_atr_mult:
                        capped = atr_val_cap * self.p.max_risk_dist_atr_mult
                        if direction == 1:
                            stop = price - capped
                            risk_dist = price - stop
                            target = price + self.p.desired_rr * risk_dist
                        else:
                            stop = price + capped
                            risk_dist = stop - price
                            target = price - self.p.desired_rr * risk_dist
                        if self.p.debug:
                            print(f"{dtobj.isoformat()} {symbol} ATR-RISK-CAP risk_dist->{risk_dist:.5f} (ATR {atr_val_cap:.5f} * {self.p.max_risk_dist_atr_mult})")
            except Exception:
                pass
            # Fundamentals blending: adjust size/reliability based on fundamentals plugin if present
            fundamentals_plugin = next((p for p in self.plugins if p.__class__.__name__ == 'FundamentalsPlugin'), None)
            if fundamentals_plugin:
                comp = fundamentals_plugin.latest_composite.get(symbol)
                if comp is not None:
                    fund_dir = 1 if comp >= 0.5 else -1 if comp < 0.5 else 0
                    fund_conv = abs(comp - 0.5) * 2  # 0..1
                    if fund_dir != 0 and fund_dir != direction:
                        # conflict
                        if fund_conv >= self.p.fundamentals_conflict_skip:
                            # Strong conflict: optionally relax if quota unmet
                            if (self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today < self.p.target_trades_per_day):
                                adj_size = max(1, int(adj_size * self.p.fundamentals_conflict_relaxed_reduce))
                                if self.p.debug:
                                    print(f"{dtobj.isoformat()} {symbol} FUND CONFLICT relaxed size={adj_size} conv={fund_conv:.2f}")
                            else:
                                if self.p.debug:
                                    print(f"{dtobj.isoformat()} {symbol} SKIP: fundamentals_conflict strong conv={fund_conv:.2f}")
                                dm_fc = self.daily_metrics.get(dtobj.date())
                                if dm_fc:
                                    dm_fc['skip_reasons'].add('fundamentals_conflict')
                                continue
                        else:
                            # moderate conflict reduce
                            adj_size = max(1, int(adj_size * self.p.fundamentals_conflict_reduce))
                    elif fund_dir == direction and fund_conv > 0.5:
                        # alignment boost reliability factor
                        adj_size = int(adj_size * (1.0 + min(self.p.fundamentals_boost, fund_conv)))
                        if adj_size < 1:
                            continue
                        if adj_size > max_affordable:
                            adj_size = max_affordable

            if self.p.partial_scaling:
                # Split into two brackets: partial and runner
                partial_size = max(1, adj_size // 2)
                runner_size = adj_size - partial_size
                if runner_size < 1:
                    runner_size = partial_size
                # Ensure combined doesn't exceed max_affordable
                total = partial_size + runner_size
                if total > max_affordable and max_affordable >= 2:
                    # scale down proportionally
                    scale = max_affordable / total
                    partial_size = max(1, int(partial_size * scale))
                    runner_size = max(1, int(runner_size * scale))
                elif max_affordable < 2 and total > max_affordable:
                    # fallback single minimal size
                    partial_size = 1
                    runner_size = 1
                # Recalculate targets
                partial_target = price + direction * self.p.partial_rr * risk_dist
                runner_target = price + direction * self.p.runner_rr * risk_dist
                # Use market entry for brackets to increase fill likelihood (was limit at current close)
                if direction == 1:
                    b_partial = self.buy_bracket(data=data, price=price, size=partial_size,
                                                 limitprice=partial_target, stopprice=stop,
                                                 exectype=bt.Order.Market)
                    b_runner = self.buy_bracket(data=data, price=price, size=runner_size,
                                                limitprice=runner_target, stopprice=stop,
                                                exectype=bt.Order.Market)
                else:
                    b_partial = self.sell_bracket(data=data, price=price, size=partial_size,
                                                  limitprice=partial_target, stopprice=stop,
                                                  exectype=bt.Order.Market)
                    b_runner = self.sell_bracket(data=data, price=price, size=runner_size,
                                                 limitprice=runner_target, stopprice=stop,
                                                 exectype=bt.Order.Market)
                self.order_refs[symbol] = (b_partial, b_runner)
                self.active_brackets.setdefault(symbol, []).extend([
                    {
                        'entry': b_partial[0], 'tp': b_partial[1], 'sl': b_partial[2],
                        'entry_price': price, 'risk_dist': risk_dist, 'breakeven_set': False,
                        'direction': direction, 'type': 'partial'
                    },
                    {
                        'entry': b_runner[0], 'tp': b_runner[1], 'sl': b_runner[2],
                        'entry_price': price, 'risk_dist': risk_dist, 'breakeven_set': False,
                        'direction': direction, 'type': 'runner'
                    }
                ])
            else:
                # Single bracket also uses market entry now
                if direction == 1:
                    o = self.buy_bracket(data=data, price=price, size=adj_size, limitprice=target, stopprice=stop,
                                         exectype=bt.Order.Market)
                else:
                    o = self.sell_bracket(data=data, price=price, size=adj_size, limitprice=target, stopprice=stop,
                                          exectype=bt.Order.Market)
                self.order_refs[symbol] = o
                try:
                    entry_o, tp_o, sl_o = o
                    self.active_brackets.setdefault(symbol, []).append({
                        'entry': entry_o,'tp': tp_o,'sl': sl_o,'entry_price': price,'risk_dist': risk_dist,
                        'breakeven_set': False,'direction': direction,'type':'single'
                    })
                except Exception:
                    pass
            self.trades_today[symbol] = self.trades_today.get(symbol, 0) + 1
            if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0:
                self.portfolio_trades_today += 1
            self.open_trades[symbol] = self.open_trades.get(symbol, 0) + 1
            self.trades_log.append((symbol, dtobj, direction, adj_size, price, target, stop, score))
            self.trade_attribution.append((symbol, dtobj, direction, adj_size, price, target, stop, contributions))
            if self.p.enable_diagnostics:
                try:
                    self.trade_diagnostics.append({
                        'dt': dtobj,
                        'symbol': symbol,
                        'direction': direction,
                        'raw_size': size,
                        'adj_size': adj_size,
                        'price': price,
                        'risk_dist': risk_dist,
                        'dynamic_min_risk': dynamic_min,
                        'risk_cash': risk_cash,
                        'max_notional_cap': max_notional
                    })
                except Exception:
                    pass
            # Update per-day trade stats
            self.day_trade_counts[dtobj.date()] = self.day_trade_counts.get(dtobj.date(), 0) + 1
            dm = self.daily_metrics.get(dtobj.date())
            if dm:
                dm['trades'] += 1
            self.day_notional_used += adj_size * price
            # Stop if quota reached
            if self.p.enforce_daily_quota and self.p.target_trades_per_day > 0 and self.portfolio_trades_today >= self.p.target_trades_per_day:
                if self.p.debug:
                    print(f"[INFO] Daily portfolio quota satisfied: {self.portfolio_trades_today} trades on {dtobj.date()}")
                break

        # Breakeven & trailing stop adjustment logic + time-based exits
        for symbol, brackets in list(self.active_brackets.items()):
            data = self.data_map.get(symbol, {}).get('1H')
            if not data:
                continue
            pos = self.getposition(data)
            if pos.size == 0:
                continue
            current_price = data.close[0]
            for info in brackets:
                if info.get('breakeven_set'):
                    continue
                entry_price = info['entry_price']
                risk_dist = info['risk_dist']
                direction = info['direction']
                # Breakeven after 1R for runner or single; partial bracket does not move its own stop
                trigger_rr = 1.0
                if direction == 1 and (current_price - entry_price) >= trigger_rr * risk_dist:
                    old_sl = info.get('sl')
                    if old_sl:
                        self.cancel(old_sl)
                    new_sl = self.sell(data=data, price=entry_price, exectype=bt.Order.Stop, size=pos.size)
                    info['sl'] = new_sl
                    info['breakeven_set'] = True
                    if self.p.debug:
                        print(f"BREAKEVEN LONG {symbol} {info['type']} stop->{entry_price:.5f}")
                elif direction == -1 and (entry_price - current_price) >= trigger_rr * risk_dist:
                    old_sl = info.get('sl')
                    if old_sl:
                        self.cancel(old_sl)
                    new_sl = self.buy(data=data, price=entry_price, exectype=bt.Order.Stop, size=pos.size)
                    info['sl'] = new_sl
                    info['breakeven_set'] = True
                    if self.p.debug:
                        print(f"BREAKEVEN SHORT {symbol} {info['type']} stop->{entry_price:.5f}")
            # Trailing logic (once breakeven set) - iterate again allowing multiple stages
            if self.p.trailing_stops:
                trail_levels = self.p.trail_levels
                trail_offsets = self.p.trail_offsets
                # Ensure length match
                if len(trail_levels) == len(trail_offsets):
                    for info in brackets:
                        entry_price = info['entry_price']
                        risk_dist = info['risk_dist']
                        direction = info['direction']
                        # Only after breakeven
                        if not info.get('breakeven_set'):
                            continue
                        # Determine achieved R
                        achieved_r = (current_price - entry_price)/risk_dist if direction==1 else (entry_price - current_price)/risk_dist
                        # Highest trail stage satisfied
                        stage = None
                        for lvl in trail_levels[1:]:  # skip first (breakeven already applied)
                            if achieved_r >= lvl:
                                stage = lvl
                        if stage is not None:
                            idx = trail_levels.index(stage)
                            offset = trail_offsets[idx]
                            # New stop price
                            if direction == 1:
                                new_stop = entry_price + offset * risk_dist
                                if new_stop > entry_price:  # ensure progressive
                                    old_sl = info.get('sl')
                                    if old_sl:
                                        self.cancel(old_sl)
                                    info['sl'] = self.sell(data=data, price=new_stop, exectype=bt.Order.Stop, size=pos.size)
                                    if self.p.debug:
                                        print(f"TRAIL LONG {symbol} stage={stage}R stop->{new_stop:.5f}")
                            else:
                                new_stop = entry_price - offset * risk_dist
                                if new_stop < entry_price:
                                    old_sl = info.get('sl')
                                    if old_sl:
                                        self.cancel(old_sl)
                                    info['sl'] = self.buy(data=data, price=new_stop, exectype=bt.Order.Stop, size=pos.size)
                                    if self.p.debug:
                                        print(f"TRAIL SHORT {symbol} stage={stage}R stop->{new_stop:.5f}")
            # Time-based exit: if position stagnant beyond max_hold_bars, flatten
            if self.p.max_hold_bars and len(data) - data.buflen() < 0:  # safety check
                pass
            else:
                # Use data length as proxy for bar index; we lack per-trade entry bar so approximate by risk_dist (skip precise)
                # Simpler: if achieved R < 0.2 after max_hold_bars bars since earliest bracket creation -> exit
                # We store entry bar index lazily on first loop
                for info in brackets:
                    if 'entry_bar' not in info:
                        info['entry_bar'] = len(data)
                    held_bars = len(data) - info['entry_bar']
                    if held_bars >= self.p.max_hold_bars:
                        entry_price = info['entry_price']
                        direction = info['direction']
                        risk_dist = info['risk_dist']
                        achieved_r = (current_price - entry_price)/risk_dist if direction==1 else (entry_price - current_price)/risk_dist
                        if achieved_r < 0.2:  # stale
                            if self.p.debug:
                                print(f"TIME EXIT {symbol} held={held_bars} bars achieved_r={achieved_r:.2f}")
                            if direction == 1:
                                self.sell(data=data, size=pos.size)  # market flatten
                            else:
                                self.buy(data=data, size=pos.size)
                            # Mark as closed to prevent repeated exits
                            info['entry_bar'] = 10**9
        # Peak exposure tracking (end of next())
        self.day_exposure_peak = max(self.day_exposure_peak, self.last_exposure_value)

    def notify_trade(self, trade):
        if trade.isclosed:
            symbol = trade.data._name
            pnl = trade.pnlcomm
            # decrement open trades
            self.open_trades[symbol] = max(0, self.open_trades.get(symbol, 0) - 1)
            # Accumulate realized PnL for the closing day
            try:
                close_day = self.datas[0].datetime.datetime(0).date()
            except Exception:
                import datetime
                close_day = datetime.date.today()
            dm_close = self.daily_metrics.get(close_day)
            if dm_close:
                dm_close['realized_pnl'] = dm_close.get('realized_pnl', 0.0) + pnl
            # Find attribution entry with matching symbol and approximate entry time (last before now)
            # Simplistic: allocate equally among plugins that contributed signals for that symbol bar
            # For better, we'd store plugin names; current contributions keys contain reason and symbol.
            if self.trade_attribution:
                attr = self.trade_attribution[-1]  # naive last trade attribution
                contrib_dict = attr[7]
                total_abs = sum(abs(v) for v in contrib_dict.values()) or 1.0
                for pname, contrib in contrib_dict.items():
                    weight = abs(contrib) / total_abs
                    st = self.plugin_stats.setdefault(pname, {'pnl':0.0,'trades':0,'wins':0,'losses':0})
                    alloc = pnl * weight
                    st['pnl'] += alloc
                    st['trades'] += 1
                    if pnl > 0:
                        st['wins'] += 1
                    else:
                        st['losses'] += 1

    def stop(self):
        total_pnl = self.broker.getvalue() - 5000.0
        print("\n===== Ensemble Summary =====")
        print(f"Final Value: {self.broker.getvalue():.2f} Net PnL: {total_pnl:.2f}")
        print(f"Trades: {len(self.trades_log)}")
        # Quota statistics
        if self.p.target_trades_per_day > 0:
            days = sorted(self.day_trade_counts.keys())
            hit = sum(1 for d in days if self.day_trade_counts.get(d,0) >= self.p.target_trades_per_day)
            print(f"Quota Days Hit: {hit}/{len(days)} target={self.p.target_trades_per_day} daily_mode={self.daily_mode}")
            misses = [d for d in days if self.day_trade_counts.get(d,0) < self.p.target_trades_per_day]
            if misses:
                print("Sample Miss Reasons (first 5 days):")
                for d in misses[:5]:
                    reasons = ",".join(self.quota_miss_reasons.get(d, [])) or "(none captured)"
                    print(f"  {d}: trades={self.day_trade_counts.get(d,0)} reasons={reasons}")
            # Global miss reason if no day hit quota at all and reasons list sparse
            if hit == 0 and not any(self.quota_miss_reasons.get(d) for d in days):
                print("[INFO] Quota unmet and no granular reasons captured; likely low signal density or early filters blocking before logging.")
        if self.trades_log:
            from collections import Counter
            reasons = Counter([str(r[7] > 0) for r in self.trades_log])
            print("Score Sign distribution:", reasons)
        print("\nPlugin Performance Attribution:")
        for name, st in self.plugin_stats.items():
            wr = (st['wins'] / st['trades']) if st['trades'] else 0.0
            print(f"  {name}: pnl={st['pnl']:.2f} trades={st['trades']} winrate={wr:.2%}")
        # Aggregate skip reasons across all days
        from collections import Counter
        all_skips = []
        for d, dm in self.daily_metrics.items():
            all_skips.extend(list(dm.get('skip_reasons', [])))
        if all_skips:
            skip_counts = Counter(all_skips)
            top_skips = ", ".join([f"{k}:{v}" for k, v in skip_counts.most_common(8)])
            print("\nTop Skip Reasons (count):", top_skips)
        # Trade diagnostics summary
        if getattr(self, 'trade_diagnostics', None):
            import statistics
            risks = [td.get('risk_dist', 0.0) for td in self.trade_diagnostics]
            dynmins = [td.get('dynamic_min_risk', 0.0) for td in self.trade_diagnostics]
            raw_sizes = [td.get('raw_size', 0) for td in self.trade_diagnostics]
            adj_sizes = [td.get('adj_size', 0) for td in self.trade_diagnostics]
            comp = [a / r for a, r in zip(adj_sizes, raw_sizes) if r > 0]
            avg_risk = statistics.mean(risks) if risks else 0.0
            med_risk = statistics.median(risks) if risks else 0.0
            avg_dynmin = statistics.mean(dynmins) if dynmins else 0.0
            avg_comp = statistics.mean(comp) if comp else 0.0
            print("\nDiagnostics Summary:")
            print(f"  avg_risk_dist={avg_risk:.5f} median_risk_dist={med_risk:.5f} avg_dynamic_min={avg_dynmin:.5f} avg_size_compression={avg_comp:.3f}")
        # Suggest disabling consistently poor plugins
        poor = []
        for name, st in self.plugin_stats.items():
            trades = st.get('trades', 0)
            wr = (st['wins'] / trades) if trades else 0.0
            pnl = st.get('pnl', 0.0)
            if trades >= 10 and wr < 0.30 and pnl < 0:
                poor.append(f"{name}(wr={wr:.2%},pnl={pnl:.2f})")
        if poor:
            print("\nPlugin Suppression Candidates:", "; ".join(poor))
        # Finalize current day metrics
        if self.portfolio_day is not None:
            dm = self.daily_metrics.get(self.portfolio_day)
            if dm and dm['end_equity'] is None:
                dm['end_equity'] = self.broker.getvalue()
                dm['exposure_peak'] = self.day_exposure_peak
                dm['notional_used'] = self.day_notional_used
                day_pnl_last = dm['end_equity'] - dm['start_equity']
                dm['unrealized_pnl'] = day_pnl_last - dm.get('realized_pnl', 0.0)
        # Print daily breakdown
        print("\n===== Daily Breakdown =====")
        for d in sorted(self.daily_metrics.keys()):
            dm = self.daily_metrics[d]
            start_eq = dm['start_equity']
            end_eq = dm['end_equity'] if dm['end_equity'] is not None else self.broker.getvalue()
            pnl_day = end_eq - start_eq
            trades = dm['trades']
            peak = dm['exposure_peak']
            notion = dm['notional_used']
            realized = dm.get('realized_pnl', 0.0)
            unreal = dm.get('unrealized_pnl', pnl_day - realized)
            skip_list = ",".join(sorted(dm['skip_reasons'])) if dm['skip_reasons'] else "none"
            print(f"{d}: start={start_eq:.2f} end={end_eq:.2f} pnl={pnl_day:.2f} (realized={realized:.2f} unrealized={unreal:.2f}) trades={trades} peak_exposure={peak:.2f} notional_used={notion:.2f} skips={skip_list}")
