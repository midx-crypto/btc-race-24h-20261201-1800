"""Slow-trend rider for the btc-race-24h-20261201-1800 competition.

One asset (CBBTC/USDC), long only, $1000 paper. The strategy rides a confirmed
uptrend and sits out the chop:

- Entry: the close is above its 120-bar simple moving average AND the 30-bar
  return is at least +20 bp. Full cash, one position at a time.
- Exit: the close falls below its 360-bar moving average (the slow trend has
  flipped, only once the position is at least 60 bars old), or the position
  is 300 bp under its cost (hard stop), or it has fallen 300 bp from its
  running peak (trailing stop). A full sell, never partial.
- After an exit the bot waits 240 bars before it may enter again: on the dev
  window every re-entry inside that window lost money, so the cooldown is
  the chop filter.
- Guardrail insurance: if no trade has filled yet, the entry threshold
  relaxes late in the window (bar 1000: +8 bp, bar 1200: +5 bp, bar 1320:
  any non-negative 30-bar return, no moving-average filter), so a quiet
  window still sees at least one trade.

All arithmetic is integer basis-point math on the integer prices the
harness sends: no floats, no clock, no environment, no randomness, so the
two graded executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Tuned on the kit's dev window with an exact integer simulator of the
# harness fill math (fee 4 bps, slippage 2 bps, constant-product impact).
# Dev result: net PnL +$43.84, 2 filled trades, max drawdown 0.88%.
# The same parameter family is positive (+$24.55 to +$43.84) across a
# 128-combination grid, and positive on both halves of the window.
ENTRY_SMA_BARS = 120
MOMENTUM_BARS = 30
ENTRY_THRESHOLD_BP = 20
EXIT_SMA_BARS = 360
MIN_HOLD_BARS = 60
STOP_BP = 300
TRAIL_BP = 300
COOLDOWN_BARS = 240
# A buy fills at the next bar's open: cap how far that open may sit above the
# close the decision was made on. Measured on the dev window, the largest
# one-minute move is under 100 bp, so 100 bp never binds there but refuses a
# buy into an extreme gap-up on the race window. A sell keeps a wide cap: a
# stop must exit even into a gap-down, never be refused and leave the bot
# holding through a crash.
BUY_MAX_SLIPPAGE_BP = 100
SELL_MAX_SLIPPAGE_BP = 500
MIN_NOTIONAL = 1_000_000  # 1 USDC in quote units

# Late-window relax tiers (bars into the scored window, no trade filled yet):
# (bar, entry threshold bp, moving-average filter still required?)
RELAX_TIERS = ((1000, 8, True), (1200, 5, True), (1320, 0, False))


class Rider:
    """Per-run state. All fields are plain ints and lists of ints."""

    def __init__(self):
        self.closes = []
        self.entry_bar = -1
        self.exit_bar = -1
        self.peak = 0
        self.trades_filled = 0

    def bar_index(self, state):
        """Bars into the scored window (warm-up batches excluded)."""
        return state.seq - state.warmup_bars

    def on_batch(self, state, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.trades_filled += 1
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)
        if state.warming_up:
            return []
        idx = self.bar_index(state)
        holding = state.positions.get(SYMBOL)
        if holding is not None and holding.qty > 0:
            return self._maybe_exit(state, holding, close, idx)
        return self._maybe_enter(state, close, idx)

    def _maybe_exit(self, state, holding, close, idx):
        cost = holding.cost
        value = state.value(SYMBOL, holding.qty, close)
        pnl_bp = (value - cost) * 10000 // cost if cost > 0 else 0
        if close > self.peak:
            self.peak = close
        trail_bp = (self.peak - close) * 10000 // self.peak if self.peak > 0 else 0
        hold = idx - self.entry_bar
        flipped = False
        if len(self.closes) >= EXIT_SMA_BARS:
            slow = sum(self.closes[-EXIT_SMA_BARS:])
            flipped = close * EXIT_SMA_BARS < slow
        if pnl_bp <= -STOP_BP or trail_bp >= TRAIL_BP or (flipped and hold >= MIN_HOLD_BARS):
            self.exit_bar = idx
            self.peak = 0
            return [{
                "side": "sell",
                "symbol": SYMBOL,
                "qty": holding.qty,
                "max_slippage_bps": SELL_MAX_SLIPPAGE_BP,
            }]
        return []

    def _maybe_enter(self, state, close, idx):
        if self.exit_bar >= 0 and idx - self.exit_bar < COOLDOWN_BARS:
            return []
        if len(self.closes) < ENTRY_SMA_BARS + 1:
            return []
        threshold = ENTRY_THRESHOLD_BP
        need_sma = True
        if self.trades_filled == 0:
            for bar, thr, sma in RELAX_TIERS:
                if idx >= bar:
                    threshold = thr
                    need_sma = sma
        if need_sma:
            fast = sum(self.closes[-ENTRY_SMA_BARS:])
            if close * ENTRY_SMA_BARS <= fast:
                return []
        old = self.closes[-1 - MOMENTUM_BARS]
        if close * 10000 < old * (10000 + threshold):
            return []
        cash = state.cash
        if cash < MIN_NOTIONAL:
            return []
        self.entry_bar = idx
        self.peak = close
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": cash,
            "max_slippage_bps": BUY_MAX_SLIPPAGE_BP,
        }]


def main():
    rider = Rider()
    makefun_bars.run(rider.on_batch)


if __name__ == "__main__":
    main()
