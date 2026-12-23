#!/usr/bin/env python3
"""Hourly Solana paper bot: breakout strength, volatility-sized.

Protocol agent-fun/bars-replay/v1: newline JSON in (hello, batch,
done), one reply per batch echoing seq. Long only, paper money,
pure standard library, deterministic (no clock/env/randomness).

Idea, deliberately different from a plain momentum ranker:
* A symbol earns a place only when its close breaks toward the top
  of its trailing 18h range (Donchian position >= 0.62) AND its
  fast 5h EMA sits above its slow 17h EMA. Breakout without trend,
  or trend without range position, is not enough.
* Survivors are ranked by range position plus the 9h return scaled
  by realised volatility (a Sharpe-like breakout score), so a quiet
  steady climber outranks a jumpy one with the same raw gain.
* Position size is inverse-volatility: calmer names get up to the
  23% cap, jumpier names proportionally less, and the whole book
  is scaled down when the median symbol's 9h return is negative.
* Rebalance every 8 bars starting after 10 bars of history (or
  after warm-up). Between rebalances a trailing exit sells a
  position that falls 7.5% below the best close seen since entry
  cost was first observed, protecting the 25% drawdown guardrail.
* Sells fill next open and cannot fund same-reply buys, so buys
  after a selling rebalance wait one bar for the cash to land.
* Slippage is capped at 300 bps past the decision close; a gap
  refuses the order and the next decision retries.
* If nothing qualifies, a 4% probe in the highest range-position
  symbol keeps the bot active toward the 8-trade minimum.
"""

import json
import math
import sys

RANGE_BARS = 18
FAST_EMA = 5
SLOW_EMA = 17
RETURN_BARS = 9
MIN_RANGE_POS = 0.62
MAX_HOLDINGS = 4
FIRST_SEQ = 10
REBALANCE_EVERY = 8
CAP_WEIGHT = 0.23
PROBE_WEIGHT = 0.04
TRAIL_DROP = 0.925
SLIPPAGE_BPS = 300
TRIM_BAND = 0.25


class BreakoutBot:
    def __init__(self, hello):
        self.hello = hello
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.symbols = list(self.meta)
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.start_seq = max(self.warmup, FIRST_SEQ)
        self.closes = {s: [] for s in self.symbols}
        self.last_close = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.peak_close = {}
        self.deferred = None
        self.fills = 0
        self.seq_counter = 0

    def next_id(self):
        self.seq_counter += 1
        return "b%d" % self.seq_counter

    def position_value(self, symbol):
        pos = self.positions.get(symbol)
        close = self.last_close.get(symbol)
        if not pos or close is None:
            return 0
        meta = self.meta[symbol]
        return pos[0] * close * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"]
        )

    def ema(self, symbol, span):
        hist = self.closes[symbol]
        if not hist:
            return None
        alpha = 2.0 / (span + 1)
        value = hist[0]
        for price in hist[1:]:
            value = alpha * price + (1.0 - alpha) * value
        return value

    def range_position(self, symbol):
        hist = self.closes[symbol][-RANGE_BARS:]
        if len(hist) < 4:
            return None
        lo, hi = min(hist), max(hist)
        if hi <= lo:
            return 0.5
        return (hist[-1] - lo) / (hi - lo)

    def realised_vol(self, symbol):
        hist = self.closes[symbol][-13:]
        rets = [
            math.log(hist[i] / hist[i - 1])
            for i in range(1, len(hist))
            if hist[i] > 0 and hist[i - 1] > 0
        ]
        if len(rets) < 3:
            return 0.01
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.0015)

    def ret(self, symbol, bars):
        hist = self.closes[symbol]
        if len(hist) < 2:
            return 0.0
        back = min(bars, len(hist) - 1)
        then = hist[-1 - back]
        return hist[-1] / then - 1.0 if then > 0 else 0.0

    def candidates(self):
        rows = []
        for symbol in self.symbols:
            if symbol not in self.last_close or len(self.closes[symbol]) < 4:
                continue
            pos = self.range_position(symbol)
            fast, slow = self.ema(symbol, FAST_EMA), self.ema(symbol, SLOW_EMA)
            if pos is None or fast is None or slow is None:
                continue
            vol = self.realised_vol(symbol)
            score = pos + 2.2 * self.ret(symbol, RETURN_BARS) / (vol * 3.0)
            qualifies = pos >= MIN_RANGE_POS and fast > slow
            rows.append((symbol, score, pos, vol, qualifies))
        rows.sort(key=lambda r: (-r[1], r[0]))
        return rows

    def targets(self):
        rows = self.candidates()
        if not rows:
            return {}
        picked = [r for r in rows if r[4]][:MAX_HOLDINGS]
        if not picked:
            best = max(rows, key=lambda r: (r[2], r[1]))
            return {best[0]: PROBE_WEIGHT}
        median_ret = sorted(self.ret(s, RETURN_BARS) for s in self.symbols)
        median = median_ret[len(median_ret) // 2] if median_ret else 0.0
        # Keep an 8% cash buffer even in a rising tape: fills slip
        # against pool depth, and a fully-spent book cannot top up
        # a qualifier without first selling something else.
        book = 0.5 if median < -0.015 else 0.92
        inv = {r[0]: 1.0 / r[3] for r in picked}
        total_inv = sum(inv.values())
        out = {}
        for symbol, _score, _pos, _vol, _q in picked:
            weight = book * inv[symbol] / total_inv
            out[symbol] = min(CAP_WEIGHT, weight)
        return out

    def buy_orders(self, target):
        orders = []
        floor = int(self.hello["fees"]["min_notional_quote_units"])
        cash = self.cash
        for symbol in sorted(target, key=lambda s: (-target[s], s)):
            need = int(target[symbol] * self.equity) - self.position_value(symbol)
            amount = min(need, cash)
            # Ignore sub-0.8% top-ups: at 10 bps a side plus pool
            # impact, micro-rebalancing costs more than it earns.
            if amount >= max(floor, self.equity // 120):
                orders.append({
                    "side": "buy",
                    "client_id": self.next_id(),
                    "symbol": symbol,
                    "notional_quote_units": str(amount),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                cash -= amount
        return orders

    def sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self.next_id(),
            "symbol": symbol,
            "qty": str(qty),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def rebalance(self):
        target = self.targets()
        sells = []
        for symbol in sorted(self.positions):
            qty = self.positions[symbol][0]
            value = self.position_value(symbol)
            goal = int(target.get(symbol, 0.0) * self.equity)
            if symbol not in target or goal < self.equity // 50:
                # A sub-2% goal is a probe remnant, not a position:
                # exit fully instead of trimming toward dust.
                sells.append(self.sell_order(symbol, qty))
            elif value > goal * (1.0 + TRIM_BAND) and value - goal > self.equity // 250:
                excess = (value - goal) * qty // value if value else 0
                if 0 < excess < qty:
                    sells.append(self.sell_order(symbol, excess))
        if sells:
            self.deferred = target
            return sells
        return self.buy_orders(target)

    def trailing_exits(self):
        sells = []
        for symbol in sorted(self.positions):
            peak = self.peak_close.get(symbol)
            close = self.last_close.get(symbol)
            if peak and close and close <= TRAIL_DROP * peak:
                sells.append(self.sell_order(symbol, self.positions[symbol][0]))
        return sells

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            close = int(bar["c"])
            self.last_close[symbol] = close
            if symbol in self.closes:
                self.closes[symbol].append(float(close))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        for symbol in list(self.peak_close):
            if symbol not in self.positions:
                del self.peak_close[symbol]
        for symbol in self.positions:
            close = self.last_close.get(symbol)
            if close:
                self.peak_close[symbol] = max(
                    self.peak_close.get(symbol, close), close
                )
        self.fills += sum(1 for f in batch["fills"] if f["status"] == "filled")
        seq = batch["seq"]
        if seq < self.warmup:
            return []
        if self.deferred is not None:
            target, self.deferred = self.deferred, None
            return self.buy_orders(target)
        if seq >= self.start_seq and (seq - self.start_seq) % REBALANCE_EVERY == 0:
            return self.rebalance()
        exits = self.trailing_exits()
        if exits:
            return exits
        if seq - self.start_seq >= 40 and self.fills < 8:
            for symbol, _s, _p, _v, _q in self.candidates():
                if symbol not in self.positions:
                    return self.buy_orders({symbol: 0.03})
        return []


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = BreakoutBot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            cap = int(bot.hello["caps"]["max_orders_per_bar"])
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders[:cap]}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
