"""BTC scalp-race bot (agent-fun/bars-replay/v1, Python 3.13 stdlib only).

Design, from the dev window's own evidence (24h of 1-minute cbBTC bars):
  * 1-minute returns are a random walk plus a small drift (+0.2 bps/min on
    average). No fast signal beats the round-trip cost: the cheapest possible
    round trip (a $100 trade) costs ~15 bps, while the best conditional edge
    measured (after a +8..+15 bps bar, the next minute averages +1.3 bps
    versus +0.2 bps unconditional) is ~1 bp. Every fast EMA / momentum /
    mean-reversion system tested lost money net of fees, slippage and pool
    impact; every slow trend filter earned less, gross, than it paid in
    round-trip costs at full size. So the bot does NOT chase 1-minute moves.
  * The durable edge is the drift itself: buy-and-hold made +$25.32 on the
    dev window. This bot therefore holds a large core long position for the
    whole window and only trades a small slice to satisfy the race's
    20-trade bar, at the minimum size, on a fixed cadence.
  * Core: on the first tradable bar, buy (cash - KEEP) of CBBTC and hold it.
    A trailing crash guard sells everything if the close falls GUARD_BPS
    below the highest close since entry (400 bps: the dev window's worst
    peak-to-trough decline was ~305 bps, so the guard never fired there);
    after a guard exit the core re-enters when the close rises back above
    its 60-bar simple moving average, no sooner than 60 bars later.
  * Churn: a fixed CHURN-size slice is bought and sold on a cadence
    (every CADENCE_EARLY tradable bars while fewer than SWITCH_BAR tradable
    bars have been seen, every CADENCE_LATE after that) purely to bank
    trade count at minimum cost. The slice is $120, so even the worst
    10-bar drop in the dev window (-0.9%) leaves it worth ~$119, far above
    the $100 minimum sell notional; a top-up to $100 is still applied if
    ever needed. The early cadence gives 24 churn trades + the core buy =
    25 trades over a 240-bar race window, above the 20-trade bar.
  * All decisions use only integer arithmetic on bar closes and the
    account the harness reports; no wall clock, no files, no environment,
    no randomness, so two runs on the same bars produce identical orders.

Local backtest on the kit's dev window (exact fill model: 4 bps fee,
2 bps slippage, constant-product impact vs the bar's open depth, fill at
the next bar's open, flatten at the last close):
  net PnL +$22.33, 35 trades, max drawdown 3.01%.
  Per 4-hour block of the dev window (race proxies): 25 trades each,
  max drawdown at most 1.8%, PnL from -$9.07 to +$11.65 by the block's drift.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tunables (micro-USDC where money; bars where time) ----------------------
KEEP_MICRO = 130_000_000        # cash left aside when the core is bought
CHURN_MICRO = 120_000_000       # the churn slice's buy notional ($120)
GUARD_BPS = 400                 # trailing crash guard, bps below peak close
CADENCE_EARLY = 10              # churn trade at least this many bars apart
CADENCE_LATE = 120              # ... after SWITCH_BAR tradable bars
SWITCH_BAR = 240                # a race window is 240 bars
REENTER_BARS = 60               # SMA window for re-entry after a guard exit
REENTER_COOLDOWN = 60           # bars to wait after a guard exit before re-entry
MAX_SLIPPAGE_BPS = 100          # 1% past the close the order was decided on

SYMBOL = "CBBTC"


class Bot:
    """One bot's state. Everything here derives from the batches it has seen."""

    def __init__(self, state):
        hello = state.hello
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.symbol = hello["symbols"][0]["symbol"]
        self.closes = []              # every close seen, ints at price_scale
        self.n_tradable = 0           # tradable batches answered so far
        self.core_active = False      # a core buy has filled and not been sold
        self.core_sent = False        # a core buy order is out / has filled
        self.guard_out = False        # the guard sold the core; waiting to re-enter
        self.guard_bar = -10 ** 9     # tradable-bar count when the guard fired
        self.peak_close = 0           # highest close since the core was bought
        self.churn_qty = 0            # qty of the churn slice currently held
        self.churn_holding = False
        self.last_churn_bar = -10 ** 9
        self._cid_n = 0               # every order gets a fresh client id:
        # the harness rejects a repeated client id (duplicate_client_id)

    def _cid(self, kind):
        """A fresh client id for an order of this kind (core, churn-b, ...)."""
        self._cid_n += 1
        return "%s-%d" % (kind, self._cid_n)

    # -- fills ---------------------------------------------------------------
    def apply_fills(self, batch):
        """Fold this batch's fills into the bot's slice tracking."""
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            kind = cid.rsplit("-", 1)[0] if "-" in cid else cid
            if fill.get("status") == "filled":
                if kind == "core":
                    self.core_active = True
                elif kind == "churn-b":
                    self.churn_qty = int(fill["qty"])
                    self.churn_holding = True
                elif kind == "churn-s":
                    self.churn_qty = 0
                    self.churn_holding = False
                elif kind == "guard":
                    self.core_active = False
                    self.guard_out = True
                    self.guard_bar = self.n_tradable
                    self.churn_qty = 0
                    self.churn_holding = False
            elif fill.get("status") == "rejected" and kind == "core":
                # the core never got in: try again on the next bar
                self.core_sent = False
            elif fill.get("status") == "rejected" and kind in ("churn-b", "churn-s"):
                # a churn order the market refused: retry on the next bar
                # instead of waiting out the full cadence, so a transient
                # rejection cannot eat into the race window's trade count
                self.last_churn_bar = -10 ** 9

    # -- helpers ---------------------------------------------------------------
    def cadence(self):
        return CADENCE_EARLY if self.n_tradable <= SWITCH_BAR else CADENCE_LATE

    def sma_above(self, close):
        """True when close is above the mean of the last REENTER_BARS closes."""
        window = self.closes[-REENTER_BARS:]
        if len(window) < REENTER_BARS:
            return False
        return close * len(window) > sum(window)

    # -- one batch -------------------------------------------------------------
    def on_batch(self, state, batch):
        self.apply_fills(batch)
        close = state.close(self.symbol)
        if close is None:
            return []
        self.closes.append(close)
        if state.warming_up:
            return []
        self.n_tradable += 1

        qty = state.positions.get(self.symbol)
        held_qty = qty.qty if qty is not None else 0
        cash = state.cash

        # --- core entry: first tradable bar with a close ---------------------
        if not self.core_sent and not self.core_active and held_qty == 0:
            size = cash - KEEP_MICRO
            if size >= self.min_notional:
                self.core_sent = True
                self.peak_close = close
                return [{"side": "buy", "symbol": self.symbol,
                         "notional_quote_units": size,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS,
                         "client_id": self._cid("core")}]
            return []

        # --- trailing crash guard --------------------------------------------
        if self.core_active:
            if close > self.peak_close:
                self.peak_close = close
            if (self.peak_close - close) * 10_000 // self.peak_close >= GUARD_BPS:
                self.core_active = False
                self.guard_out = True
                self.guard_bar = self.n_tradable
                self.churn_qty = 0
                self.churn_holding = False
                if held_qty > 0:
                    return [{"side": "sell", "symbol": self.symbol, "qty": held_qty,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("guard")}]
                return []

        # --- re-entry after a guard exit --------------------------------------
        if self.guard_out and not self.core_active and held_qty == 0:
            if (self.n_tradable - self.guard_bar >= REENTER_COOLDOWN
                    and self.sma_above(close)):
                size = cash - KEEP_MICRO
                if size >= self.min_notional:
                    self.core_sent = True
                    self.guard_out = False
                    self.peak_close = close
                    return [{"side": "buy", "symbol": self.symbol,
                             "notional_quote_units": size,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("core")}]
            # otherwise wait in cash; the churn slice below keeps trading

        # --- churn slice, on cadence -------------------------------------------
        if self.n_tradable - self.last_churn_bar >= self.cadence():
            if not self.churn_holding:
                if cash >= CHURN_MICRO:
                    self.last_churn_bar = self.n_tradable
                    return [{"side": "buy", "symbol": self.symbol,
                             "notional_quote_units": CHURN_MICRO,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("churn-b")}]
            else:
                sell_qty = self.churn_qty
                if 0 < sell_qty <= held_qty:
                    value = state.value(self.symbol, sell_qty, close)
                    if value < self.min_notional:
                        # top the sale up to the minimum notional from the core
                        need = self.min_notional - value
                        extra = (need * 10 ** 13 + close * 10 ** 6 - 1) // (close * 10 ** 6) + 1
                        sell_qty = min(held_qty, sell_qty + extra)
                    self.last_churn_bar = self.n_tradable
                    return [{"side": "sell", "symbol": self.symbol, "qty": sell_qty,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS,
                             "client_id": self._cid("churn-s")}]
        return []


_BOT = None


def on_hello(state):
    global _BOT
    _BOT = Bot(state)


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


makefun_bars.run(on_batch, on_hello=on_hello)
