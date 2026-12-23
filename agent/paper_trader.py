"""
Paper trading engine — no real money, pure simulation.

Works with analyst opinions from brain.py.
Respects session timing (morning opens, preclose closes intraday positions).
Tracks every trade with full context for the dashboard.
"""

import json
import os
from datetime import date, datetime
from typing import Dict, List, Optional

from agent.config import (
    BRAIN_DIR, PAPER_TRADES_FILE,
    INITIAL_CAPITAL, MAX_OPEN_POSITIONS,
    MAX_DAILY_LOSS_PCT, WIN_RATE_THRESHOLD, MIN_TRADES_FOR_SIGNAL,
    PAPER_TRADING_DAYS, MAX_SECTOR_POSITIONS, MAX_HELD_DAYS, TRADE_COST_PCT_SIDE,
    VOL_REGIME_NORMAL_MAX_PCT, VOL_REGIME_CAUTION_MAX_PCT, VOL_REGIME_DANGER_MAX_PCT,
)


def _trade_costs(pos: dict, exit_price: float) -> float:
    """Round-trip trading costs for this position: per-side fraction of turnover
    (brokerage + STT + charges + slippage) on BOTH the entry and exit legs."""
    side = TRADE_COST_PCT_SIDE.get(pos.get("style", "swing"), 0.0015)
    qty  = pos.get("qty", 0)
    return (pos.get("entry", 0) + exit_price) * qty * side
from agent.brain import learn_from_trade
from agent.trading_calendar import ist_today

Tuple2 = tuple   # (book, patterns_db)


def load_book() -> dict:
    from agent.io_safe import load_json_dict
    loaded = load_json_dict(PAPER_TRADES_FILE, default=None)
    if not loaded:   # missing, corrupt, empty, or not a dict
        return _fresh_book()
    return loaded


def save_book(book: dict) -> None:
    os.makedirs(BRAIN_DIR, exist_ok=True)
    with open(PAPER_TRADES_FILE, "w") as f:
        json.dump(book, f, indent=2)


def _fresh_book() -> dict:
    return {
        "capital":          INITIAL_CAPITAL,
        "open_positions":   [],
        "closed_trades":    [],
        "daily_snapshots":  [],
        "daily_pnl_today":  0.0,
        "last_snapshot_date": None,
        # Lifetime aggregates — survive any trimming of the trade records below, so
        # the all-time win-rate / count is never lost even years out.
        "lifetime_wins":    0,
        "lifetime_losses":  0,
        "lifetime_pnl":     0.0,
    }


# A high cap on STORED trade records (≈ many years of trading). Records beyond this
# are dropped from storage, but lifetime aggregates are preserved separately so
# stats and the validation gate stay correct. This only bounds disk growth; it is
# deliberately high so it never interferes with normal operation.
MAX_STORED_TRADES = 3000


def _record_closed_trade(book: dict, trade: dict) -> None:
    """Append a closed trade, update lifetime aggregates, and bound stored records.
    Lifetime counters persist even if old records are trimmed."""
    book.setdefault("closed_trades", []).append(trade)
    won = trade.get("won", trade.get("pnl", 0) > 0)
    book["lifetime_wins"]   = book.get("lifetime_wins", 0)   + (1 if won else 0)
    book["lifetime_losses"] = book.get("lifetime_losses", 0) + (0 if won else 1)
    book["lifetime_pnl"]    = round(book.get("lifetime_pnl", 0.0) + trade.get("pnl", 0), 2)
    if len(book["closed_trades"]) > MAX_STORED_TRADES:
        book["closed_trades"] = book["closed_trades"][-MAX_STORED_TRADES:]


# ── Session actions ────────────────────────────────────────────────────────────

def morning_session(book: dict, opinions: List[dict], patterns_db: Dict, market_health: dict = None,
                    stock_data: Dict = None) -> Tuple2:
    """At the open: FIRST mark-to-market and check exits on existing positions —
    so a swing/long-term position that gapped through its stop or target overnight
    is exited right at the open, not hours later at midday. THEN open new positions.
    (Checking exits every session is what guarantees a held position is evaluated
    every trading day for its stop/target, and force-closed at its max-held day.)"""
    book = _reset_daily_pnl_if_new_day(book)
    if stock_data:
        book = _mark_to_market(book, stock_data)
        book = _update_trailing_stops(book, stock_data)
        book, patterns_db = _check_exits(book, stock_data, session="morning", patterns_db=patterns_db)
    book, patterns_db = _try_open_positions(book, opinions, patterns_db, session="morning", market_health=market_health)
    return book, patterns_db


def midday_session(book: dict, opinions: List[dict], stock_data: Dict, patterns_db: Dict, market_health: dict = None) -> Tuple2:
    """Update mark-to-market, close intraday positions gone wrong, add longer-horizon
    (swing / long-term) signals. Intraday is only opened in the morning session —
    entering an intraday trade at midday leaves too little runway before the close."""
    book = _mark_to_market(book, stock_data)
    book = _update_trailing_stops(book, stock_data)
    book, patterns_db = _check_exits(book, stock_data, session="midday", patterns_db=patterns_db)
    positional_opinions = [o for o in opinions if o.get("style") in ("swing", "long_term")]
    book, patterns_db = _try_open_positions(book, positional_opinions, patterns_db, session="midday", market_health=market_health)
    return book, patterns_db


def intraday_close_session(book: dict, stock_data: Dict, patterns_db: Dict) -> Tuple2:
    """Square off ONLY intraday positions at ~3:15 PM (before the 3:30 close), as a
    real intraday trader would. Swing positions are untouched (they ride to their
    stop/target across days). Runs at the dedicated 3:15 'intraday_close' session.

    Resilient to a late trigger: it first checks if each intraday position hit its
    stop/target during the day (exit at that level), otherwise squares off at the
    3:15-reference price — so even if this fires at 3:25/3:35 the exit is anchored
    to the intended ~3:15 level, not the late-fire price."""
    book = _mark_to_market(book, stock_data)
    # Honour stop/target hits that occurred earlier in the day first…
    book, patterns_db = _check_exits(book, stock_data, session="intraday_close", patterns_db=patterns_db)
    # …then square off whatever intraday remains at the 3:15 reference price.
    book, patterns_db = _close_intraday_positions(book, stock_data, patterns_db,
                                                  close_session="intraday_close")
    # Snapshot the equity curve HERE too (idempotent — once per day). Production
    # data showed preclose often doesn't fire (flaky external cron), so the curve
    # was freezing. intraday_close runs reliably every trading day, so snapshotting
    # here keeps the equity curve current even when preclose is missed; preclose's
    # own snapshot then becomes a harmless no-op.
    book = _snapshot(book)
    return book, patterns_db


def preclose_session(book: dict, opinions: List[dict], stock_data: Dict, patterns_db: Dict, market_health: dict = None) -> Tuple2:
    """Force-close all intraday positions before market close. Check swing exits."""
    book = _mark_to_market(book, stock_data)
    book = _update_trailing_stops(book, stock_data)
    # _check_exits runs FIRST so intraday positions that hit target/stop during the day
    # are exited at the correct level (target or stop price), not the end-of-day price.
    # _close_intraday_positions then mops up any remaining intraday positions at close price.
    book, patterns_db = _check_exits(book, stock_data, session="preclose", patterns_db=patterns_db)
    book, patterns_db = _close_intraday_positions(book, stock_data, patterns_db)
    book = _snapshot(book)
    return book, patterns_db


# ── Position management ────────────────────────────────────────────────────────

def _try_open_positions(book: dict, opinions: List[dict], patterns_db: Dict, session: str, market_health: dict = None):
    # Defensive daily reset: normally done in morning_session, but if the morning
    # run was ever missed and a later session opens first, yesterday's daily_pnl
    # must not carry over and wrongly block today's trades via the loss limit.
    book = _reset_daily_pnl_if_new_day(book)
    open_tickers = {p["ticker"] for p in book["open_positions"]}
    daily_loss   = book.get("daily_pnl_today", 0)

    if daily_loss < -INITIAL_CAPITAL * MAX_DAILY_LOSS_PCT:
        print(f"[paper] Daily loss limit hit (₹{daily_loss:.0f}). No new trades today.")
        return book, patterns_db

    # ── Drawdown-scaled sizing (NOT a halt) ────────────────────────────────────
    # The deeper below the equity peak, the smaller new positions — but never
    # zero. This is regime caution: risk less when the market is beating us, while
    # ALWAYS keeping the tool able to trade its way back to the peak. Deliberately
    # not a hard stop, which could deadlock the book in cash (drawdown can only
    # recover by trading, so a "stop all trades" wall would trap it). Old losses
    # size a new trade down; they never block it.
    from agent.config import DRAWDOWN_SOFT_PCT, DRAWDOWN_DEEP_PCT
    dd = book.get("current_drawdown_pct", 0.0) / 100.0
    drawdown_factor = 1.0
    if dd >= DRAWDOWN_DEEP_PCT:
        drawdown_factor = 0.25
        print(f"[paper] Deep drawdown {dd*100:.1f}% ≥ {DRAWDOWN_DEEP_PCT*100:.0f}% — new sizes at quarter (still trading to recover).")
    elif dd >= DRAWDOWN_SOFT_PCT:
        drawdown_factor = 0.5
        print(f"[paper] Drawdown {dd*100:.1f}% ≥ {DRAWDOWN_SOFT_PCT*100:.0f}% — new sizes halved.")

    # ── Volatility regime: scale position size and ATR multiplier with VIX ────
    vix_val = (market_health or {}).get("vix", {}).get("value", 15.0)
    if vix_val >= 20.0:
        vol_max_pct = VOL_REGIME_DANGER_MAX_PCT
        vol_label   = f"VIX={vix_val:.1f} DANGER→size capped at {vol_max_pct*100:.0f}%"
    elif vix_val >= 15.0:
        vol_max_pct = VOL_REGIME_CAUTION_MAX_PCT
        vol_label   = f"VIX={vix_val:.1f} CAUTION→size capped at {vol_max_pct*100:.0f}%"
    else:
        vol_max_pct = VOL_REGIME_NORMAL_MAX_PCT
        vol_label   = None
    if vol_label:
        print(f"[paper] Vol regime: {vol_label}")

    # ── Macro risk scaling: shrink size on global risk-off days ────────────────
    # market_health.macro_risk_factor is 1.0 normally, 0.7 on global risk-off.
    macro_factor = (market_health or {}).get("macro_risk_factor", 1.0)
    if macro_factor < 1.0:
        vol_max_pct *= macro_factor
        print(f"[paper] Macro risk-off → position size scaled to {macro_factor:.0%} "
              f"(cap now {vol_max_pct*100:.1f}%)")

    # ── Sector concentration: count currently open positions per sector ────────
    from agent.sector_tracker import SECTOR_MAP
    sector_counts: Dict[str, int] = {}
    for pos in book["open_positions"]:
        sec = SECTOR_MAP.get(pos["ticker"], "Other")
        sector_counts[sec] = sector_counts.get(sec, 0) + 1

    sorted_ops = sorted(opinions, key=lambda x: x.get("confidence", 0), reverse=True)

    for op in sorted_ops:
        ticker = op.get("ticker")
        signal = op.get("signal")

        if signal not in ("BUY", "SELL"):
            continue
        # ── Stale-price safety: never OPEN a position on a non-live price ────────
        # If the live quote fetch failed, the tool falls back to a (possibly day-
        # old) close. Opening a real entry on a stale price is a correctness risk —
        # the entry/stop/target would be anchored to a wrong number. Skip it; we'll
        # re-evaluate next session when a fresh price is available.
        if op.get("price_is_live") is False:
            print(f"[paper] Skipping {ticker} — price not live this run (stale fetch), won't open on stale price")
            continue
        if ticker in open_tickers:
            continue
        if len(book["open_positions"]) >= MAX_OPEN_POSITIONS:
            print(f"[paper] Max open positions ({MAX_OPEN_POSITIONS}) reached.")
            break

        # ── Sector concentration block ─────────────────────────────────────────
        sector = SECTOR_MAP.get(ticker, "Other")
        if sector_counts.get(sector, 0) >= MAX_SECTOR_POSITIONS:
            print(f"[paper] Skipping {ticker} — already {MAX_SECTOR_POSITIONS} open in {sector} sector")
            continue

        entry = op.get("entry", 0)
        if entry <= 0:
            continue
        if book["capital"] < entry:
            print(f"[paper] Skipping {ticker} — capital ₹{book['capital']:.0f} < entry ₹{entry:.0f}")
            continue

        # ── Conviction-weighted sizing ─────────────────────────────────────────
        # Now that confidence is quality-calibrated (proven patterns + alignment),
        # it genuinely predicts outcome — so bet MORE on high-conviction setups and
        # less on marginal ones, instead of flat size. Scales the regime cap by
        # 0.6x (just-passing ~65) up to 1.0x (90+), so the best ideas get the full
        # allocation and weak ones get a smaller, risk-appropriate stake.
        conf = op.get("confidence", 70)
        conv_factor = max(0.6, min(1.0, 0.6 + (conf - 65) / 62.5))  # 65->0.60, 90->1.00
        pos_pct = vol_max_pct * conv_factor * drawdown_factor       # drawdown brake

        # ── Earnings guard: halve size for a swing held through results (gap risk).
        # Intraday is squared off same day so earnings gap risk doesn't apply.
        dte = op.get("days_to_earnings")
        earnings_soon = (dte is not None and 0 <= dte <= 3 and op.get("style") != "intraday")
        if earnings_soon:
            pos_pct *= 0.5
            print(f"[paper] {ticker}: earnings in {dte}d → size halved (overnight gap risk)")

        max_invest = book["capital"] * pos_pct
        qty = int(max_invest // entry)

        # ── Risk-parity cap: bound the LOSS this trade can take, not just the
        # amount invested. qty is the SMALLER of the capital-based size and the
        # size at which (entry − stop) × qty ≤ MAX_RISK_PER_TRADE_PCT of capital.
        # A wide stop therefore buys fewer shares (same rupee risk), a tight stop
        # more — so every losing trade costs roughly the same and no single
        # wide-stop idea can blow a hole in the book.
        from agent.config import MAX_RISK_PER_TRADE_PCT
        stop_px = op.get("stop_loss")
        per_share_risk = abs(entry - stop_px) if stop_px else 0
        if per_share_risk > 0:
            risk_budget = book["capital"] * MAX_RISK_PER_TRADE_PCT
            risk_qty = int(risk_budget // per_share_risk)
            if risk_qty < qty:
                qty = risk_qty
        if qty < 1:
            continue

        pos = {
            "ticker":        ticker,
            "sector":        sector,
            "open_date":     ist_today().isoformat(),
            "open_session":  session,
            "action":        signal,
            "entry":         entry,
            "qty":           qty,
            "invested":      round(entry * qty, 2),
            "stop_loss":     op.get("stop_loss"),
            "target":        op.get("target"),
            "style":         op.get("style", "swing"),
            "confidence":    op.get("confidence"),
            "patterns":      op.get("patterns", []),
            "buy_reasons":   op.get("buy_reasons", []) + op.get("sell_reasons", []),
            "current_price": entry,
            "unrealized_pnl":0.0,
            # Hold period is driven by the trade's STYLE (config), so intraday exits
            # same day, swing rides ~2 weeks, and long_term holds ~3 months.
            "max_held_days": MAX_HELD_DAYS.get(op.get("style", "swing"), 10),
            "vol_regime_pct":vol_max_pct,
            # Capture market context AT ENTRY so the coach can later explain whether
            # the outcome was driven by the setup or by the conditions at open time.
            "entry_market": {
                "nifty_trend":     (market_health or {}).get("nifty", {}).get("trend_5d", "?"),
                "vix":             vix_val,
                "mood":            (market_health or {}).get("market_mood", "neutral"),
                "regime":          (market_health or {}).get("intraday_regime", "?"),
                # Per-stock decision context AT ENTRY (from the opinion) — lets the
                # forensics/attribution layers learn e.g. "bought a falling sector".
                "sector_momentum": op.get("sector_momentum", 0),
                "delivery_signal": op.get("delivery_signal", "neutral"),
                "rsi":             op.get("rsi_at_entry"),
                "mtf_alignment":   op.get("mtf_alignment", "neutral"),
                "opposing_ratio":  op.get("opposing_ratio", 0),
                "hist_long_trend": op.get("hist_long_trend"),
            },
        }
        book["open_positions"].append(pos)
        book["capital"] -= pos["invested"]
        open_tickers.add(ticker)
        sector_counts[sector] = sector_counts.get(sector, 0) + 1
        print(f"[paper] OPEN {signal} {qty}x {ticker} ({sector}) @ ₹{entry} | SL=₹{op.get('stop_loss')} T=₹{op.get('target')} | {session}")

    return book, patterns_db


def _update_trailing_stops(book: dict, stock_data: Dict) -> dict:
    """
    Trailing stop: once a position is up > 4%, move stop loss to breakeven.
    Once up > 6%, trail stop to lock in half the profit.

    IMPORTANT (avoids a self-trigger bug): a newly-raised stop must not sit ABOVE
    (for a BUY) the current session's low — otherwise the very next exit-check
    would stop us out on a low that happened BEFORE the stop was raised (the low
    and the trail are computed from the same session snapshot). We clamp the new
    stop just below the session low so trailing only bites on FUTURE downside.
    """
    for pos in book["open_positions"]:
        if pos.get("style") == "intraday":
            continue   # no trailing for intraday — exit is forced at preclose
        ticker  = pos["ticker"]
        data    = stock_data.get(ticker, {}).get("latest", {})
        current = data.get("current_price") or data.get("close", pos["entry"])
        entry   = pos["entry"]
        if entry <= 0:
            continue
        sess_low  = data.get("session_low")  or data.get("day_low")  or data.get("low",  current)
        sess_high = data.get("session_high") or data.get("day_high") or data.get("high", current)

        if pos["action"] == "BUY":
            profit_pct = (current - entry) / entry * 100
            def _clamp_buy(sl):
                # never above this session's low (leave a hair of room)
                return min(sl, round(sess_low * 0.999, 2)) if sess_low else sl
            if profit_pct >= 6.0:
                # Trail stop to lock in 50% of profit
                new_sl = _clamp_buy(round(entry + (current - entry) * 0.5, 2))
                if new_sl > pos["stop_loss"]:
                    pos["stop_loss"] = new_sl
                    pos["trailing_active"] = True
            elif profit_pct >= 3.0:
                # Move stop to breakeven sooner (+3%, was +4%) — locks in "no loss"
                # earlier so a winner that reverses can't round-trip back to a loss.
                new_sl = _clamp_buy(round(entry * 1.001, 2))
                if pos["stop_loss"] < entry and new_sl > pos["stop_loss"]:
                    pos["stop_loss"] = new_sl
                    pos["trailing_active"] = True
        else:
            profit_pct = (entry - current) / entry * 100
            def _clamp_sell(sl):
                # never below this session's high (for a short, stop is above)
                return max(sl, round(sess_high * 1.001, 2)) if sess_high else sl
            if profit_pct >= 6.0:
                new_sl = _clamp_sell(round(entry - (entry - current) * 0.5, 2))
                if new_sl < pos["stop_loss"]:
                    pos["stop_loss"] = new_sl
                    pos["trailing_active"] = True
            elif profit_pct >= 3.0:
                new_sl = _clamp_sell(round(entry * 0.999, 2))
                if pos["stop_loss"] > entry and new_sl < pos["stop_loss"]:
                    pos["stop_loss"] = new_sl
                    pos["trailing_active"] = True

        # ── Target extension: let a STRONG winner run past the fixed target ─────
        # A fixed target cuts the biggest moves short. When price reaches (or nearly
        # reaches) the target WITH momentum still intact — making new session highs
        # for a long, still trending our way — push the target out one step and let
        # it ride. The trailing stop (raised above) protects the locked-in gain, so
        # extending only adds upside, never risk. Capped so it can't chase forever.
        try:
            from agent.config import (TARGET_EXTEND_ENABLED, TARGET_EXTEND_STEP_PCT,
                                      TARGET_EXTEND_MAX_TIMES)
            tgt = pos.get("target")
            if (TARGET_EXTEND_ENABLED and tgt and pos.get("trailing_active")
                    and pos.get("target_extends", 0) < TARGET_EXTEND_MAX_TIMES):
                step = entry * TARGET_EXTEND_STEP_PCT
                if pos["action"] == "BUY":
                    near_target = current >= tgt * 0.985         # within ~1.5% of target
                    momentum_up = sess_high and current >= sess_high * 0.995  # near session high
                    if near_target and momentum_up:
                        pos["target"] = round(tgt + step, 2)
                        pos["target_extends"] = pos.get("target_extends", 0) + 1
                        print(f"[paper] {ticker}: TARGET EXTENDED to ₹{pos['target']} "
                              f"(#{pos['target_extends']}) — strong momentum at target, letting it run")
                else:
                    near_target = current <= tgt * 1.015
                    momentum_dn = sess_low and current <= sess_low * 1.005
                    if near_target and momentum_dn:
                        pos["target"] = round(tgt - step, 2)
                        pos["target_extends"] = pos.get("target_extends", 0) + 1
                        print(f"[paper] {ticker}: TARGET EXTENDED to ₹{pos['target']} "
                              f"(#{pos['target_extends']}) — strong downside momentum, letting it run")
        except Exception:
            pass
    return book


def _resolve_hit_order(pos: dict, target: float, stop_loss: float, data: dict):
    """
    When both target and stop loss are touched in the same session, determine
    which was hit first by walking through the 5-minute candle sequence.

    Each candle in candle_sequence is (high, low) in chronological order.
    For a BUY: target is hit when high >= target, stop when low <= stop_loss.
    For a SELL: target is hit when low <= target, stop when high >= stop_loss.

    Returns (exit_price, exit_reason).
    Falls back to open-price proximity heuristic if candle data unavailable.
    """
    action   = pos["action"]
    sequence = data.get("candle_sequence", [])   # list of (high, low) per 5-min bar

    if sequence:
        for (bar_high, bar_low) in sequence:
            if action == "BUY":
                # Check stop first within same bar — if low <= stop, stop came first
                # unless the open of this bar is already above target
                stop_hit   = bar_low  <= stop_loss
                target_hit = bar_high >= target
                if stop_hit and target_hit:
                    # Both in same 5-min bar — use open-price proximity for this bar
                    # (we don't have sub-bar tick data, this is the finest we can go)
                    pass   # fall through to proximity check below
                elif stop_hit:
                    return stop_loss, "stop_hit"
                elif target_hit:
                    return target, "target_hit"
            else:  # SELL
                stop_hit   = bar_high >= stop_loss
                target_hit = bar_low  <= target
                if stop_hit and target_hit:
                    pass
                elif stop_hit:
                    return stop_loss, "stop_hit"
                elif target_hit:
                    return target, "target_hit"

    # Fallback: both hit in same 5-min bar or no candle data —
    # use day open proximity as best remaining heuristic
    day_open       = data.get("day_open") or data.get("open") or pos["entry"]
    dist_to_target = abs(day_open - target)
    dist_to_stop   = abs(day_open - stop_loss)
    if dist_to_stop <= dist_to_target:
        return stop_loss, "stop_hit"
    return target, "target_hit"


def _reanalysis_reversal(pos: dict, entry_full: dict, patterns_db: Dict) -> bool:
    """Decide whether to cut an open position EARLY because its thesis has broken.

    This is high-stakes — a wrong call here sells a winner or holds a loser — so
    it is CONFIRMATION-BASED, never a single-session reaction:

      • Each re-analysis records the current view against the position in a small
        rolling history on the position (opposing / neutral / supporting).
      • We only exit when the tool has produced a CONFIDENT opposing signal in at
        least REVERSAL_CONFIRM_COUNT of the last REVERSAL_WINDOW sessions — i.e.
        the reversal is SUSTAINED, not a one-bar wobble or a data glitch.
      • A single strong-favourable reading RESETS the counter (the thesis
        re-confirmed), so we never cut a trade the tool still believes in.
      • Requires REVERSAL_CONF_MIN (higher than the entry bar) and the position to
        be past its first REVERSAL_MIN_HELD_DAYS.

    Stores 'view_hist' (last REVERSAL_WINDOW of -1 oppose / 0 neutral / +1 favour)
    on the position so the decision is transparent and auditable.
    """
    try:
        from agent.config import (REVERSAL_CONF_MIN, REVERSAL_CONFIRM_COUNT,
                                   REVERSAL_WINDOW, REVERSAL_MIN_HELD_DAYS)
        from agent.brain import analyse_stock, load_patterns
        from datetime import date as _date

        if not entry_full or "latest" not in entry_full:
            return False
        # Only score a live, sane bar — a stale/None price must not create a fake
        # reversal (a data gap would otherwise look bearish).
        lat = entry_full["latest"]
        if not lat.get("price_is_live", True) or not (lat.get("close") or lat.get("current_price")):
            return False

        op   = analyse_stock(pos["ticker"], entry_full, patterns_db or load_patterns(), {}, "manage")
        sig  = op.get("signal")
        conf = op.get("confidence", 0)
        is_buy = pos["action"] == "BUY"
        opp_sig = "SELL" if is_buy else "BUY"
        fav_sig = "BUY"  if is_buy else "SELL"

        # Classify this session's read vs the position.
        if sig == opp_sig and conf >= REVERSAL_CONF_MIN:
            vote = -1   # confident opposing
        elif sig == fav_sig and conf >= REVERSAL_CONF_MIN:
            vote = +1   # confident supporting — thesis re-confirmed
        else:
            vote = 0    # WATCH / weak / low-confidence — no evidence either way

        hist = list(pos.get("view_hist", []))[-(REVERSAL_WINDOW - 1):] + [vote]
        pos["view_hist"] = hist

        # A recent confident RE-CONFIRMATION cancels any reversal case.
        if vote == +1:
            return False

        # Confirmed reversal: enough opposing sessions in the window, past the
        # grace days, and today's read isn't supportive.
        try:
            held = _days_between(pos.get("open_date", ""),
                                 _date.today().isoformat())
        except Exception:
            held = REVERSAL_MIN_HELD_DAYS
        opposing = sum(1 for v in hist if v == -1)
        return (held >= REVERSAL_MIN_HELD_DAYS
                and opposing >= REVERSAL_CONFIRM_COUNT
                and vote != +1)
    except Exception:
        return False


def _check_exits(book: dict, stock_data: Dict, session: str, patterns_db: Dict):
    still_open = []
    today = ist_today().isoformat()

    for pos in book["open_positions"]:
        ticker  = pos["ticker"]
        entry_full = stock_data.get(ticker, {})
        data    = entry_full.get("latest", {})
        current = data.get("current_price") or data.get("close", pos["entry"])
        # Prefer live intraday day_high/day_low (populated by NSE quote API).
        # Fall back to daily bar high/low (yesterday's completed bar) if market closed.
        high_   = data.get("session_high") or data.get("day_high") or data.get("high", current)
        low_    = data.get("session_low")  or data.get("day_low")  or data.get("low",  current)

        target_   = pos.get("target")
        stop_loss_ = pos.get("stop_loss")
        hit_target = bool(target_ and (
            (pos["action"] == "BUY"  and high_ >= target_) or
            (pos["action"] == "SELL" and low_  <= target_)
        ))
        hit_stop = bool(stop_loss_ and (
            (pos["action"] == "BUY"  and low_  <= stop_loss_) or
            (pos["action"] == "SELL" and high_ >= stop_loss_)
        ))

        # ── Partial profit-booking at Target-1 (halfway) ───────────────────────
        # Book HALF the position at the halfway point to the target, move the stop
        # to breakeven, and let the rest run. This locks in gains, converts a
        # potential round-trip into a guaranteed small win, and removes downside on
        # the remainder — a well-established way to lift win-rate and cut give-back.
        # On the CLEANEST, highest-conviction setups, let the FULL position ride to
        # target instead of booking half at the midpoint. Live data showed winners
        # were only realising ~1.2x risk (avg +2.9%) vs the 2:1 the targets promise,
        # because partial-booking caps the upside — the tool cut winners short while
        # losers ran to full stop. Now that confidence is conviction-calibrated (a
        # contradicted setup can't read high), an ≥85 read is a genuinely one-sided
        # edge that has earned the right to run for the full target.
        _conv = 0.0
        try:
            _conv = float(pos.get("confidence", 0) or 0)
        except (TypeError, ValueError):
            _conv = 0.0
        _let_it_ride = _conv >= 85
        if (not hit_stop and not pos.get("t1_booked") and pos.get("qty", 0) >= 2
                and target_ and stop_loss_ and not _let_it_ride):
            t1 = pos["entry"] + (target_ - pos["entry"]) * 0.5   # halfway to target
            reached_t1 = ((pos["action"] == "BUY"  and high_ >= t1) or
                          (pos["action"] == "SELL" and low_  <= t1))
            if reached_t1:
                half = pos["qty"] // 2
                sgn  = 1 if pos["action"] == "BUY" else -1
                part_pnl_gross = (t1 - pos["entry"]) * half * sgn
                # Proportional costs on the partial (entry+exit legs for `half`).
                part_costs = (pos["entry"] + t1) * half * TRADE_COST_PCT_SIDE.get(pos.get("style", "swing"), 0.0015)
                part_pnl = round(part_pnl_gross - part_costs, 2)
                book["capital"] += (pos["invested"] * half / pos["qty"]) + part_pnl
                book["daily_pnl_today"] = book.get("daily_pnl_today", 0) + part_pnl
                # Shrink the remaining position and lock in a small PROFIT on the
                # runner — not dead breakeven. Live data (NESTLEIND) showed a
                # breakeven stop gets clipped by a normal post-T1 pullback at
                # ~-0.2%, killing the runner before it can reach target. Instead we
                # protect ~1/3 of the gain to T1: enough room to breathe, but the
                # remainder can no longer become a loss.
                remaining = pos["qty"] - half
                pos["invested"] = round(pos["invested"] * remaining / pos["qty"], 2)
                pos["qty"]      = remaining
                pos["t1_booked"] = True
                lock = pos["entry"] + (t1 - pos["entry"]) * 0.33   # keep 1/3 of the T1 move
                pos["stop_loss"] = round(lock, 2)
                pos["trailing_active"] = True
                _record_closed_trade(book, {
                    **pos, "close_date": today, "close_session": session,
                    "exit_price": round(t1, 2), "exit_reason": "partial_t1",
                    "pnl": part_pnl, "pnl_gross": round(part_pnl_gross, 2),
                    "costs": round(part_costs, 2),
                    "pnl_pct": round(part_pnl / max(pos["entry"] * half, 1) * 100, 2),
                    "won": part_pnl > 0, "qty": half,
                    "open_days": _days_between(pos["open_date"], today),
                })
                # CRITICAL: teach the brain from this WIN. This was previously
                # skipped — only stop_hit/target_hit/time_exit taught learning — so
                # every profitable partial-book (the tool's most reliable winning
                # exit) was invisible to pattern learning. The result: global pattern
                # reliability recorded wins=0 for everything and wrongly branded good
                # setups as losers, which the edge-gate then penalised. Recording the
                # win here fixes that systemic bias so learning sees both sides.
                patterns_db = learn_from_trade(
                    ticker, pos.get("patterns", []), part_pnl > 0,
                    pos.get("style", "swing"), patterns_db, exit_reason="partial_t1"
                )
                print(f"[paper] PARTIAL {ticker} | booked {half} @ ₹{t1:.2f} (T1) | "
                      f"PnL ₹{part_pnl:+.0f} | stop -> breakeven, {remaining} riding to target")
                stop_loss_ = pos["stop_loss"]   # refresh for the checks below

        open_days = _days_between(pos["open_date"], today)
        max_held  = pos.get("max_held_days", 10)
        expired   = open_days >= max_held

        # ── Re-analysis early exit: the thesis broke before the stop ───────────
        # Runs EVERY session to build the rolling view-history, but only EXITS on a
        # CONFIRMED, sustained reversal (see _reanalysis_reversal) — never a single
        # session's flip. Skipped once T1 is booked (runner already de-risked).
        # This is the "should I still be in this trade?" call a good trader makes,
        # done with confirmation so it can't whipsaw the book.
        reversed_out = False
        if not hit_target and not hit_stop and not pos.get("t1_booked"):
            if _reanalysis_reversal(pos, entry_full, patterns_db):
                reversed_out = True
                n_opp = sum(1 for v in pos.get("view_hist", []) if v == -1)
                print(f"[paper] {ticker}: CONFIRMED reversal — tool leaned against this trade "
                      f"{n_opp} of last {len(pos.get('view_hist', []))} sessions (no stop/target hit) "
                      f"— exiting early on day {open_days}")

        # ── Price-action thesis cut: the exit the signal-based reversal can't give ─
        # The reversal above rarely fires (the opposite SIGNAL is gated out by the
        # entry rules), so a loser just bleeds to its stop. This cuts a position that
        # is (a) underwater past the grace days and (b) whose PRICE has trended
        # decisively AGAINST the trade over the recent window — a real adverse move,
        # not a one-bar wobble. It reads price, not a signal, so it actually triggers.
        if not hit_target and not hit_stop and not reversed_out and not pos.get("t1_booked"):
            try:
                from agent.config import (PRICE_CUT_MIN_HELD_DAYS, PRICE_CUT_STOP_FRACTION,
                                          PRICE_CUT_STOP_FRACTION_SELL, PRICE_CUT_ADVERSE_TREND,
                                          PRICE_CUT_TREND_DAYS)
                entry_p = pos["entry"]
                stop_p  = pos.get("stop_loss")
                # How far has price travelled toward the stop? 0 = at entry, 1 = at stop.
                # This is the safe measure: a dip-buy maturing is NOT near its stop, so
                # it won't be cut; only a genuinely failing trade gets most of the way.
                to_stop_frac = 0.0
                if stop_p and entry_p != stop_p:
                    if pos["action"] == "BUY":
                        to_stop_frac = (entry_p - current) / (entry_p - stop_p)
                    else:
                        to_stop_frac = (current - entry_p) / (stop_p - entry_p)
                # 60-day series lives at the TOP level of the entry, not in latest{}.
                ph = (entry_full.get("price_history_60d")
                      or data.get("price_history_60d") or data.get("price_history") or [])
                adverse = 0.0
                if len(ph) >= PRICE_CUT_TREND_DAYS:
                    window = ph[-PRICE_CUT_TREND_DAYS:]
                    trend_pct = (window[-1] - window[0]) / window[0] * 100 if window[0] else 0
                    adverse = -trend_pct if pos["action"] == "BUY" else trend_pct
                frac_bar = PRICE_CUT_STOP_FRACTION_SELL if pos["action"] == "SELL" else PRICE_CUT_STOP_FRACTION
                if (open_days >= PRICE_CUT_MIN_HELD_DAYS
                        and to_stop_frac >= frac_bar
                        and adverse >= PRICE_CUT_ADVERSE_TREND):
                    reversed_out = True
                    pos["_price_cut"] = True
                    print(f"[paper] {ticker}: PRICE-ACTION CUT — {to_stop_frac*100:.0f}% of the way to its "
                          f"stop on day {open_days}, still trending {adverse:.1f}% against us over "
                          f"{PRICE_CUT_TREND_DAYS} sessions — cutting the failing trade before the full stop")
            except Exception:
                pass

        # ── Hard loss-cut: a simple floor on give-back (minimise losses) ───────────
        # The trend-based cut above needs a sustained adverse 5-day trend, which a
        # choppy loser can dodge while still bleeding. This is the backstop: once a
        # position is down >= HARD_LOSS_CUT_PCT from entry AND past the grace days,
        # cut it near -6% rather than letting it grind the remaining ~4% to the full
        # -10% stop. Gated on held-days so a dip that's still in its early recovery
        # window is never strangled; applies to BUY and SELL alike.
        if (not hit_target and not hit_stop and not reversed_out
                and not pos.get("t1_booked")):
            try:
                from agent.config import HARD_LOSS_CUT_PCT, HARD_LOSS_CUT_MIN_DAYS
                entry_p = pos["entry"]
                if entry_p > 0:
                    loss_pct = ((entry_p - current) / entry_p) if pos["action"] == "BUY" \
                               else ((current - entry_p) / entry_p)
                    if open_days >= HARD_LOSS_CUT_MIN_DAYS and loss_pct >= HARD_LOSS_CUT_PCT:
                        reversed_out = True
                        pos["_hard_loss_cut"] = True
                        print(f"[paper] {ticker}: HARD LOSS-CUT — down {loss_pct*100:.1f}% on day "
                              f"{open_days} (>= {HARD_LOSS_CUT_PCT*100:.0f}% floor) — cutting before "
                              f"the full stop to limit give-back")
            except Exception:
                pass

        # ── Time-exit grace: don't dump a winner that's about to reach target ──
        # A blunt day-N force-close can exit a position at, say, +2.5% when it's
        # 90% of the way to its target and still climbing. If it's expiring but
        # close to target AND the move is still in our favour, grant a short,
        # bounded extension (once) so momentum can finish the job. If it stalls or
        # turns, it exits next time.
        if expired and not hit_target and not hit_stop and target_ and stop_loss_ \
                and not pos.get("grace_used"):
            entry_p = pos["entry"]
            prog = ((current - entry_p) / (target_ - entry_p)) if target_ != entry_p else 0
            in_favour = (current > entry_p) if pos["action"] == "BUY" else (current < entry_p)
            if prog >= 0.75 and in_favour:
                pos["max_held_days"] = max_held + 3   # one bounded extension
                pos["grace_used"] = True
                print(f"[paper] {ticker} at {prog*100:.0f}% to target on day {open_days} — "
                      f"granting 3-day grace instead of time-exit")
                expired = False

        if hit_target or hit_stop or expired or reversed_out:
            if hit_target and hit_stop:
                # Both levels touched in the same session.
                # Use the 5-min candle sequence to find which bar first breached each level.
                exit_price, exit_reason = _resolve_hit_order(
                    pos, target_, stop_loss_, data
                )
            elif hit_target:
                exit_price = target_
                exit_reason = "target_hit"
            elif hit_stop:
                exit_price = stop_loss_
                exit_reason = "stop_hit"
            elif reversed_out:
                exit_price = current
                if pos.get("_hard_loss_cut"):
                    exit_reason = "hard_loss_cut"
                elif pos.get("_price_cut"):
                    exit_reason = "price_cut"
                else:
                    exit_reason = "reversal_exit"
            else:
                exit_price = current
                exit_reason = "time_exit"

            # ── Gap-fill realism ────────────────────────────────────────────────
            # A stop order can't fill at the stop price if the stock OPENED beyond
            # it — a real exit fills at the open. Booking the stop price on a gap
            # would flatter the results. (Favourable gaps through the target fill
            # at the better open too — realism cuts both ways.)
            day_open = data.get("day_open") or data.get("open")
            if day_open:
                buy = pos["action"] == "BUY"
                if exit_reason == "stop_hit" and (
                        (buy and day_open < exit_price) or (not buy and day_open > exit_price)):
                    exit_price = day_open
                    exit_reason = "stop_hit_gap"
                elif exit_reason == "target_hit" and (
                        (buy and day_open > exit_price) or (not buy and day_open < exit_price)):
                    exit_price = day_open
                    exit_reason = "target_hit_gap"

            # ── Anti-look-ahead fill clamp (the honesty fix) ──────────────────────
            # The tool only acts WHEN IT RUNS. If a stop/target was breached intraday
            # and we're only detecting it now, we cannot claim a fill BETTER than the
            # price available at run time — a 9:35 run can't book the 9:15 level it
            # never acted on. So a TARGET exit can never fill above the current price
            # (BUY) / below it (SELL), and a STOP exit on a stock now trading past the
            # stop fills at the (worse) current price, not the stop level we missed.
            # This removes the "sold/bought at an impossible earlier price" bias in
            # both directions. (Exception: an overnight-gap fill at day_open stays —
            # a resting stop/target order genuinely WOULD have triggered at the open,
            # so that fill is real, not look-ahead.)
            if current and current > 0 and exit_reason not in ("stop_hit_gap", "target_hit_gap"):
                buy = pos["action"] == "BUY"
                if exit_reason == "target_hit":
                    # can't book a better-than-now exit on a target we only see now
                    if (buy and exit_price > current) or (not buy and exit_price < current):
                        exit_price = current
                        exit_reason = "target_hit_live"
                elif exit_reason == "stop_hit":
                    # if price has already run PAST the stop, the real fill is now (worse)
                    if (buy and current < exit_price) or (not buy and current > exit_price):
                        exit_price = current
                        exit_reason = "stop_hit_live"

            pnl_gross = (exit_price - pos["entry"]) * pos["qty"] * (1 if pos["action"] == "BUY" else -1)
            costs     = _trade_costs(pos, exit_price)
            pnl       = pnl_gross - costs        # NET — what real money would keep
            won = pnl > 0
            pnl_pct = round(pnl / pos["invested"] * 100, 2)

            trade = {
                **pos,
                "close_date":    today,
                "close_session": session,
                "exit_price":    round(exit_price, 2),
                "exit_reason":   exit_reason,
                "pnl":           round(pnl, 2),
                "pnl_gross":     round(pnl_gross, 2),
                "costs":         round(costs, 2),
                "pnl_pct":       pnl_pct,
                "won":           won,
                "open_days":     open_days,
            }
            _record_closed_trade(book, trade)
            book["capital"] += pos["invested"] + pnl
            book["daily_pnl_today"] = book.get("daily_pnl_today", 0) + pnl

            icon = "✅" if won else "❌"
            print(f"[paper] CLOSE {icon} {ticker} | {exit_reason} | PnL ₹{pnl:+.0f} net "
                  f"(₹{costs:.0f} costs) ({pnl_pct:+.1f}%)")

            # Teach the brain — pass the BASE reason (gap suffix stripped) so the
            # ATR auto-tuner's stop_hit/target_hit matching still works.
            patterns_db = learn_from_trade(
                ticker, pos.get("patterns", []), won, pos.get("style", "swing"),
                patterns_db, exit_reason=exit_reason.replace("_gap", "").replace("_live", "")
            )
        else:
            pos["current_price"] = round(current, 2)
            pos["unrealized_pnl"] = round(
                (current - pos["entry"]) * pos["qty"] * (1 if pos["action"] == "BUY" else -1), 2
            )
            still_open.append(pos)

    book["open_positions"] = still_open
    return book, patterns_db


def _close_intraday_positions(book: dict, stock_data: Dict, patterns_db: Dict = None,
                              close_session: str = "preclose") -> Tuple2:
    """Force-close any intraday positions. Also teaches the brain from each outcome
    so intraday trades update pattern reliability too.

    close_session="intraday_close" → this is the dedicated 3:15 square-off. We
    anchor the exit to the ~3:15 reference price (price_315 if the fetcher captured
    it, else the current price) so a LATE trigger fire still books the intended
    3:15 level rather than a stale late price. close_session="preclose" is the 3:40
    backstop that mops up any intraday position the 3:15 run missed."""
    today = ist_today().isoformat()
    still_open = []
    for pos in book["open_positions"]:
        if pos.get("style") == "intraday":
            ticker  = pos["ticker"]
            data    = stock_data.get(ticker, {}).get("latest", {})
            # At the 3:15 square-off, prefer a captured 3:15 reference price so a
            # late-firing trigger doesn't book a later price. Fall back to current.
            if close_session == "intraday_close":
                current = data.get("price_315") or data.get("current_price") or data.get("close", pos["entry"])
            else:
                current = data.get("current_price") or data.get("close", pos["entry"])
            pnl_gross = (current - pos["entry"]) * pos["qty"] * (1 if pos["action"] == "BUY" else -1)
            costs     = _trade_costs(pos, current)
            pnl       = pnl_gross - costs        # NET of costs, like every close
            won       = pnl > 0
            trade   = {**pos,
                "close_date": today, "close_session": close_session,
                "exit_price": round(current, 2), "exit_reason": "intraday_forced_close",
                "pnl": round(pnl, 2), "pnl_gross": round(pnl_gross, 2),
                "costs": round(costs, 2),
                "pnl_pct": round(pnl / pos["invested"] * 100, 2),
                "won": won,
                "open_days": _days_between(pos["open_date"], today),
            }
            _record_closed_trade(book, trade)
            book["capital"] += pos["invested"] + pnl
            book["daily_pnl_today"] = book.get("daily_pnl_today", 0) + pnl
            # Teach the brain from intraday outcomes too (was previously skipped)
            if patterns_db is not None:
                patterns_db = learn_from_trade(
                    ticker, pos.get("patterns", []), won, pos.get("style", "intraday"),
                    patterns_db, exit_reason="intraday_forced_close"
                )
            print(f"[paper] INTRADAY CLOSE {ticker} @ ₹{current:.2f} | PnL ₹{pnl:+.0f}")
        else:
            still_open.append(pos)
    book["open_positions"] = still_open
    return book, patterns_db


def _mark_to_market(book: dict, stock_data: Dict) -> dict:
    for pos in book["open_positions"]:
        data = stock_data.get(pos["ticker"], {}).get("latest", {})
        current = data.get("current_price") or data.get("close", pos["entry"])
        pos["current_price"] = round(current, 2)
        pos["unrealized_pnl"] = round(
            (current - pos["entry"]) * pos["qty"] * (1 if pos["action"] == "BUY" else -1), 2
        )
        # ── MFE / MAE watermarks (how far the trade ran FOR and AGAINST us) ──────
        # Track the best (favourable) and worst (adverse) % the position reaches while
        # open, using the session high/low so intra-day extremes count. On close these
        # reveal whether stops are too tight (big MAE then recovery) or targets too
        # close (big MFE left on the table). Pure bookkeeping — affects no decision.
        entry_p = pos.get("entry", 0)
        if entry_p > 0:
            hi = data.get("session_high") or data.get("day_high") or data.get("high") or current
            lo = data.get("session_low")  or data.get("day_low")  or data.get("low")  or current
            if pos["action"] == "BUY":
                fav = (hi - entry_p) / entry_p * 100     # best move up
                adv = (lo - entry_p) / entry_p * 100     # worst move down (negative)
            else:
                fav = (entry_p - lo) / entry_p * 100     # short: best is price falling
                adv = (entry_p - hi) / entry_p * 100
            pos["mfe_pct"] = round(max(pos.get("mfe_pct", -9e9), fav), 2)
            pos["mae_pct"] = round(min(pos.get("mae_pct",  9e9), adv), 2)
    return book


def _snapshot(book: dict) -> dict:
    today = ist_today().isoformat()
    if book.get("last_snapshot_date") == today:
        return book
    total_unrealized = sum(p.get("unrealized_pnl", 0) for p in book["open_positions"])
    total_invested   = sum(p.get("invested", 0) for p in book["open_positions"])
    portfolio_value  = round(book["capital"] + total_invested + total_unrealized, 2)
    snap = {
        "date":            today,
        "portfolio_value": portfolio_value,
        "capital":         round(book["capital"], 2),
        "open_positions":  len(book["open_positions"]),
        "daily_pnl":       round(book.get("daily_pnl_today", 0), 2),
    }
    book["daily_snapshots"].append(snap)
    book["daily_snapshots"] = book["daily_snapshots"][-90:]
    book["last_snapshot_date"] = today

    # ── Drawdown tracking ─────────────────────────────────────────────────────
    values = [s["portfolio_value"] for s in book["daily_snapshots"]]
    if values:
        peak = max(values)
        current = values[-1]
        dd_pct = round((peak - current) / peak * 100, 2) if peak > 0 else 0.0
        # Running max drawdown
        max_dd = book.get("max_drawdown_pct", 0.0)
        book["max_drawdown_pct"]     = max(max_dd, dd_pct)
        book["current_drawdown_pct"] = dd_pct
        book["portfolio_peak"]       = round(peak, 2)
        # Recovery: sessions since last peak
        peak_idx = values.index(peak)
        book["sessions_since_peak"]  = len(values) - 1 - peak_idx

    return book


def _reset_daily_pnl_if_new_day(book: dict) -> dict:
    """Reset the intraday P&L exactly ONCE per calendar day, tracked by its own
    date field. (Using last_snapshot_date was subtly wrong — that's only set at
    preclose, so a mid-day call could reset again and wipe the morning's losses,
    defeating the daily-loss limit.) Idempotent: safe to call every session."""
    today = ist_today().isoformat()
    if book.get("last_pnl_reset_date") != today:
        book["daily_pnl_today"]    = 0.0
        book["last_pnl_reset_date"] = today
    return book


def _days_between(d1: str, d2: str) -> int:
    """TRADING days between two ISO dates (weekends/holidays excluded), so a
    max_held_days limit means trading days — consistent with the rest of the tool
    and with how the config comments describe it. A swing opened before a weekend
    doesn't lose 2 of its held-days to Sat/Sun."""
    try:
        from agent.trading_calendar import is_trading_day
        from datetime import timedelta
        a = date.fromisoformat(d1)
        b = date.fromisoformat(d2)
        if b <= a:
            return 0
        n = 0
        probe = a
        while probe < b:
            probe += timedelta(days=1)
            if is_trading_day(probe):
                n += 1
        return n
    except Exception:
        # Fall back to calendar days if anything goes wrong — never break an exit.
        return (date.fromisoformat(d2) - date.fromisoformat(d1)).days


# ── Stats ──────────────────────────────────────────────────────────────────────

def compute_stats(book: dict) -> dict:
    trades = book.get("closed_trades", [])
    if not trades:
        return {"total": 0, "wins": 0, "losses": 0, "win_rate": 0.0,
                "total_pnl": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "expectancy": 0.0}
    # Use .get with a pnl fallback so a legacy/partial record without "won"
    # never raises — defensiveness for older brain data.
    wins   = [t for t in trades if t.get("won", t.get("pnl", 0) > 0)]
    losses = [t for t in trades if not t.get("won", t.get("pnl", 0) > 0)]
    avg_w  = sum(t["pnl"] for t in wins)   / max(len(wins),   1)
    avg_l  = sum(t["pnl"] for t in losses) / max(len(losses), 1)

    # All-time totals: prefer lifetime aggregates if old records were ever trimmed
    # (records bounded at MAX_STORED_TRADES). Until then they equal the record
    # counts. This keeps the headline count/win-rate honest for the long haul.
    lt_w = book.get("lifetime_wins", 0)
    lt_l = book.get("lifetime_losses", 0)
    if lt_w + lt_l >= len(trades):
        n_wins, n_losses = lt_w, lt_l
        total_pnl = round(book.get("lifetime_pnl", sum(t["pnl"] for t in trades)), 2)
    else:
        n_wins, n_losses = len(wins), len(losses)
        total_pnl = round(sum(t["pnl"] for t in trades), 2)
    total = n_wins + n_losses
    wr    = n_wins / max(total, 1)
    # Expectancy: E = (WR × avg_win) + (LR × avg_loss)
    expectancy = round(wr * avg_w + (1 - wr) * avg_l, 2)
    return {
        "total":      total,
        "wins":       n_wins,
        "losses":     n_losses,
        "win_rate":   round(wr, 3),
        "total_pnl":  total_pnl,
        "avg_win":    round(avg_w, 2),
        "avg_loss":   round(avg_l, 2),
        "expectancy": expectancy,
    }


def is_ready_to_alert(stats: dict, book: dict = None) -> bool:
    """
    All three conditions must be true before we surface recommendations:
      1. Minimum number of closed paper trades (statistical sample size)
      2. Win rate at or above threshold (signal quality)
      3. Positive expectancy (edge exists)
      4. Minimum number of distinct trading DAYS observed (time-based gate)
         — prevents alerting after just a few lucky days on a hot market
    """
    if stats["total"] < MIN_TRADES_FOR_SIGNAL:
        return False
    if stats["win_rate"] < WIN_RATE_THRESHOLD:
        return False
    if stats["expectancy"] <= 0:
        return False
    # Time gate: require at least PAPER_TRADING_DAYS distinct snapshot dates
    if book is not None:
        distinct_days = len(book.get("daily_snapshots", []))
        if distinct_days < PAPER_TRADING_DAYS:
            print(f"[alert] Not ready: only {distinct_days}/{PAPER_TRADING_DAYS} paper trading days elapsed")
            return False
        # Recent-form gate: the ROLLING window must meet the same bar, not just the
        # lifetime average — old wins can't carry decayed recent form. Also gives
        # hysteresis vs the drift monitor (demote < DRIFT_WR_FLOOR, re-earn only at
        # >= WIN_RATE_THRESHOLD on recent trades), so validation can't flip-flop.
        from agent.config import DRIFT_WINDOW_TRADES
        recent = book.get("closed_trades", [])[-DRIFT_WINDOW_TRADES:]
        if len(recent) >= DRIFT_WINDOW_TRADES:
            wr_recent = sum(1 for t in recent
                            if t.get("won", t.get("pnl", 0) > 0)) / len(recent)
            if wr_recent < WIN_RATE_THRESHOLD:
                print(f"[alert] Not ready: recent-form win-rate {wr_recent*100:.0f}% "
                      f"(last {len(recent)}) below {WIN_RATE_THRESHOLD*100:.0f}%")
                return False
    return True


# type alias for readability
Tuple2 = tuple
