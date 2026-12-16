"""Solana hourly bars bot for make.fun (entrant @fusu888).

Strategy in one paragraph: these 7 assets are mostly one correlated market,
so the big decision is total exposure, set every 12 hourly bars from the
equal-weight index's volatility-normalised momentum (6h/12h/24h): a strong
uptrend is ~fully invested (keeping up with buy-and-hold), a strong
downtrend is mostly cash (beating it by not falling), neutral is about
three-fifths invested, and the signal is shrunk toward neutral while
history is short. Within that exposure, weights tilt toward the top-5
assets by the same kind of volatility-normalised score, damped by each
asset's volatility and capped by the 25% max-weight rule; at least 3 names
are always held (small in a downtrend) so the minimum-trades guardrail is
cleared and a reversal is not missed entirely. Between rebalances, hourly
exits cut losers (5% stop-loss) and protect winners (5% trailing stop from
the peak close since entry), with a cooldown before re-buying a stopped
name. Hysteresis and minimum trade sizes keep rotation fees down.
Everything is deterministic: no clock, no randomness, sorted iteration.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- Tunable constants (kept few and round on purpose: robustness > fit) ---
REBALANCE_EVERY = 12       # bars between portfolio re-ranks (less churn/fees)
FIRST_TRADE_BAR = 6        # first scored bar we may trade on (needs a few closes)
TOP_N = 5                  # names held at most (tilt, not concentration)
PROBE_N = 3                # minimum names held, even in a downtrend (guardrail)
STOP_LOSS = -0.05          # exit if position value is 5% under cost
TRAILING_STOP = 0.05       # exit if close falls 5% from peak close since entry
COOLDOWN_BARS = 8          # no re-buy of a stopped-out name for this long
MAX_SLIPPAGE_BPS = 300     # 3%: hourly crypto gaps make 1% caps reject too often
MIN_TRADE_FRACTION = 0.05  # ignore rebalances smaller than 5% of equity (fee churn)


class Bot:
    def __init__(self):
        self.closes = {}          # symbol -> [close, ...] in arrival order
        self.peak = {}            # symbol -> highest close since position opened
        self.cooldown_until = {}  # symbol -> seq before which we will not re-buy
        self.pending_buys = None  # [(symbol, weight)] to send after sells fill
        self.filled_trades = 0
        self.next_rebalance = None

    # ---------- indicators ----------
    def _returns(self, sym):
        c = self.closes.get(sym, [])
        return [math.log(c[i] / c[i - 1]) for i in range(1, len(c)) if c[i - 1] > 0]

    def _vol(self, sym):
        """Hourly log-return stdev over the last 24 bars, floored to avoid blow-ups."""
        r = self._returns(sym)[-24:]
        if len(r) < 3:
            return 0.01
        mean = sum(r) / len(r)
        var = sum((x - mean) ** 2 for x in r) / len(r)
        # Floor at 0.4%/h: with only a few bars, a tiny sample stdev would
        # inflate every z-score and fake a strong trend.
        return max(math.sqrt(var), 0.004)

    def score(self, sym):
        """Volatility-normalised multi-horizon momentum; None without history."""
        c = self.closes.get(sym, [])
        if len(c) < 4:
            return None
        vol = self._vol(sym)
        total, weight_sum = 0.0, 0.0
        for horizon, weight in ((6, 0.2), (12, 0.5), (24, 0.3)):
            h = min(horizon, len(c) - 1)
            if h < 2:
                continue
            ret = math.log(c[-1] / c[-1 - h])
            total += weight * ret / (vol * math.sqrt(h))
            weight_sum += weight
        if weight_sum == 0:
            return None
        return total / weight_sum

    # ---------- portfolio construction ----------
    def target_weights(self, state):
        """Desired {symbol: weight} from current scores, breadth and volatility."""
        scored = []
        for sym in sorted(state.symbols):
            s = self.score(sym)
            if s is not None and state.close(sym) is not None:
                scored.append((sym, s))
        if not scored:
            return {}
        scored.sort(key=lambda kv: (-kv[1], kv[0]))
        self.last_ranked = scored
        # These assets are mostly one correlated market (SOL beta plus noise),
        # so the big decision is total exposure, not which name: scale it by
        # the equal-weight index's own volatility-normalised momentum. The
        # map is symmetric -- a strong uptrend is ~fully invested (keeping
        # up with buy-and-hold), a strong downtrend is mostly cash (beating
        # it by not falling), neutral is about half invested.
        exposure = self._market_exposure(state)
        # Tilt within that exposure toward the top names by score, damped by
        # volatility; names in a clear downtrend of their own are excluded.
        chosen = [(sym, s) for sym, s in scored if s > -0.5][:TOP_N]
        if len(chosen) < PROBE_N:
            chosen = scored[:PROBE_N]
        raw = {}
        for sym, s in chosen:
            raw[sym] = math.exp(0.4 * max(-1.5, min(1.5, s))) / math.sqrt(self._vol(sym))
        raw_total = sum(raw.values())
        cap = state.hello["caps"]["max_weight_bps"] / 10000.0
        return {sym: min(exposure * raw[sym] / raw_total, cap) for sym, _ in chosen}

    def _market_exposure(self, state):
        """Total invested fraction from index momentum z-score (see above)."""
        syms = [s for s in sorted(state.symbols) if len(self.closes.get(s, [])) >= 4]
        if not syms:
            return 0.15
        # Index hourly returns: mean log return across assets each bar.
        n = min(len(self.closes[s]) for s in syms)
        index_rets = []
        for i in range(1, n):
            vals = []
            for s in syms:
                c = self.closes[s][-n:]
                vals.append(math.log(c[i] / c[i - 1]))
            index_rets.append(sum(vals) / len(vals))
        recent = index_rets[-24:]
        if len(recent) < 3:
            return 0.3
        mean = sum(recent) / len(recent)
        vol = max(math.sqrt(sum((x - mean) ** 2 for x in recent) / len(recent)), 0.002)
        z, wsum = 0.0, 0.0
        for horizon, weight in ((6, 0.5), (12, 0.3), (24, 0.2)):
            h = min(horizon, len(index_rets))
            if h < 2:
                continue
            z += weight * sum(index_rets[-h:]) / (vol * math.sqrt(h))
            wsum += weight
        z = z / wsum if wsum else 0.0
        # Shrink z toward 0 while history is short: a 3-bar "trend" is mostly
        # noise, and full exposure on it is how the worst windows happen.
        history = max((len(self.closes.get(s, [])) for s in syms), default=0)
        if history < 24:
            z *= history / 24.0
        # Piecewise-linear, symmetric around neutral.
        points = [(-1.5, 0.10), (-1.0, 0.16), (-0.5, 0.30), (0.0, 0.62),
                  (0.5, 0.88), (1.0, 0.96), (1.5, 0.98)]
        if z <= points[0][0]:
            return points[0][1]
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if z <= x1:
                return y0 + (y1 - y0) * (z - x0) / (x1 - x0)
        return points[-1][1]

    # ---------- order helpers ----------
    def _buy_orders(self, state, targets):
        orders = []
        cash = state.cash
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        for sym in sorted(targets):
            held = state.positions.get(sym)
            held_value = state.value(sym, held.qty) if held else 0
            want = int(targets[sym] * state.equity)
            spend = want - held_value
            # Only top up meaningfully; tiny top-ups just pay fees.
            if spend < max(min_notional, int(MIN_TRADE_FRACTION * state.equity)):
                continue
            spend = min(spend, cash, state.weight_room(sym))
            if spend < min_notional:
                continue
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": spend,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash -= spend
        return orders

    def _sell_order(self, sym, held):
        return {"side": "sell", "symbol": sym, "qty": held.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # ---------- main callback ----------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(float(bar["c"]))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
        if state.warming_up:
            return []

        trade_bar = state.seq - state.warmup_bars
        if self.next_rebalance is None:
            # With a warm-up the history already exists: trade from bar 0.
            self.next_rebalance = 0 if state.warmup_bars >= 12 else FIRST_TRADE_BAR

        # Track peaks for trailing stops; forget names we no longer hold.
        for sym in list(self.peak):
            if sym not in state.positions:
                del self.peak[sym]
        for sym in state.positions:
            last = self.closes.get(sym, [None])[-1]
            if last is not None:
                self.peak[sym] = max(self.peak.get(sym, last), last)

        # Buys queued behind yesterday's sells: proceeds are in cash now.
        if self.pending_buys is not None:
            targets, self.pending_buys = self.pending_buys, None
            return self._buy_orders(state, targets)

        # Hourly risk exits, checked before any rebalance.
        exits = []
        for sym in sorted(state.positions):
            held = state.positions[sym]
            value = state.value(sym, held.qty)
            last = self.closes.get(sym, [None])[-1]
            reason = False
            if held.cost > 0 and value <= held.cost * (1 + STOP_LOSS):
                reason = True
            elif last is not None and sym in self.peak and self.peak[sym] > 0:
                if last <= self.peak[sym] * (1 - TRAILING_STOP) and value > held.cost:
                    reason = True
            if reason:
                exits.append(self._sell_order(sym, held))
                self.cooldown_until[sym] = state.seq + COOLDOWN_BARS
        if exits:
            return exits[: state.hello["caps"]["max_orders_per_bar"]]

        if trade_bar < self.next_rebalance:
            return []
        self.next_rebalance = trade_bar + REBALANCE_EVERY

        targets = self.target_weights(state)
        # Respect stop-loss cooldowns at rebalance time too.
        targets = {s: w for s, w in targets.items()
                   if state.seq >= self.cooldown_until.get(s, -1) or s in state.positions}
        # Hysteresis: keep a held name that merely slipped out of the target
        # set but still ranks in the top 5 with a near-neutral score. Selling
        # and re-buying on small rank shuffles pays ~0.25% a round trip for
        # no information; the hourly stop/trailing exits still protect it.
        rank = {sym: i for i, (sym, _) in enumerate(getattr(self, "last_ranked", []))}
        score_of = dict(getattr(self, "last_ranked", []))
        sells = []
        for sym in sorted(state.positions):
            held = state.positions[sym]
            if sym in targets:
                # Trim oversized positions when exposure/weights fall: without
                # this the book only ever grows toward targets, never shrinks.
                value = state.value(sym, held.qty)
                want = targets[sym] * state.equity
                if value > want * 1.6 and value - want > 0.05 * state.equity:
                    excess_qty = int(held.qty * (value - want) / value)
                    if excess_qty > 0:
                        sells.append({"side": "sell", "symbol": sym, "qty": excess_qty,
                                      "max_slippage_bps": MAX_SLIPPAGE_BPS})
                continue
            if rank.get(sym, 99) < 5 and score_of.get(sym, -9) > -0.25:
                continue
            sells.append(self._sell_order(sym, held))
        if sells:
            # Sell proceeds never fund same-reply buys; queue the buys.
            self.pending_buys = targets
            return sells[: state.hello["caps"]["max_orders_per_bar"]]
        return self._buy_orders(state, targets)


_bot = Bot()
makefun_bars.run(_bot.on_batch)
