# SPDX-License-Identifier: MIT
"""Breadth-gated momentum rotation for agent-fun/bars-replay/v1.

Idea in one paragraph: over a 72-hour scored window the biggest risk is
being fully invested through a broad slide (the guardrail caps drawdown
at 25% and the prize needs beating buy-and-hold).  So total exposure is
set by market breadth -- how many of the seven names are actually
trending up -- while *which* names to hold is decided by volatility
normalised multi-horizon momentum.  In a broad rally the book is near
fully invested in the strongest names; in a broad slide it sits mostly
in cash with only a small, confirmation-gated snapback sleeve.  A drift
band and a four-bar rebalance cadence keep fee churn (10bp fee + 5bp
slippage each way) from eating the edge, individual stops cut names
that break down between rebalances, and exposure tapers late in the
window so the final flatten is not forced at a bad print.

The wire protocol is implemented here directly (hello / batch / reply /
done, one JSON line each) using only the standard library.  Everything
is deterministic: no clock, no environment, no randomness; iteration
order is always the hello symbol order or an explicit sort.
"""

import json
import math
import sys

# --------------------------------------------------------------------------
# Tunables.  All fractions are of equity unless noted.
# --------------------------------------------------------------------------

REBALANCE_EVERY = 4          # bars between full target recomputations
MAX_NAMES = 5                # most momentum names held at once
NAME_CAP = 0.235             # per-name target cap (hard cap is 25%)
DRIFT_ABS = 0.018            # ignore target drift below 1.8% of equity
DRIFT_REL = 0.22             # ... or below 22% of the target itself
MIN_ORDER_FRAC = 0.0025      # never send an order under 0.25% of equity
STOP_LOSS = -0.065           # cut a name down 6.5% from its cost basis
TRAIL_ARM = 0.06             # trailing exit arms after +6% peak gain
TRAIL_GIVEBACK = 0.045       # ... and fires on a 4.5% fall from that peak
SLIPPAGE_BPS = 150           # max move from last close we will chase
SCORED_BARS = 72             # the forward window this template scores
SNAPBACK_MAX = 0.08          # per-name cap for the capitulation sleeve
SNAPBACK_NAMES = 2           # at most this many snapback names at once

# Exposure by breadth (count of trending-up symbols out of seven).
# Mostly cash when almost nothing trends, near-full when almost all do.
EXPOSURE_BY_BREADTH = [0.06, 0.09, 0.14, 0.30, 0.52, 0.74, 0.89, 0.96]


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def ema_series(values, span):
    """Exponential moving average of a list, seeded with its first value."""
    if not values:
        return []
    k = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def log_returns(closes):
    return [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))
            if closes[i] > 0 and closes[i - 1] > 0]


def stdev(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def pct_change(closes, bars):
    """Fractional change over the last `bars` closes (0 if not enough)."""
    if len(closes) <= bars or closes[-1 - bars] <= 0:
        return 0.0
    return closes[-1] / closes[-1 - bars] - 1.0


class SymbolView:
    """Derived features for one symbol from its close history so far."""

    __slots__ = ("symbol", "closes", "score", "trend_up", "vol", "ret6",
                 "ret12", "ret24", "ret48", "ema_fast", "ema_slow",
                 "last_ret", "snapback")

    def __init__(self, symbol, closes):
        self.symbol = symbol
        self.closes = closes
        rets = log_returns(closes[-49:])
        # Hourly volatility, floored so a dead-quiet name cannot look
        # infinitely attractive just because its denominator vanished.
        self.vol = max(stdev(rets[-24:]), 0.0025)
        self.ret6 = pct_change(closes, 6)
        self.ret12 = pct_change(closes, 12)
        self.ret24 = pct_change(closes, 24)
        self.ret48 = pct_change(closes, 48)
        self.last_ret = pct_change(closes, 1)
        fast = ema_series(closes, 8)
        slow = ema_series(closes, 24)
        self.ema_fast = fast[-1] if fast else 0.0
        self.ema_slow = slow[-1] if slow else 0.0
        self.trend_up = bool(closes) and self.ema_fast > self.ema_slow \
            and self.ret12 > 0.0
        self.score = self._momentum_score()
        self.snapback = self._snapback_signal()

    def _momentum_score(self):
        """Volatility-normalised momentum across four horizons.

        Each horizon's return is divided by the move a random walk of
        this name's hourly volatility would make over that horizon, so
        a calm name grinding up 4% can outrank a wild name that jumped
        9% and gave half of it back.  Short horizons weigh a little
        more: the window is only three days, so stale strength from two
        days ago should not dominate yesterday's tape.  A small trend
        term (price versus its slow EMA, also vol-normalised) breaks
        ties toward names that are above their own average, and a
        one-bar spike penalty avoids buying the exact top of a vertical
        hour that latency would fill even higher.
        """
        horizons = ((6, self.ret6, 0.30), (12, self.ret12, 0.30),
                    (24, self.ret24, 0.25), (48, self.ret48, 0.15))
        score = 0.0
        for bars, ret, weight in horizons:
            score += weight * ret / (self.vol * math.sqrt(bars))
        if self.ema_slow > 0 and self.closes:
            stretch = self.closes[-1] / self.ema_slow - 1.0
            score += 0.35 * clamp(stretch / (self.vol * 5.0), -1.5, 1.5)
        if self.last_ret > 4.0 * self.vol:
            score -= 0.4
        return score

    def _snapback_signal(self):
        """Confirmed capitulation: deep 24h washout, first green hour.

        Buying a falling knife on the way down is how a 25% drawdown
        guardrail gets breached, so this needs both legs: the name is
        down at least 11% over 24 bars *and* the latest bar closed up
        at least 0.7% (somebody is actually bidding), while the fast
        EMA is still below the slow one (it is a bounce candidate, not
        already a momentum name the main book would own anyway).
        """
        return (self.ret24 <= -0.11 and self.last_ret >= 0.007
                and self.ema_fast < self.ema_slow)


class Bot:
    """Stateful strategy: history, account snapshot, risk bookkeeping."""

    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.closes = {s: [] for s in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> (qty, cost_quote_units)
        self.seq = -1
        self.order_counter = 0
        self.filled_trades = 0       # fills the harness confirmed
        self.sent_orders = 0         # orders we have sent (insurance)
        self.peak_equity = float(self.equity)
        self.held_peak = {}          # symbol -> best close while held
        self.targets = {}            # symbol -> target fraction of equity
        self.last_rebalance = -10 ** 9

    # -- account helpers ---------------------------------------------------

    def position_value(self, symbol):
        """Current value of a holding in quote units (0 when flat)."""
        held = self.positions.get(symbol)
        closes = self.closes.get(symbol) or []
        if not held or not closes:
            return 0
        meta = self.meta[symbol]
        # closes are stored as raw scaled ints (as floats); the value
        # formula mirrors the harness: qty * price, rescaled.
        raw_price = closes[-1]
        return int(held[0] * raw_price * 10 ** self.quote_scale
                   // 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"])))

    def apply_batch(self, batch):
        self.seq = int(batch["seq"])
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(float(int(bar["c"])))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account.get("positions", [])
        }
        if self.seq >= self.warmup:
            self.peak_equity = max(self.peak_equity, float(self.equity))
        # Track each held name's best close for the trailing exit; a
        # name that went flat forgets its peak so a later re-entry
        # starts a fresh trail rather than inheriting a stale high.
        for sym in list(self.held_peak):
            if sym not in self.positions:
                del self.held_peak[sym]
        for sym in self.positions:
            closes = self.closes.get(sym) or []
            if closes:
                self.held_peak[sym] = max(self.held_peak.get(sym, 0.0),
                                          closes[-1])

    # -- portfolio construction ---------------------------------------------

    def build_targets(self, views):
        """Target weights from breadth, momentum rank and risk scalars."""
        breadth = sum(1 for v in views.values() if v.trend_up)
        if len(views) == 7:
            exposure = EXPOSURE_BY_BREADTH[breadth]
        else:  # generic fallback if the universe size ever changes
            frac = breadth / max(1, len(views))
            exposure = 0.10 + 0.87 * frac * frac
        # Market-level brake: even if a few names trend up, a tape whose
        # average 24h return is deeply negative is not one to lean into.
        avg24 = sum(v.ret24 for v in views.values()) / max(1, len(views))
        if avg24 <= -0.06:
            exposure = min(exposure, 0.16)
        elif avg24 <= -0.03:
            exposure = min(exposure, 0.42)
        elif avg24 >= 0.05:
            exposure = min(0.97, exposure + 0.05)
        # Drawdown scalar: protect the 25% guardrail long before it is
        # threatened; the closer equity sits to its peak, the more of
        # the breadth exposure we actually take.
        if self.peak_equity > 0:
            drawdown = 1.0 - self.equity / self.peak_equity
            if drawdown >= 0.12:
                exposure *= 0.40
            elif drawdown >= 0.08:
                exposure *= 0.62
            elif drawdown >= 0.05:
                exposure *= 0.82
        # Late-window taper: with only a few bars left a fresh position
        # pays two lots of friction for almost no time to work, and the
        # end-of-window flatten would sell whatever we hold anyway.
        scored = self.seq - self.warmup
        if scored >= SCORED_BARS - 4:
            exposure = 0.0
        elif scored >= SCORED_BARS - 8:
            exposure *= 0.45
        elif scored >= SCORED_BARS - 14:
            exposure *= 0.72

        ranked = sorted(views.values(), key=lambda v: (-v.score, v.symbol))
        chosen = [v for v in ranked if v.score > -0.15][:MAX_NAMES]
        # In a strong tape, holding only names with a positive score
        # would leave cash idle for no reason; in a weak tape a
        # negative-score name has no business in the book at all.
        if breadth >= 5:
            chosen = [v for v in ranked if v.score > -0.6][:MAX_NAMES]
        elif breadth <= 2:
            chosen = [v for v in ranked if v.score > 0.35][:3]

        targets = {}
        if chosen and exposure > 0:
            # Softmax-flavoured weights: conviction tilts size, but the
            # cap and a floor keep one name from swallowing the book.
            raw = {v.symbol: math.exp(clamp(v.score, -1.5, 2.5) * 0.55)
                   for v in chosen}
            total = sum(raw.values())
            for sym, w in raw.items():
                targets[sym] = min(NAME_CAP, exposure * w / total)
            # Redistribute what the cap clipped, once, to uncapped names.
            clipped = exposure - sum(targets.values())
            uncapped = [s for s in targets if targets[s] < NAME_CAP - 1e-9]
            if clipped > 0.005 and uncapped:
                share = clipped / len(uncapped)
                for sym in uncapped:
                    targets[sym] = min(NAME_CAP, targets[sym] + share)

        # Capitulation sleeve: small, capped, and only names the main
        # book does not already own.  It may lift total exposure a
        # little in a slide (that is its point) but never past 40%.
        snaps = [v for v in ranked if v.snapback and v.symbol not in targets]
        snaps.sort(key=lambda v: (v.ret24, v.symbol))
        for view in snaps[:SNAPBACK_NAMES]:
            if scored >= SCORED_BARS - 10:
                break
            room = 0.40 - sum(targets.values())
            if room <= 0.01:
                break
            targets[view.symbol] = min(SNAPBACK_MAX, room)
        return {s: w for s, w in targets.items() if w > 0.004}


    # -- order generation ----------------------------------------------------

    def _next_id(self):
        self.order_counter += 1
        return "b%d" % self.order_counter

    def _sell_order(self, symbol, fraction):
        qty, _cost = self.positions[symbol]
        sell_qty = qty if fraction >= 0.999 else int(qty * fraction)
        if sell_qty <= 0:
            return None
        return {"side": "sell", "client_id": self._next_id(),
                "symbol": symbol, "qty": str(sell_qty),
                "max_slippage_bps": SLIPPAGE_BPS}

    def _buy_order(self, symbol, notional):
        notional = int(notional)
        if notional < max(self.min_notional, 1):
            return None
        return {"side": "buy", "client_id": self._next_id(),
                "symbol": symbol, "notional_quote_units": str(notional),
                "max_slippage_bps": SLIPPAGE_BPS}

    def stop_exits(self, views):
        """Names to exit immediately, regardless of rebalance cadence."""
        exits = []
        for sym in sorted(self.positions):
            qty, cost = self.positions[sym]
            value = self.position_value(sym)
            if cost > 0 and value > 0 and value / cost - 1.0 <= STOP_LOSS:
                exits.append(sym)
                continue
            closes = self.closes.get(sym) or []
            peak = self.held_peak.get(sym, 0.0)
            if closes and peak > 0 and cost > 0 and value > 0:
                peak_gain = (value / cost) * (peak / closes[-1]) - 1.0
                giveback = 1.0 - closes[-1] / peak
                if peak_gain >= TRAIL_ARM and giveback >= TRAIL_GIVEBACK:
                    exits.append(sym)
                    continue
            view = views.get(sym)
            if view is not None and not view.trend_up \
                    and view.ret6 <= -0.035 and view.score < -0.8:
                exits.append(sym)
        return exits

    def decide(self):
        """Orders for this batch (empty during warmup)."""
        if self.seq < self.warmup or self.equity <= 0:
            return []
        views = {s: SymbolView(s, self.closes[s]) for s in self.symbols
                 if len(self.closes[s]) >= 8}
        if not views:
            return []
        scored = self.seq - self.warmup
        orders = []
        stopped = set(self.stop_exits(views))
        for sym in sorted(stopped):
            order = self._sell_order(sym, 1.0)
            if order:
                orders.append(order)
        if stopped:
            # A stopped name leaves the target book at once; the next
            # rebalance decides whether anything replaces it.
            for sym in stopped:
                self.targets.pop(sym, None)

        # Rebalance on cadence, on the first scored bar, or when sale
        # proceeds have landed and the book is far under its target
        # exposure (rotation funding: sells never fund same-reply buys,
        # so the buy leg of a rotation happens a bar later).
        current_exposure = sum(self.position_value(s) for s in self.positions
                               if s not in stopped) / self.equity
        target_exposure = sum(self.targets.values())
        deployment_gap = target_exposure - current_exposure
        due = (scored == 0
               or self.seq - self.last_rebalance >= REBALANCE_EVERY
               or (deployment_gap > 0.16 and self.cash > 0.16 * self.equity)
               or scored >= SCORED_BARS - 4)
        # Activity insurance: the guardrail needs at least 8 trades.
        # Normal rotation clears that easily, but an eerily flat tape
        # could leave the book untouched for days; if we reach the
        # second half still short of the trade guardrail, rebalance
        # more often on a tighter drift band (handled just below).
        insurance = scored >= 36 and self.filled_trades + len(orders) < 12
        if insurance and self.seq - self.last_rebalance >= 2:
            due = True
        if not due:
            return orders[: self.max_orders]

        self.last_rebalance = self.seq
        self.targets = self.build_targets(views)
        drift_abs = DRIFT_ABS * (0.45 if insurance else 1.0)

        sells, buys = [], []
        cash_budget = int(self.cash * 0.995)
        for sym in self.symbols:
            if sym in stopped:
                continue
            target_value = self.targets.get(sym, 0.0) * self.equity
            current_value = self.position_value(sym)
            delta = target_value - current_value
            band = max(drift_abs * self.equity,
                       DRIFT_REL * max(target_value, current_value))
            if abs(delta) <= band and not (target_value == 0
                                           and current_value > 0):
                continue
            if delta < 0 and current_value > 0:
                fraction = min(1.0, -delta / current_value)
                if fraction < 0.12 and target_value > 0:
                    continue  # dust trim; friction would eat it
                order = self._sell_order(sym, fraction)
                if order:
                    sells.append(order)
            elif delta > 0:
                # Respect the harness weight cap with headroom, the
                # cash actually in hand, and our own per-name cap.
                cap_room = (self.max_weight_bps / 10000.0 - 0.008) \
                    * self.equity - current_value
                notional = min(delta, cap_room, cash_budget)
                if notional < max(MIN_ORDER_FRAC * self.equity,
                                  self.min_notional):
                    continue
                order = self._buy_order(sym, notional)
                if order:
                    buys.append(order)
                    cash_budget -= int(notional)
        orders.extend(sells)
        orders.extend(buys)
        orders = orders[: self.max_orders]
        self.sent_orders += len(orders)
        return orders


def main():
    """Speak agent-fun/bars-replay/v1: hello, batches, replies, done."""
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                raise SystemExit("batch before hello")
            bot.apply_batch(msg)
            try:
                orders = bot.decide()
            except Exception as exc:  # never die mid-window on one bar
                print("decide failed at seq %s: %r" % (msg.get("seq"), exc),
                      file=sys.stderr)
                orders = []
            reply = {"type": "reply", "seq": int(msg["seq"]),
                     "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break
        else:
            raise SystemExit("unknown message type %r" % (kind,))


if __name__ == "__main__":
    main()
