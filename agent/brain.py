"""
The Brain — self-improving decision engine.

This is the core intelligence of the agent. It:
1. Analyses every stock independently using all available data
2. Generates a structured "analyst opinion" per stock per session
3. Learns from outcomes — patterns that worked get higher weight, failures get penalised
4. Decides autonomously whether to open/close paper trades
5. Computes a confidence score that gates whether it tells the user anything

Think of this as an autonomous analyst that watches charts, reads news,
and gradually builds conviction through evidence, not gut feel.
"""

import json
import os
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from agent.config import (
    BRAIN_DIR, PATTERN_FILE, BRAIN_DECISIONS_FILE,
    BUY_SIGNAL_MIN_SCORE, SELL_SIGNAL_MIN_SCORE, SIGNAL_SCORE_GAP,
    ATR_STOP_MULTIPLIER, ATR_TARGET_MULTIPLIER,
    FLAT_STOP_PCT, MIN_STOP_DISTANCE_PCT,
    PATTERN_DECAY_RATE, PATTERN_DECAY_HALFLIFE_DAYS,
    MIN_PATTERN_SAMPLES, CONFIDENCE_FLOOR,
)
from agent.trading_calendar import ist_today


# ═══════════════════════════════════════════════════════════════════════════════
# PATTERN LIBRARY — the brain's learned knowledge
# ═══════════════════════════════════════════════════════════════════════════════

def load_patterns() -> Dict:
    from agent.io_safe import load_json_dict
    return load_json_dict(PATTERN_FILE)


def save_patterns(data: Dict) -> None:
    os.makedirs(BRAIN_DIR, exist_ok=True)
    with open(PATTERN_FILE, "w") as f:
        json.dump(data, f, indent=2)


def load_decisions() -> List:
    from agent.io_safe import load_json_list
    return load_json_list(BRAIN_DECISIONS_FILE)


def save_decisions(decisions: List) -> None:
    os.makedirs(BRAIN_DIR, exist_ok=True)
    decisions = decisions[-1000:]   # research/audit trail (display only, not learning)
    with open(BRAIN_DECISIONS_FILE, "w") as f:
        json.dump(decisions, f, indent=2)


# ═══════════════════════════════════════════════════════════════════════════════
# PATTERN DETECTION — rule-based, computed entirely from OHLCV
# ═══════════════════════════════════════════════════════════════════════════════

def detect_all_patterns(d: dict, prev: dict = None, prev2: dict = None) -> List[str]:
    """
    Detects candlestick + indicator patterns from a stock's latest data.
    Returns list of pattern name strings.
    """
    patterns = []
    rsi       = d.get("rsi", 50)
    macd_hist = d.get("macd_hist", 0)
    bb_pct    = d.get("bb_pct", 0.5)
    vol_rel   = d.get("vol_rel", 1.0)
    ema_short = d.get("ema_short", 1)
    ema_long  = d.get("ema_long",  1)
    ema_trend = d.get("ema_trend", 1)
    close     = d.get("close", 0)
    open_     = d.get("open",  close)
    high      = d.get("high",  close)
    low       = d.get("low",   close)
    atr_pct   = d.get("atr_pct", 2.0)
    body_pct  = d.get("body_pct", 0.5)
    uw_pct    = d.get("upper_wick_pct", 0.1)
    lw_pct    = d.get("lower_wick_pct", 0.1)
    intra_trend = d.get("intraday_trend", "neutral")
    above_vwap  = d.get("above_vwap", None)

    bullish_candle = close > open_
    bearish_candle = close < open_

    # ── Momentum ─────────────────────────────────────────────────────────────
    if rsi < 32 and macd_hist > 0:
        patterns.append("oversold_macd_reversal")
    if rsi > 68 and macd_hist < 0:
        patterns.append("overbought_macd_divergence")
    if 42 <= rsi <= 58 and macd_hist > 0 and ema_short > ema_long:
        patterns.append("momentum_continuation")
    if rsi < 45 and macd_hist > 0 and ema_short < ema_long:
        patterns.append("early_recovery")

    # ── Trend alignment ───────────────────────────────────────────────────────
    if ema_short > ema_long > ema_trend:
        patterns.append("full_bullish_alignment")
    if ema_short < ema_long < ema_trend:
        patterns.append("full_bearish_alignment")

    # ── EMA crossover (requires prev bar) ────────────────────────────────────
    if prev:
        p_short = prev.get("ema_short", ema_short)
        p_long  = prev.get("ema_long",  ema_long)
        if p_short <= p_long and ema_short > ema_long:
            patterns.append("ema_golden_cross")
        if p_short >= p_long and ema_short < ema_long:
            patterns.append("ema_death_cross")
        if prev.get("macd_hist", 0) <= 0 < macd_hist:
            patterns.append("macd_bullish_crossover")
        if prev.get("macd_hist", 0) >= 0 > macd_hist:
            patterns.append("macd_bearish_crossover")

    # ── Bollinger Bands ───────────────────────────────────────────────────────
    if bb_pct < 0.08:
        patterns.append("bb_lower_bounce")
    if bb_pct > 0.92:
        patterns.append("bb_upper_rejection")
    if 0.48 <= bb_pct <= 0.52 and bullish_candle:
        patterns.append("bb_midline_support")
    if atr_pct < 1.2:
        patterns.append("volatility_squeeze")   # often precedes a breakout

    # ── Volume ───────────────────────────────────────────────────────────────
    if vol_rel >= 2.0 and bullish_candle:
        patterns.append("volume_breakout_bullish")
    if vol_rel >= 2.0 and bearish_candle:
        patterns.append("volume_breakdown_bearish")
    if vol_rel < 0.5:
        patterns.append("low_volume_drift")   # unreliable move

    # ── Candlestick shapes ────────────────────────────────────────────────────
    if body_pct < 0.12:
        patterns.append("doji")
    if lw_pct > 0.55 and body_pct < 0.35 and bullish_candle:
        patterns.append("hammer")
    if uw_pct > 0.55 and body_pct < 0.35 and bearish_candle:
        patterns.append("shooting_star")
    if body_pct > 0.75 and bullish_candle:
        patterns.append("strong_bullish_marubozu")
    if body_pct > 0.75 and bearish_candle:
        patterns.append("strong_bearish_marubozu")

    # Dragonfly doji: very long lower wick, tiny upper wick, body at top
    if body_pct < 0.1 and lw_pct > 0.7 and uw_pct < 0.1:
        patterns.append("dragonfly_doji")

    # Gravestone doji: very long upper wick, tiny lower wick, body at bottom
    if body_pct < 0.1 and uw_pct > 0.7 and lw_pct < 0.1:
        patterns.append("gravestone_doji")

    # Spinning top: both wicks significant, small body
    if body_pct < 0.25 and uw_pct > 0.3 and lw_pct > 0.3:
        patterns.append("spinning_top")

    # Inverted hammer (at bottom of downtrend): small body, long upper wick
    if uw_pct > 0.6 and body_pct < 0.25 and lw_pct < 0.1 and bullish_candle:
        patterns.append("inverted_hammer")

    # Volume climax signals
    if vol_rel > 3.0 and rsi < 35:
        patterns.append("volume_climax_bottom")
    if vol_rel > 3.0 and rsi > 65:
        patterns.append("volume_climax_top")

    # ── RSI divergence (requires price history in d) ──────────────────────────
    # Bullish divergence: price makes lower low but RSI makes higher low
    ph = d.get("price_history", [])   # last N closes stored in latest dict
    rh = d.get("rsi_history", [])
    if len(ph) >= 5 and len(rh) >= 5:
        if ph[-1] < ph[-3] and rh[-1] > rh[-3]:
            patterns.append("rsi_bullish_divergence")
        if ph[-1] > ph[-3] and rh[-1] < rh[-3]:
            patterns.append("rsi_bearish_divergence")

    # ── 52-week proximity ─────────────────────────────────────────────────────
    wk52_high = d.get("week52_high", 0)
    wk52_low  = d.get("week52_low",  0)
    wk52_pos  = d.get("week52_position_pct", 50)
    if wk52_high and close > 0:
        if close >= wk52_high * 0.98:
            patterns.append("near_52w_high")        # potential breakout zone
        if close <= wk52_low * 1.03:
            patterns.append("near_52w_low")         # potential reversal zone
        if close > wk52_high * 1.001 and vol_rel > 1.5:
            patterns.append("52w_breakout")         # strong breakout above annual high

    # ── Supertrend (ATR-based trend filter — most used in Indian retail trading) ─
    # Supertrend = close ± (multiplier × ATR). Bull when close > upper band.
    atr_val    = d.get("atr", close * 0.02)
    st_mult    = 3.0
    st_upper   = d.get("supertrend_upper", close + st_mult * atr_val)
    st_lower   = d.get("supertrend_lower", close - st_mult * atr_val)
    st_bull    = d.get("supertrend_bull")   # pre-computed if available
    if st_bull is None:
        st_bull = close > (close - st_mult * atr_val)   # approximate
    if st_bull and bullish_candle:
        patterns.append("supertrend_bullish")
    elif not st_bull and bearish_candle:
        patterns.append("supertrend_bearish")

    # ── Pivot Points (daily — standard S1/S2/R1/R2 that every Indian trader uses) ─
    # Classic pivot: P = (H+L+C)/3, R1 = 2P-L, S1 = 2P-L (prev day bar)
    if prev:
        p_h = prev.get("high",  close)
        p_l = prev.get("low",   close)
        p_c = prev.get("close", close)
        pivot  = (p_h + p_l + p_c) / 3
        r1 = 2 * pivot - p_l
        r2 = pivot + (p_h - p_l)
        s1 = 2 * pivot - p_h
        s2 = pivot - (p_h - p_l)
        tol = atr_val * 0.3   # within 30% ATR = "near" the level

        if close > r1 - tol and vol_rel > 1.2:
            patterns.append("pivot_r1_breakout")
        if close > r2 - tol and vol_rel > 1.5:
            patterns.append("pivot_r2_breakout")
        if abs(close - s1) < tol and bullish_candle:
            patterns.append("pivot_s1_bounce")
        if abs(close - s2) < tol and bullish_candle:
            patterns.append("pivot_s2_bounce")
        if abs(close - pivot) < tol:
            patterns.append("pivot_point_test")
        if close < s1 + tol and bearish_candle:
            patterns.append("pivot_s1_breakdown")

    # ── ADX — trend strength (avoids false signals in sideways markets) ──────────
    # ADX > 25 = trending, < 20 = ranging. Real ADX is now computed in
    # data_fetcher; we fall back to a volatility proxy only if it's missing.
    # When real +DI/-DI are present we use them for direction (more accurate than
    # the candle colour), else fall back to the candle.
    adx_val   = d.get("adx", None)
    plus_di   = d.get("plus_di")
    minus_di  = d.get("minus_di")
    if adx_val is None:
        vol_10d = d.get("volatility_10d", 1.5)
        adx_val = min(50, vol_10d * 15)   # rough proxy when real ADX unavailable
    up_dir   = (plus_di > minus_di) if (plus_di is not None and minus_di is not None) else bullish_candle
    down_dir = (minus_di > plus_di) if (plus_di is not None and minus_di is not None) else bearish_candle
    if adx_val > 25 and up_dir:
        patterns.append("adx_strong_trend_up")
    elif adx_val > 25 and down_dir:
        patterns.append("adx_strong_trend_down")
    elif adx_val < 18:
        patterns.append("adx_ranging_market")   # reduce conviction in all signals

    # ── Stochastic RSI (faster RSI-of-RSI — catches turns earlier) ───────────────
    stoch_rsi = d.get("stoch_rsi", None)
    if stoch_rsi is None and len(rh := d.get("rsi_history", [])) >= 5:
        # Compute %K from RSI history: (current - min) / (max - min)
        rsi_min = min(rh[-5:])
        rsi_max = max(rh[-5:])
        stoch_rsi = (rsi - rsi_min) / (rsi_max - rsi_min + 1e-9) * 100
    if stoch_rsi is not None:
        if stoch_rsi < 20 and bullish_candle:
            patterns.append("stoch_rsi_oversold_reversal")
        elif stoch_rsi > 80 and bearish_candle:
            patterns.append("stoch_rsi_overbought_reversal")
        if prev:
            prev_rh = prev.get("rsi_history", [])
            if prev_rh and len(prev_rh) >= 5:
                prev_srsi = (prev.get("rsi", 50) - min(prev_rh[-5:])) / (max(prev_rh[-5:]) - min(prev_rh[-5:]) + 1e-9) * 100
                if prev_srsi < 20 and stoch_rsi >= 20:
                    patterns.append("stoch_rsi_bullish_cross")
                elif prev_srsi > 80 and stoch_rsi <= 80:
                    patterns.append("stoch_rsi_bearish_cross")

    # ── MACD divergence (separate from crossover — reversal signal) ───────────────
    macd_h    = d.get("macd_hist", 0)
    ph_list   = d.get("price_history", [])
    macd_hist_h = d.get("macd_hist_history", [])
    if len(ph_list) >= 5 and len(macd_hist_h) >= 5:
        price_falling = ph_list[-1] < ph_list[-3]
        macd_rising   = macd_hist_h[-1] > macd_hist_h[-3]
        price_rising  = ph_list[-1] > ph_list[-3]
        macd_falling  = macd_hist_h[-1] < macd_hist_h[-3]
        if price_falling and macd_rising and macd_h < 0:
            patterns.append("macd_bullish_divergence")   # strong buy
        if price_rising and macd_falling and macd_h > 0:
            patterns.append("macd_bearish_divergence")   # strong sell

    # ── Ichimoku Cloud signals (Kumo) ─────────────────────────────────────────────
    # We proxy with a simple tenkan/kijun from price history if full Ichimoku not computed
    if len(ph_list) >= 26:
        tenkan  = (max(ph_list[-9:])  + min(ph_list[-9:]))  / 2   # 9-period midpoint
        kijun   = (max(ph_list[-26:]) + min(ph_list[-26:])) / 2   # 26-period midpoint
        senkou_a = (tenkan + kijun) / 2                             # cloud top/bottom
        senkou_b = (max(ph_list[-52:]) + min(ph_list[-52:])) / 2 if len(ph_list) >= 52 else kijun
        cloud_top    = max(senkou_a, senkou_b)
        cloud_bottom = min(senkou_a, senkou_b)
        if close > cloud_top and tenkan > kijun:
            patterns.append("ichimoku_bullish_kumo")   # price above cloud, TK bullish
        elif close < cloud_bottom and tenkan < kijun:
            patterns.append("ichimoku_bearish_kumo")   # price below cloud, TK bearish
        elif cloud_bottom <= close <= cloud_top:
            patterns.append("ichimoku_inside_kumo")    # inside cloud = uncertainty
        if prev and close > tenkan and prev.get("close", close) <= tenkan:
            patterns.append("ichimoku_tk_cross_bullish")
        if prev and close < tenkan and prev.get("close", close) >= tenkan:
            patterns.append("ichimoku_tk_cross_bearish")

    # ── Price-Volume Trend (PVT) proxy ────────────────────────────────────────────
    # PVT = cumulative (close_change_pct × volume). Rising PVT with price = confirmed.
    vol_hist = d.get("volume_history_20d", [])
    if len(ph_list) >= 5 and len(vol_hist) >= 5:
        pvt_changes = []
        for i in range(1, min(5, len(ph_list), len(vol_hist))):
            pct = (ph_list[-i] - ph_list[-i-1]) / (ph_list[-i-1] + 1e-9)
            pvt_changes.append(pct * vol_hist[-i])
        pvt_trend = sum(pvt_changes)
        if pvt_trend > 0 and bullish_candle:
            patterns.append("pvt_accumulation")
        elif pvt_trend < 0 and bearish_candle:
            patterns.append("pvt_distribution")

    # ── VWAP deviation (institutional reference — critical for Indian markets) ────
    vwap      = d.get("vwap", None)
    if vwap and vwap > 0 and close > 0:
        vwap_dev_pct = (close - vwap) / vwap * 100
        if vwap_dev_pct > 0.5 and bullish_candle:
            patterns.append("above_vwap_strong")
        elif vwap_dev_pct < -0.5 and bearish_candle:
            patterns.append("below_vwap_strong")
        elif abs(vwap_dev_pct) < 0.15:
            patterns.append("vwap_magnet")   # price hugging VWAP = indecision

    # ── Gap analysis (overnight gaps are critical in Indian markets) ───────────────
    if prev:
        prev_close = prev.get("close", close)
        if prev_close > 0:
            gap_pct = (open_ - prev_close) / prev_close * 100
            if gap_pct > 1.5 and bullish_candle:
                patterns.append("gap_up_continuation")
            elif gap_pct < -1.5 and bearish_candle:
                patterns.append("gap_down_continuation")
            elif gap_pct > 1.0 and bearish_candle:
                patterns.append("gap_up_reversal")   # fade the gap
            elif gap_pct < -1.0 and bullish_candle:
                patterns.append("gap_down_reversal")  # buy the gap-down

    # ── Intraday alignment (from 5-min data) ─────────────────────────────────
    if intra_trend == "bullish" and above_vwap is True:
        patterns.append("intraday_bullish_vwap")
    if intra_trend == "bearish" and above_vwap is False:
        patterns.append("intraday_bearish_vwap")
    if d.get("intraday_vol_surge") and intra_trend == "bullish":
        patterns.append("intraday_vol_surge_up")

    # ── Multi-candle patterns (require prev bar) ──────────────────────────────
    if prev:
        p_close = prev.get("close", close)
        p_open  = prev.get("open",  p_close)
        p_high  = prev.get("high",  p_close)
        p_low   = prev.get("low",   p_close)
        p_body  = abs(p_close - p_open)
        curr_body = abs(close - open_)

        # Bullish engulfing: prev bearish, current bullish body engulfs prev
        if p_close < p_open and close > open_ and open_ < p_close and close > p_open:
            patterns.append("engulfing_bullish")

        # Bearish engulfing
        if p_close > p_open and close < open_ and open_ > p_close and close < p_open:
            patterns.append("engulfing_bearish")

        # Bullish harami: small bullish inside large bearish
        if p_close < p_open and p_body > 0 and close > open_:
            if open_ > p_close and close < p_open and curr_body < p_body * 0.5:
                patterns.append("bullish_harami")

        # Bearish harami
        if p_close > p_open and p_body > 0 and close < open_:
            if open_ < p_close and close > p_open and curr_body < p_body * 0.5:
                patterns.append("bearish_harami")

        # Tweezer bottom: both lows nearly equal, bullish reversal
        if abs(low - p_low) / (p_low + 1e-9) < 0.002 and close > open_ and p_close < p_open:
            patterns.append("tweezer_bottom")

        # Tweezer top
        if abs(high - p_high) / (p_high + 1e-9) < 0.002 and close < open_ and p_close > p_open:
            patterns.append("tweezer_top")

        # Inside bar (consolidation)
        if high < p_high and low > p_low:
            patterns.append("inside_bar")

        # Outside bar (volatility expansion)
        if high > p_high and low < p_low:
            patterns.append("outside_bar")

        # Piercing line: prev bearish, current opens below prev low, closes above prev midpoint
        if p_close < p_open:
            p_mid = (p_open + p_close) / 2
            if open_ < p_low and close > p_mid and close < p_open:
                patterns.append("piercing_line")

        # Dark cloud cover
        if p_close > p_open:
            p_mid = (p_open + p_close) / 2
            if open_ > p_high and close < p_mid and close > p_close:
                patterns.append("dark_cloud_cover")

    # ── Three-candle patterns (require prev2) ────────────────────────────────
    if prev and prev2:
        p2_close = prev2.get("close", close)
        p2_open  = prev2.get("open",  p2_close)
        p_close2 = prev.get("close", close)
        p_open2  = prev.get("open",  p_close2)

        # Morning star: bearish, small/doji, bullish
        p2_bearish = p2_close < p2_open
        p_small    = abs(p_close2 - p_open2) < abs(p2_close - p2_open) * 0.3
        curr_bull  = close > open_
        p2_mid     = (p2_open + p2_close) / 2
        if p2_bearish and p_small and curr_bull and close > p2_mid:
            patterns.append("morning_star")

        # Evening star: bullish, small/doji, bearish
        p2_bullish = p2_close > p2_open
        curr_bear  = close < open_
        p2_mid2    = (p2_open + p2_close) / 2
        if p2_bullish and p_small and curr_bear and close < p2_mid2:
            patterns.append("evening_star")

        # Three white soldiers: 3 consecutive bullish, each higher close
        if (close > open_ and p_close2 > p_open2 and p2_close > p2_open
                and close > p_close2 > p2_close):
            patterns.append("three_white_soldiers")

        # Three black crows
        if (close < open_ and p_close2 < p_open2 and p2_close < p2_open
                and close < p_close2 < p2_close):
            patterns.append("three_black_crows")

    return list(set(patterns))   # deduplicate


# Signal character sets — which fired patterns imply which trading horizon.
# (Kept consistent with recommendations._classify_trade_type so the paper trade
#  and the recommendation the user sees always agree on the horizon.)
_INTRADAY_PATTERNS = {
    "gap_up_continuation", "gap_down_continuation", "gap_up_reversal",
    "gap_down_reversal", "above_vwap_strong", "below_vwap_strong", "vwap_magnet",
    "volume_climax_top", "volume_climax_bottom", "pivot_r1_breakout",
    "pivot_s1_bounce", "pivot_point_test", "intraday_bullish_vwap",
    "intraday_bearish_vwap", "intraday_vol_surge_up",
}
_SWING_PATTERNS = {
    "supertrend_bullish", "supertrend_bearish", "ichimoku_bullish_kumo",
    "macd_bullish_divergence", "macd_bearish_divergence", "52w_breakout",
    "pivot_r2_breakout", "adx_strong_trend_up", "adx_strong_trend_down",
    "engulfing_bullish", "morning_star", "three_white_soldiers",
}


def _classify_style(d: dict, patterns: List[str], tk_known: dict, signal: str) -> str:
    """Classify the trade horizon — intraday / swing / long_term — from the same
    signals recommendations use, so the paper trade MATCHES the shown horizon.

    • long_term: only for a BUY in a genuinely strong fundamental + uptrend name
      (a real positional hold). Shorts are never held long-term.
    • intraday: same-day-character signals, unless the stock has learned it's a
      swing name.
    • swing: the default multi-day hold.
    """
    pset = set(patterns)
    intraday_hits = len(pset & _INTRADAY_PATTERNS)
    swing_hits    = len(pset & _SWING_PATTERNS)
    learned       = tk_known.get("preferred_style", "swing")

    fund_strength = d.get("fund_strength", 0) or 0
    roe   = d.get("roe", 0) or 0
    roce  = d.get("roce", 0) or 0
    de    = d.get("debt_equity")
    rev_g = d.get("revenue_growth_pct", 0) or 0
    trend = d.get("trend_10d") or d.get("hist_long_trend") or ""
    accumulating = d.get("delivery_signal", "neutral") in ("accumulation", "strong_accumulation")
    strong_fundamentals = (
        fund_strength >= 65 and roe >= 12 and roce >= 12
        and (de is None or de < 1.0) and rev_g >= 0
    )

    if signal == "BUY" and strong_fundamentals and \
       trend in ("up", "strong_up", "uptrend", "strong_uptrend") and (swing_hits or accumulating):
        return "long_term"
    if intraday_hits > swing_hits and learned != "swing":
        return "intraday"
    return "swing"


# ═══════════════════════════════════════════════════════════════════════════════
# ANALYST OPINION — per-stock, per-session structured assessment
# ═══════════════════════════════════════════════════════════════════════════════

def analyse_stock(
    ticker: str,
    stock_entry: dict,
    patterns_db: Dict,
    sentiment: dict,
    session: str,
) -> dict:
    """
    Produces a structured analyst opinion for one stock.
    This is what the agent 'thinks' about the stock right now.
    """
    if not stock_entry or "latest" not in stock_entry:
        return {"ticker": ticker, "signal": "NO_DATA", "score": 0}

    d = stock_entry["latest"]
    prev  = stock_entry.get("prev_bar", {})
    prev2 = stock_entry.get("prev2_bar", {})
    patterns = detect_all_patterns(d, prev if prev else None, prev2 if prev2 else None)
    tk_known  = patterns_db.get(ticker, {})
    reliable  = tk_known.get("reliable_patterns", {})
    # GLOBAL (cross-ticker) pattern reliability — pooled market-wide, so a pattern's
    # real edge is known even when THIS ticker has only 0-2 samples of it (the norm).
    global_pats = patterns_db.get("__GLOBAL__", {}).get("patterns", {})

    def _blended_rel(pattern):
        """Reliability for a pattern, blending the per-ticker record with the global
        pooled one. Per-ticker dominates once it has real samples (a pattern can
        behave differently on a given stock), but until then the global signal fills
        the vacuum instead of defaulting to a blind 0.5. Returns (rel, sample)."""
        info  = reliable.get(pattern, {})
        t_w, t_l = info.get("wins", 0), info.get("losses", 0)
        t_n = t_w + t_l
        g = global_pats.get(pattern, {})
        g_rel, g_n = g.get("reliability", 0.5), (g.get("wins", 0) + g.get("losses", 0))
        if t_n >= 3:                       # enough local evidence — trust the stock
            return info.get("reliability", 0.5), t_n
        if g_n >= 4:                       # thin locally but global has spoken
            # weight the local (if any) with the global by their sample sizes
            t_rel = info.get("reliability", 0.5)
            blended = (t_rel * t_n + g_rel * g_n) / (t_n + g_n)
            return round(blended, 3), t_n + g_n
        return info.get("reliability", 0.5), t_n   # neither has evidence → base 0.5

    # ── Score buy vs sell ─────────────────────────────────────────────────────
    buy_score  = 0
    sell_score = 0
    buy_reasons  = []
    sell_reasons = []

    def _score(pattern, side, pts, reason):
        nonlocal buy_score, sell_score
        info  = reliable.get(pattern, {})
        rel, sample = _blended_rel(pattern)

        # Drop a pattern proven unreliable either on THIS ticker or market-wide.
        has_evidence = bool(info) or (pattern in global_pats
                                      and (global_pats[pattern].get("wins", 0)
                                           + global_pats[pattern].get("losses", 0)) >= 4)
        if rel < CONFIDENCE_FLOOR and has_evidence:
            return   # pattern is proven unreliable (local or global) — ignore

        # ── Outcome-weighted scoring ───────────────────────────────────────────
        # Lean HARDER on a pattern's real win-rate, but only as the sample grows —
        # so 1-2 lucky/unlucky trades don't swing it, while a genuinely proven
        # pattern (many trades) gets a strong boost and a proven loser gets cut.
        #   confidence ramps 0→1 over the first ~10 trades on this pattern.
        if sample <= 0:
            mult = 1.0   # never traded — use the base points as-is
        else:
            confidence = min(1.0, sample / 10.0)
            # base gentle scaling (as before) blended toward an aggressive,
            # win-rate-driven multiplier the more evidence we have.
            gentle     = 0.7 + 0.6 * rel                # ~0.94–1.30x
            aggressive = 0.4 + 1.4 * rel                # ~0.4x (loser) – 1.8x (winner)
            mult = gentle * (1 - confidence) + aggressive * confidence
        weighted = pts * mult
        if side == "buy":
            buy_score  += weighted
            buy_reasons.append(reason)
        else:
            sell_score += weighted
            sell_reasons.append(reason)

    # Base indicator scores
    rsi       = d.get("rsi", 50)
    macd_hist = d.get("macd_hist", 0)
    ema_short = d.get("ema_short", 1)
    ema_long  = d.get("ema_long",  1)
    ema_trend = d.get("ema_trend", 1)
    vol_rel   = d.get("vol_rel", 1)
    bb_pct    = d.get("bb_pct", 0.5)
    atr_pct   = d.get("atr_pct", 2)

    # EMA structure
    if ema_short > ema_long > ema_trend:
        buy_score += 2; buy_reasons.append("All EMAs stacked bullish")
    elif ema_short < ema_long < ema_trend:
        sell_score += 2; sell_reasons.append("All EMAs stacked bearish")
    elif ema_short > ema_long:
        buy_score += 1; buy_reasons.append("Short EMA above long EMA")
    elif ema_short < ema_long:
        sell_score += 1; sell_reasons.append("Short EMA below long EMA")

    # RSI
    if 38 <= rsi <= 55:
        buy_score += 1; buy_reasons.append(f"RSI={rsi:.0f} in healthy buy zone")
    elif rsi < 32:
        buy_score += 1.5; buy_reasons.append(f"RSI={rsi:.0f} oversold — reversal watch")
    elif rsi > 70:
        sell_score += 1.5; sell_reasons.append(f"RSI={rsi:.0f} overbought")
    elif rsi > 62:
        sell_score += 0.5; sell_reasons.append(f"RSI={rsi:.0f} elevated")

    # MACD
    if macd_hist > 0:
        buy_score += 1; buy_reasons.append("MACD histogram positive")
    elif macd_hist < 0:
        sell_score += 1; sell_reasons.append("MACD histogram negative")

    # Bollinger Bands
    if bb_pct < 0.15:
        buy_score += 1; buy_reasons.append("Near lower Bollinger Band")
    elif bb_pct > 0.85:
        sell_score += 1; sell_reasons.append("Near upper Bollinger Band")

    # Volume
    if vol_rel >= 1.4:
        if buy_score > sell_score:
            buy_score += 1; buy_reasons.append(f"High volume confirmation ({vol_rel:.1f}x avg)")
        else:
            sell_score += 1; sell_reasons.append(f"High volume confirmation ({vol_rel:.1f}x avg)")

    # News sentiment — use weighted score if available, else raw
    news_score = sentiment.get("weighted_score",
                               sentiment.get("score", 0)) if sentiment else 0
    news_trend = sentiment.get("trend", "stable") if sentiment else "stable"
    # Weight news by how PREDICTIVE it has proven on THIS stock (forward-tested
    # by news_learning): proven-predictive news counts up to ~1.4x, proven-noise
    # fades toward 0.6x, unknown = 1.0x.
    try:
        from agent.news_learning import news_weight
        _nw = news_weight(ticker)
    except Exception:
        _nw = 1.0
    if news_score > 0.15:
        buy_score += 0.5 * _nw
        buy_reasons.append(f"Positive news sentiment ({news_score:.2f}"
                           + (f", news {_nw:.1f}x reliable here" if _nw != 1.0 else "") + ")")
        if news_trend == "improving":
            buy_score += 0.3 * _nw; buy_reasons.append("News sentiment improving across sessions")
    elif news_score < -0.15:
        sell_score += 0.5 * _nw
        sell_reasons.append(f"Negative news sentiment ({news_score:.2f}"
                            + (f", news {_nw:.1f}x reliable here" if _nw != 1.0 else "") + ")")
        if news_trend == "worsening":
            sell_score += 0.3 * _nw; sell_reasons.append("News sentiment worsening across sessions")

    # Learned pattern scores
    for p in patterns:
        if p in reliable:
            rel = reliable[p]["reliability"]
            total = reliable[p]["wins"] + reliable[p]["losses"]
            if total < MIN_PATTERN_SAMPLES:
                continue
            if rel >= 0.55:
                _score(p, "buy", 1.5, f"Learned bullish pattern: {p} (rel={rel:.0%})")
            elif rel <= 0.40:
                _score(p, "sell", 1.5, f"Learned bearish context: {p} (rel={rel:.0%})")

    # Multi-candle bullish patterns — high conviction signals
    BULLISH_MULTI = {"engulfing_bullish", "morning_star", "three_white_soldiers",
                     "bullish_harami", "piercing_line", "tweezer_bottom", "dragonfly_doji", "inverted_hammer"}
    BEARISH_MULTI = {"engulfing_bearish", "evening_star", "three_black_crows",
                     "bearish_harami", "dark_cloud_cover", "tweezer_top", "gravestone_doji"}

    for p in patterns:
        if p in BULLISH_MULTI:
            buy_score += 2.5; buy_reasons.append(f"Candlestick: {p.replace('_', ' ')}")
        elif p in BEARISH_MULTI:
            sell_score += 2.5; sell_reasons.append(f"Candlestick: {p.replace('_', ' ')}")

    if "volume_climax_bottom" in patterns:
        buy_score += 1.5; buy_reasons.append("Volume climax at low — potential capitulation reversal")
    if "volume_climax_top" in patterns:
        sell_score += 1.5; sell_reasons.append("Volume climax at high — potential distribution")

    # ── RSI divergence (strong reversal signals) ──────────────────────────────
    if "rsi_bullish_divergence" in patterns:
        buy_score += 2.0; buy_reasons.append("RSI bullish divergence — price lower but RSI higher")
    if "rsi_bearish_divergence" in patterns:
        sell_score += 2.0; sell_reasons.append("RSI bearish divergence — price higher but RSI lower")

    # ── 52-week position signals ──────────────────────────────────────────────
    if "52w_breakout" in patterns:
        buy_score += 2.5; buy_reasons.append("52-week breakout on high volume — strong momentum")
    if "near_52w_high" in patterns and buy_score > sell_score:
        buy_score += 0.8; buy_reasons.append("Near 52-week high — potential breakout zone")
    if "near_52w_low" in patterns and rsi < 40:
        buy_score += 1.2; buy_reasons.append("Near 52-week low with oversold RSI — reversal setup")

    # ── Earnings risk penalty ─────────────────────────────────────────────────
    days_to_earnings = d.get("days_to_earnings")
    if days_to_earnings is not None and 0 <= days_to_earnings <= 5:
        buy_score  *= 0.6   # reduce conviction near earnings — gap risk
        sell_score *= 0.6
        buy_reasons.append(f"⚠ Earnings in {days_to_earnings}d — position size reduced")

    # ── Sector momentum bonus/penalty ─────────────────────────────────────────
    sector_momentum = d.get("sector_momentum", 0.0)   # -1 to +1, set by sector tracker
    if sector_momentum > 0.3 and buy_score > sell_score:
        buy_score += 0.5; buy_reasons.append(f"Sector tailwind (momentum={sector_momentum:.2f})")
    elif sector_momentum < -0.3 and buy_score > sell_score:
        buy_score -= 0.5; buy_reasons.append(f"Sector headwind (momentum={sector_momentum:.2f})")

    # ── Supertrend ────────────────────────────────────────────────────────────────
    if "supertrend_bullish" in patterns:
        buy_score += 1.5; buy_reasons.append("Supertrend bullish — price above trend band")
    if "supertrend_bearish" in patterns:
        sell_score += 1.5; sell_reasons.append("Supertrend bearish — price below trend band")

    # ── ADX trend strength filter ─────────────────────────────────────────────────
    if "adx_ranging_market" in patterns:
        # Reduce conviction when market is sideways — all signals less reliable
        buy_score  *= 0.75; sell_score *= 0.75
        buy_reasons.append("ADX low — market ranging, signals less reliable")
    if "adx_strong_trend_up" in patterns:
        buy_score += 1.0; buy_reasons.append("ADX strong trend — directional move confirmed")
    if "adx_strong_trend_down" in patterns:
        sell_score += 1.0; sell_reasons.append("ADX strong trend — downside momentum confirmed")

    # ── Pivot Points ──────────────────────────────────────────────────────────────
    if "pivot_r1_breakout" in patterns:
        buy_score += 1.5; buy_reasons.append("Broke above Pivot R1 with volume — bullish")
    if "pivot_r2_breakout" in patterns:
        buy_score += 2.0; buy_reasons.append("Broke above Pivot R2 — strong momentum")
    if "pivot_s1_bounce" in patterns:
        buy_score += 1.5; buy_reasons.append("Bounced off Pivot S1 support")
    if "pivot_s2_bounce" in patterns:
        buy_score += 2.0; buy_reasons.append("Bounced off Pivot S2 — strong support held")
    if "pivot_s1_breakdown" in patterns:
        sell_score += 1.5; sell_reasons.append("Broke below Pivot S1 support — bearish")
    if "pivot_point_test" in patterns and buy_score > sell_score:
        buy_score += 0.5; buy_reasons.append("Testing pivot point — decision zone")

    # ── Stochastic RSI ────────────────────────────────────────────────────────────
    if "stoch_rsi_bullish_cross" in patterns:
        buy_score += 1.5; buy_reasons.append("StochRSI crossed above oversold — early buy signal")
    if "stoch_rsi_bearish_cross" in patterns:
        sell_score += 1.5; sell_reasons.append("StochRSI crossed below overbought — early sell signal")
    if "stoch_rsi_oversold_reversal" in patterns:
        buy_score += 1.0; buy_reasons.append("StochRSI oversold with bullish candle — reversal")
    if "stoch_rsi_overbought_reversal" in patterns:
        sell_score += 1.0; sell_reasons.append("StochRSI overbought with bearish candle — reversal")

    # ── MACD divergence ───────────────────────────────────────────────────────────
    if "macd_bullish_divergence" in patterns:
        buy_score += 2.0; buy_reasons.append("MACD bullish divergence — momentum reversing despite lower price")
    if "macd_bearish_divergence" in patterns:
        sell_score += 2.0; sell_reasons.append("MACD bearish divergence — momentum fading despite higher price")

    # ── Ichimoku Cloud ────────────────────────────────────────────────────────────
    if "ichimoku_bullish_kumo" in patterns:
        buy_score += 2.0; buy_reasons.append("Above Ichimoku cloud with bullish TK cross — strong uptrend")
    if "ichimoku_bearish_kumo" in patterns:
        sell_score += 2.0; sell_reasons.append("Below Ichimoku cloud — strong downtrend confirmed")
    if "ichimoku_tk_cross_bullish" in patterns:
        buy_score += 1.5; buy_reasons.append("Ichimoku TK bullish cross — momentum turning up")
    if "ichimoku_tk_cross_bearish" in patterns:
        sell_score += 1.5; sell_reasons.append("Ichimoku TK bearish cross — momentum turning down")
    if "ichimoku_inside_kumo" in patterns:
        buy_score  *= 0.85; sell_score *= 0.85   # inside cloud = uncertainty, reduce all conviction

    # ── Price-Volume Trend ────────────────────────────────────────────────────────
    if "pvt_accumulation" in patterns:
        buy_score += 1.0; buy_reasons.append("PVT accumulation — volume-weighted buying pressure building")
    if "pvt_distribution" in patterns:
        sell_score += 1.0; sell_reasons.append("PVT distribution — volume-weighted selling pressure")

    # ── VWAP deviation ────────────────────────────────────────────────────────────
    if "above_vwap_strong" in patterns:
        buy_score += 1.0; buy_reasons.append("Holding above VWAP — institutional support")
    if "below_vwap_strong" in patterns:
        sell_score += 1.0; sell_reasons.append("Below VWAP — institutional selling pressure")

    # ── Gap analysis (Indian market specific — gaps set intraday sentiment) ────────
    if "gap_up_continuation" in patterns:
        buy_score += 1.5; buy_reasons.append("Gap up with bullish follow-through — momentum")
    if "gap_down_reversal" in patterns:
        buy_score += 1.0; buy_reasons.append("Gap down reversal — buyers stepping in at lower open")
    if "gap_down_continuation" in patterns:
        sell_score += 1.5; sell_reasons.append("Gap down continuation — selling pressure from open")
    if "gap_up_reversal" in patterns:
        sell_score += 1.0; sell_reasons.append("Gap up fade — selling into strength")

    # ── Delivery % bonus/penalty (institutional conviction signal) ─────────────
    delivery_signal = d.get("delivery_signal", "neutral")
    delivery_pct    = d.get("delivery_pct", 0.0)
    if delivery_signal == "strong_accumulation":
        buy_score  += 3.0; buy_reasons.append(f"High delivery {delivery_pct:.0f}% — strong institutional accumulation")
    elif delivery_signal == "accumulation":
        buy_score  += 1.5; buy_reasons.append(f"Delivery {delivery_pct:.0f}% above avg — institutional buying")
    elif delivery_signal == "distribution":
        sell_score += 2.0; sell_reasons.append(f"Low delivery {delivery_pct:.0f}% — institutional distribution / intraday churn")
    elif delivery_signal == "weak":
        if buy_score > sell_score:
            buy_score -= 1.0; buy_reasons.append(f"Delivery {delivery_pct:.0f}% weak — move may be intraday driven")

    # ── Historical regime context (from 2-year history engine) ─────────────────
    # These fields are injected into latest{} by main.py from history_context.json.
    # They let the brain reason about WHERE in its long-term life a stock is, and
    # adapt to the stock's own personality.
    hist_long_trend = d.get("hist_long_trend")        # strong_uptrend / uptrend / ...
    hist_52w_pos    = d.get("hist_pct_of_52w_range")  # 0=at 52w low, 100=at 52w high
    hist_vol_state  = d.get("hist_vol_state")         # elevated / normal / compressed
    hist_drawdown   = d.get("hist_drawdown_from_high")
    personality     = d.get("hist_personality")       # trender / mean_reverter / choppy

    if hist_long_trend in ("strong_uptrend", "uptrend"):
        if buy_score > sell_score:
            buy_score += 1.0; buy_reasons.append(f"In a long-term {hist_long_trend.replace('_',' ')} (2yr) — trend on our side")
    elif hist_long_trend in ("strong_downtrend", "downtrend"):
        if sell_score > buy_score:
            sell_score += 1.0; sell_reasons.append(f"In a long-term {hist_long_trend.replace('_',' ')} (2yr)")
        elif buy_score > sell_score:
            buy_score -= 0.8; buy_reasons.append("⚠ Buying against a long-term downtrend — lower conviction")

    if hist_52w_pos is not None:
        if hist_52w_pos >= 92 and buy_score > sell_score:
            buy_score += 0.8; buy_reasons.append(f"Near 52-week high ({hist_52w_pos:.0f}% of range) — breakout zone")
        elif hist_52w_pos <= 12 and rsi < 40:
            buy_score += 1.0; buy_reasons.append(f"Near 52-week low ({hist_52w_pos:.0f}% of range) + oversold — value reversal setup")

    # ── MEAN-REVERSION: buy the dip (the PRIMARY edge, proven by backtest) ──────
    # A 2-year backtest on 107 Nifty-100 stocks (weekly) was decisive: buying a
    # ~10% dip below the 20-week average and holding ~8 weeks returned +3.3%/trade
    # at 63% win rate, robust across ALL 20 parameter combos and not outlier-driven.
    # The OPPOSITE (momentum/breakout entries with tight stops — what the tool used
    # to do) backtested NEGATIVE. So this is now the tool's core setup: buy quality
    # stocks that have dropped meaningfully below their longer-term average, as long
    # as they are NOT in a structural downtrend (avoid falling knives).
    #
    # Dip proxy: price below the ~50-day EMA trend line, corroborated by the 2-year
    # drawdown-from-high and 3-month return. The deeper the dip on a non-broken
    # stock, the stronger the buy.
    # The DAILY backtest refined this precisely: a 5% dip LOSES, an 8%+ dip on a
    # NON-BROKEN stock WINS (+3.2%/62%). Two hard requirements:
    #   (a) DEEP dip: price >= 8% below its ~50-day average (shallow dips are noise)
    #   (b) NOT BROKEN: the long-term trend isn't collapsing (filters falling knives
    #       like PAYTM/HOMEFIRST that kept dropping after we bought the dip).
    ema_trend_val = d.get("ema_trend", 0)
    close_now     = d.get("close", 0)
    dip_vs_ema = ((ema_trend_val - close_now) / ema_trend_val) if ema_trend_val else 0  # +ve = below MA
    drawdown   = hist_drawdown or 0            # % off the 2yr high (positive number)
    ret_3m     = d.get("hist_ret_3m")
    ret_6m     = d.get("hist_ret_6m")
    # "Not broken" = long-term structure intact (filters falling knives). Two signals
    # must agree, and they must agree COHERENTLY — the old version let the 52w-low
    # check veto a stock that the trend+momentum checks called healthy (e.g. HOMEFIRST:
    # strong_uptrend, +30% 6m, but a sharp recent dip read pos52=0, so it was wrongly
    # rejected). Fix: a stock in a confirmed UPTREND with positive 6m momentum is NOT a
    # knife regardless of its 52w position — the fresh-52w-low veto only applies when
    # the stock is NOT already proven healthy by trend+momentum.
    _trend_ok = hist_long_trend not in ("strong_downtrend", "downtrend")
    _mom_ok   = (ret_6m is None or ret_6m > -18)
    _proven_strong = hist_long_trend in ("uptrend", "strong_uptrend") and (ret_6m is None or ret_6m > 0)
    _not_fresh_low = _proven_strong or (hist_52w_pos is None or hist_52w_pos > 15)
    not_broken = _trend_ok and _mom_ok and _not_fresh_low
    # FUNDAMENTAL QUALITY GATE (idea adapted from the trader-skill screener): a dip
    # is only safe to buy if the COMPANY is sound. Our worst losers were technically
    # "not broken" but fundamentally rotten (PAYTM ROCE 1.6/PE 181, HOMEFIRST ROCE 5)
    # — weak businesses that dipped and kept falling. This gate blocks those and shows
    # its work. Loaded lazily so analyse_stock's signature is unchanged.
    quality_ok = True
    quality_checks = []
    try:
        from agent.fundamentals_fetcher import quality_gate, load_fundamentals
        _fund = load_fundamentals().get(ticker, {})
        if _fund:
            _qg = quality_gate(_fund, ticker)
            quality_ok = _qg["pass"]
            quality_checks = _qg["checks"]
    except Exception:
        quality_ok = True   # no fundamentals -> don't block (fail-open, stays honest)

    is_dip_buy = False
    if not_broken and quality_ok and dip_vs_ema >= 0.08:   # DEEP dip on a QUALITY stock
        is_dip_buy = True
        if dip_vs_ema >= 0.12:
            buy_score += 4.5
            buy_reasons.append(f"DEEP-DIP BUY: {dip_vs_ema*100:.0f}% below trend average on a structurally "
                               f"intact stock — backtested +3.2%/trade, 62% win at this depth")
        else:
            buy_score += 3.5
            buy_reasons.append(f"DEEP-DIP BUY: {dip_vs_ema*100:.0f}% below trend average, trend intact — "
                               f"mean-reversion setup (backtest-positive)")
        # A deep 2-year drawdown on a stock still structurally intact is the sweet
        # spot — fear overshot, recovery odds are high.
        if drawdown >= 15:
            buy_score += 1.0
            buy_reasons.append(f"Down {drawdown:.0f}% from 2yr high but structure intact — value reversal")
        # RSI oversold confirms the dip is stretched (extra conviction)
        if rsi < 40:
            buy_score += 1.0
            buy_reasons.append(f"RSI {rsi:.0f} oversold — dip is stretched, snap-back likely")
        # Quality adds conviction — a top-quality business dipping is the best setup.
        _qpass = sum(1 for c in quality_checks if c.get("ok"))
        buy_reasons.append(f"Quality gate PASSED ({_qpass}/{len(quality_checks)} checks) — "
                           f"sound business, so the dip should recover not keep falling")
    elif not_broken and dip_vs_ema >= 0.08 and not quality_ok:
        # A deep dip we are SKIPPING because the business is weak — this is the
        # falling-knife filter working. Record why, transparently.
        _ff = ", ".join(c["rule"].split("(")[0].strip() for c in quality_checks
                        if not c.get("ok") and c.get("fatal", True))
        buy_reasons.append(f"⚠ Deep dip SKIPPED — fundamentals too weak (failed: {_ff}). "
                           f"A weak business that dips is a falling knife, not a bargain")

    # Chasing strength backtested NEGATIVE on this market — penalise buying extension.
    if dip_vs_ema <= -0.10 and buy_score > sell_score:   # price >=10% ABOVE its average
        buy_score -= 2.0
        buy_reasons.append(f"⚠ Extended {abs(dip_vs_ema)*100:.0f}% above trend average — "
                           f"chasing strength here reverts against us (backtest-negative)")

    # Compressed volatility historically precedes expansion — favour breakouts
    if hist_vol_state == "compressed" and buy_score > sell_score and macd_hist > 0:
        buy_score += 0.5; buy_reasons.append("Volatility compressed vs its norm — primed for an expansion move")
    if hist_vol_state == "elevated":
        # In abnormally high vol, demand more — fade conviction slightly both ways
        buy_score *= 0.92; sell_score *= 0.92

    # Adapt to the stock's personality
    if personality == "mean_reverter":
        # extremes snap back — boost reversal logic, trim trend-chasing
        if rsi < 35 and buy_score > sell_score:
            buy_score += 0.6; buy_reasons.append("Mean-reverting stock at oversold extreme — fade the dip")
        if hist_52w_pos is not None and hist_52w_pos >= 90 and buy_score > sell_score:
            buy_score -= 0.5   # chasing a mean-reverter at highs is risky
    elif personality == "trender":
        # trends persist — reward momentum alignment
        if hist_long_trend in ("uptrend", "strong_uptrend") and buy_score > sell_score:
            buy_score += 0.5; buy_reasons.append("Clean trender aligned with its long-term uptrend")

    # ── Multi-timeframe CONFIRMATION gate ──────────────────────────────────────
    # The single biggest free precision upgrade: don't just nudge the score for the
    # higher timeframe — REQUIRE it to not strongly disagree. A daily BUY setup that
    # fights a strong 2-year/6-month downtrend is exactly the kind of false signal
    # that erodes precision. We don't forbid counter-trend trades, but we demand a
    # higher bar (extra conviction) when the bigger picture disagrees, and we tag
    # the alignment so it's visible in the recommendation + learnable by the brain.
    ret_6m = d.get("hist_ret_6m")          # injected from history behaviour (may be None)
    htf_up   = hist_long_trend in ("uptrend", "strong_uptrend")   or (ret_6m is not None and ret_6m > 3)
    htf_down = hist_long_trend in ("downtrend", "strong_downtrend") or (ret_6m is not None and ret_6m < -3)
    leaning_buy  = buy_score > sell_score
    leaning_sell = sell_score > buy_score

    mtf_alignment = "neutral"
    mtf_penalty   = 0.0   # extra score the leading side must clear when fighting the HTF
    if leaning_buy and htf_down:
        mtf_alignment = "conflict"            # daily buy vs higher-timeframe down
        mtf_penalty   = 1.5
        buy_reasons.append("⚠ Daily buy fights the higher-timeframe trend — needs extra conviction")
    elif leaning_sell and htf_up:
        mtf_alignment = "conflict"
        mtf_penalty   = 1.5
        sell_reasons.append("⚠ Daily sell fights the higher-timeframe uptrend — needs extra conviction")
    elif (leaning_buy and htf_up) or (leaning_sell and htf_down):
        mtf_alignment = "aligned"             # all timeframes agree — highest quality
        if leaning_buy:
            buy_reasons.append("✓ Daily setup aligned with the higher-timeframe trend")
        else:
            sell_reasons.append("✓ Daily setup aligned with the higher-timeframe trend")

    # ── Self-accuracy throttle: act on the tool's OWN measured recent form ──────
    # The dry forward-tester scores every daily call against reality. If the last
    # ~20 scored calls have mostly FAILED, the signal engine is out of sync with
    # the current tape — so demand extra conviction before any new call, exactly
    # like the mood/MTF gates. Self-awareness from real data, not a fixed rule.
    self_penalty = 0.0
    try:
        acc, n_scored = _recent_call_accuracy()
        if n_scored >= 10:
            if acc < 0.25:
                self_penalty = 1.5
            elif acc < 0.35:
                self_penalty = 1.0
            if self_penalty:
                note = (f"⚠ Recent forward-tested call accuracy only {acc*100:.0f}% "
                        f"(last {n_scored} scored) — raising the conviction bar")
                (buy_reasons if leaning_buy else sell_reasons).append(note)
    except Exception:
        pass

    # ── Sector-tape alignment: don't fight the stock's OWN sector ───────────────
    # Live lesson from the first two weeks of forward-testing: 12 of the failed
    # calls were BUYs into Banking / Infra Finance while those sectors' momentum
    # was clearly negative — the market-wide mood gate stayed silent because
    # Nifty was sideways. The ±0.5 sector nudge is too weak to stop a marginal
    # call, so, same mechanism as the mood gate: a call against its own sector's
    # tape must clear a higher bar.
    sector_penalty = 0.0
    _sec_mom = d.get("sector_momentum", 0) or 0
    if leaning_buy and _sec_mom < -0.25:
        sector_penalty = 1.0
        buy_reasons.append(f"⚠ Sector momentum {_sec_mom:+.2f} — buying into a falling sector needs extra conviction")
    elif leaning_sell and _sec_mom > 0.25:
        sector_penalty = 1.0
        sell_reasons.append(f"⚠ Sector momentum {_sec_mom:+.2f} — shorting a rising sector needs extra conviction")

    # ── Market-mood alignment: don't fight the tape ─────────────────────────────
    # A per-stock setup that fights the WHOLE market's mood fails more often —
    # buying breakouts in a bearish tape is a classic false-signal factory. Like
    # the multi-timeframe gate, this doesn't forbid counter-tape trades; it
    # demands extra conviction for them.
    mood_penalty = 0.0
    try:
        from agent.market_health import load_market_health
        _mood = load_market_health().get("market_mood", "neutral")
        if leaning_buy and _mood == "bearish":
            mood_penalty = 1.5
            buy_reasons.append("⚠ Market mood is bearish — buying against the tape needs extra conviction")
        elif leaning_sell and _mood == "bullish":
            mood_penalty = 1.5
            sell_reasons.append("⚠ Market mood is bullish — shorting against the tape needs extra conviction")
    except Exception:
        pass

    # ── Outcome-memory gate: act on what these patterns have ACTUALLY done ──────
    # The tool records, per pattern, whether setups like this have historically
    # MADE or LOST money (loss_forensics edge memory). A pattern set with a proven
    # NEGATIVE edge is exactly the kind of setup that keeps losing, so — same
    # mechanism as the mood/sector/MTF gates — it must clear a higher conviction
    # bar. A proven-POSITIVE edge lowers the bar slightly (earned conviction). Stays
    # silent until a pattern has real history, so it never reacts to one trade.
    edge_penalty = 0.0
    edge_boost   = 0.0
    edge_val     = 0.0
    try:
        from agent.loss_forensics import pattern_edge_weight
        edge_val = pattern_edge_weight(patterns)   # ~[-3, +3] composite-points scale
        if edge_val <= -1.5:
            edge_penalty = 1.5
            (buy_reasons if leaning_buy else sell_reasons).append(
                "⚠ These patterns have a proven losing record for us — needs extra conviction")
        elif edge_val <= -0.6:
            edge_penalty = 0.8
        elif edge_val >= 1.5:
            edge_boost = 0.6   # patterns that have genuinely made money — earned trust
    except Exception:
        pass

    # ── Internal-contradiction gate: don't buy something the evidence half-hates ─
    # The biggest real losses were BUYs that ALSO carried strong opposing signals
    # (a bullish stack plus bb_upper_rejection / rsi_bearish_divergence). The gap
    # rule alone let these through because the winning side was large in absolute
    # terms. When the OPPOSING side is a big fraction of the winning side, the trade
    # is genuinely conflicted — raise the bar, same as the other gates.
    conflict_penalty = 0.0
    _hi = max(buy_score, sell_score)
    _lo = min(buy_score, sell_score)
    # A DIP-BUY is *supposed* to look contradicted — you're buying weakness, so bearish
    # signals are present by definition. The backtest proved this is exactly when to buy.
    # So the contradiction gate does NOT apply to a mean-reversion dip-buy that's leading.
    if _hi > 0 and not (is_dip_buy and buy_score >= sell_score):
        _opp_ratio = _lo / _hi
        if _opp_ratio >= 0.55:
            conflict_penalty = 1.5
            (buy_reasons if buy_score >= sell_score else sell_reasons).append(
                f"⚠ Strong opposing signals present (opposing evidence {_opp_ratio*100:.0f}% "
                f"of the leading side) — conflicted setup, needs extra conviction")
        elif _opp_ratio >= 0.40:
            conflict_penalty = 0.8

    buy_score  = round(buy_score,  2)
    sell_score = round(sell_score, 2)
    gap = abs(buy_score - sell_score)

    # ── Determine signal (HTF conflict / counter-tape / falling sector / poor
    #    recent form / internal contradiction all raise the required bar) ─────────
    # Cap the combined penalty. Each gate is a real caution, but if ALL fire we'd
    # need a ~9-point setup — the tool would go fully dark and stop learning. Cap
    # at 3.0 (=BUY bar 8.0): only genuinely exceptional setups pass a hostile
    # regime, but the door isn't fully welded shut.
    # For a DIP-BUY, the counter-tape / mood / MTF penalties are self-defeating: the
    # proven edge is buying weakness, which by definition happens in a soft tape. The
    # backtest paid +3.3%/63% buying dips REGARDLESS of market mood. So a dip-buy only
    # answers to the SELF-ACCURACY gate (is the tool itself in form?) — not to the
    # "don't fight the tape" gates, which would veto exactly the setups that work.
    if is_dip_buy and buy_score >= sell_score:
        extra_bar = min(3.0, self_penalty + edge_penalty)
    else:
        extra_bar = min(3.0, mtf_penalty + mood_penalty + self_penalty + sector_penalty
                        + edge_penalty + conflict_penalty)
    # A proven-profitable pattern set can lower the bar a little (earned conviction),
    # but never below the base requirement — a boost can't wave a weak setup through.
    extra_bar = max(0.0, extra_bar - edge_boost)
    if buy_score >= BUY_SIGNAL_MIN_SCORE + extra_bar and buy_score > sell_score and gap >= SIGNAL_SCORE_GAP:
        signal = "BUY"
    elif sell_score >= SELL_SIGNAL_MIN_SCORE + extra_bar and sell_score > buy_score and gap >= SIGNAL_SCORE_GAP:
        signal = "SELL"
    else:
        signal = "WATCH"   # no trade — keep monitoring

    # ── HARD RULE: a BUY must be a DEEP-DIP buy. Nothing else has edge. ──────────
    # Every non-dip BUY family (momentum, breakout, shallow pullback) backtested
    # NEGATIVE across two live attempts and the daily backtest. The ONLY long setup
    # that made money is the >=8% dip on a structurally-intact stock. So the tool no
    # longer takes any other kind of long — if there's no deep dip, it simply waits.
    if signal == "BUY" and not is_dip_buy:
        buy_reasons.append("Held back: not a deep-dip setup — the only long edge "
                           "proven in backtesting is buying an 8%+ dip on an intact stock")
        signal = "WATCH"

    # ── DEEP-DIP OVERRIDE: buy the dip even when bearish signals dominate ────────
    # A deep dip on an intact stock is BY DEFINITION bearish-looking — the sell_score
    # is high because the price just fell. That's exactly the setup the backtest said
    # to BUY (+3.2%/62%). So a confirmed deep-dip-on-intact-stock becomes a BUY even
    # if sell_score > buy_score, provided the stock isn't structurally broken (that
    # filter, enforced in is_dip_buy, is what separates a recovery from a knife).
    if signal != "BUY" and is_dip_buy and dip_vs_ema >= 0.08:
        signal = "BUY"
        buy_reasons.append("DEEP-DIP OVERRIDE: price fell hard (bearish short-term) but the "
                           "stock's structure is intact — this is the buy-the-fear edge")

    # ── Long-bias gate: don't short against the market's structural up-drift ─────
    # Nifty-100 drifts UP over time, so shorting an individual stock is fighting a
    # tailwind. Live data proved it: SELLs went 2/6 (−₹177) and every short but one
    # lost. So a SELL is only allowed when the BROAD MARKET is itself in a confirmed
    # downtrend — i.e. we short WITH a market-wide bear move, never against a rising
    # or sideways tape. Otherwise the short setup is demoted to WATCH.
    if signal == "SELL":
        try:
            from agent.market_health import load_market_health
            _mh = load_market_health()
            _mood = _mh.get("market_mood", "neutral")
            _ntrend = (_mh.get("nifty", {}) or {}).get("trend_5d", "")
            market_is_bearish = (_mood == "bearish") or (_ntrend in ("down", "strong_down"))
            if not market_is_bearish:
                sell_reasons.append("⚠ Short suppressed — market isn't in a confirmed "
                                    "downtrend; shorting against Nifty's up-drift loses")
                signal = "WATCH"
        except Exception:
            signal = "WATCH"   # if we can't confirm a bear market, don't short

    # ── Price-sanity guard: never act on a suspect bar ─────────────────────────
    # An >18% single-day move is usually a corporate action (split/bonus the feed
    # hasn't adjusted yet) or a data glitch — an entry/stop anchored to it would
    # be garbage. Stand down for this session; if the move is real, tomorrow's
    # clean bar will still show the setup.
    _pc = (prev or {}).get("close")
    _c  = d.get("close", 0)
    if signal != "WATCH" and _pc and _c and abs(_c / _pc - 1) > 0.18:
        note = (f"⚠ Suspect {abs(_c/_pc-1)*100:.0f}% day move (possible corporate "
                f"action / data glitch) — standing down this session")
        (buy_reasons if signal == "BUY" else sell_reasons).append(note)
        signal = "WATCH"

    # ── Compute entry / stop / target via ATR ─────────────────────────────────
    close = d.get("close", 0)
    atr   = d.get("atr", close * FLAT_STOP_PCT)
    # Use per-stock learned ATR multiplier if available, else config default
    atr_mult   = tk_known.get("atr_multiplier", ATR_STOP_MULTIPLIER)
    atr_target = ATR_TARGET_MULTIPLIER

    # Minimum stop DISTANCE floor. Live data showed low-ATR stocks (NESTLEIND,
    # MARICO) got stops just 0.1% from entry — the stop sits inside normal intraday
    # noise and gets clipped on a random tick before the thesis can play out. Floor
    # the stop distance so every trade has real room to breathe; the target moves
    # with it to preserve the reward:risk ratio.
    # DIP-BUYS use the BACKTESTED fixed geometry: a WIDE 10% stop (wider than the
    # dip itself, so the volatility that created the dip can't immediately clip us)
    # and a 14% recovery target. This is the single most important fix — the old ATR
    # stop (~2-4%) sat INSIDE the dip's own noise and guaranteed a stop-out. Other
    # (non-dip) signals keep the ATR geometry.
    if is_dip_buy and signal == "BUY":
        from agent.config import DIP_STOP_PCT, DIP_TARGET_PCT
        stop_dist   = close * DIP_STOP_PCT
        target_dist = close * DIP_TARGET_PCT
    else:
        stop_dist = atr * atr_mult
        min_dist  = close * MIN_STOP_DISTANCE_PCT
        if stop_dist < min_dist:
            stop_dist = min_dist
        from agent.config import TRADE_COST_PCT_SIDE
        min_profit_dist = close * TRADE_COST_PCT_SIDE.get("swing", 0.0015) * 3
        target_dist = max(atr * atr_target, min_profit_dist)

    if signal == "BUY":
        entry     = close
        stop_loss = round(close - stop_dist, 2)
        target    = round(close + target_dist, 2)
        style     = _classify_style(d, patterns, tk_known, signal)
    elif signal == "SELL":
        entry     = close
        stop_loss = round(close + stop_dist, 2)
        target    = round(close - target_dist, 2)
        style     = _classify_style(d, patterns, tk_known, signal)
    else:
        entry = stop_loss = target = close
        style = "watch"

    risk_pct   = round(abs(entry - stop_loss) / entry * 100, 2) if entry > 0 else 0
    reward_pct = round(abs(target - entry) / entry * 100, 2) if entry > 0 else 0
    rr_ratio   = round(reward_pct / risk_pct, 2) if risk_pct > 0 else 0

    # ── Monte Carlo outcome simulation: project many futures from here ──────────
    # Generates thousands of possible price paths from this entry using the stock's
    # OWN recent volatility + the trade's expected drift, and reports how often each
    # path hits the target vs the stop. This gives a probability-of-success you can
    # trust, and it automatically flags a JUMPY stock whose wide swings would hit the
    # stop by noise before the recovery (a coin-flip the raw technicals miss).
    sim = {}
    sim_grade = "n/a"
    if signal in ("BUY", "SELL"):
        try:
            from agent.outcome_sim import simulate_trade, sim_grade as _grade, DIP_DAILY_DRIFT
            # The 60-day series lives at the TOP level of the entry, not inside
            # latest{} — reading d.get() silently fell back to the 10-point series,
            # starving the simulation's volatility estimate. Read the real 60d first.
            _ph = (stock_entry.get("price_history_60d")
                   or d.get("price_history_60d") or d.get("price_history") or [])
            _drift = DIP_DAILY_DRIFT if is_dip_buy else 0.0   # only dip-buys carry the proven edge
            sim = simulate_trade(entry, stop_loss, target, price_history=_ph, drift=_drift)
            sim_grade = _grade(sim)
            if sim.get("ok"):
                buy_tgt = (buy_reasons if signal == "BUY" else sell_reasons)
                win = sim.get("win_if_decided")
                if win is not None:
                    buy_tgt.append(f"Monte Carlo (3000 paths): hits target {sim['target_pct']:.0f}% "
                                   f"vs stop {sim['stop_pct']:.0f}% → {win:.0f}% win when it resolves, "
                                   f"expected {sim['expected_ret_pct']:+.1f}% [{sim_grade}]")
        except Exception:
            sim, sim_grade = {}, "n/a"

    # ── Overall confidence (0–100), QUALITY-CALIBRATED ─────────────────────────
    # The old formula was raw_score/10*100 — pure QUANTITY of points. Forward-test
    # data exposed the flaw: the 85+ band hit only ~35% vs ~50% for the 70-85 band,
    # because a stock stacking many weak/redundant patterns scored high without any
    # PROVEN edge (classic momentum-top setup). Confidence must reflect the QUALITY
    # of the evidence, not just how much of it there is. We scale the raw score by
    # a quality factor built from things that actually predicted outcomes:
    #   + proven-reliable patterns fired   + multi-timeframe/sector/mood alignment
    #   + institutional accumulation       - fighting any of those tapes
    max_score = max(buy_score, sell_score)
    min_score = min(buy_score, sell_score)

    # CONVICTION MARGIN, not raw quantity. Live forward-test data showed the tool's
    # WORST losses were high-"confidence" BUYs that ALSO carried strong opposing
    # (bearish) signals — e.g. a BUY stacking full_bullish_alignment AND
    # bb_upper_rejection / rsi_bearish_divergence. Because old confidence read only
    # max_score, a coin-flip (buy 8 / sell 7) looked as sure as a clean edge
    # (buy 8 / sell 1). It must not. We scale the raw score by how DECISIVELY the
    # winning side beat the losing side: conviction = winner / (winner + loser).
    # A contradicted setup (loser nearly as big) is discounted hard; a clean,
    # one-sided setup keeps its confidence. This is the single biggest calibration
    # fix — it directly attacks the "maximally confident on the worst trades" bug.
    conviction = max_score / (max_score + min_score) if (max_score + min_score) > 0 else 1.0
    # Map conviction [0.5 .. 1.0] onto a [0.55 .. 1.0] multiplier (a pure coin-flip
    # keeps ~55% of the raw confidence; a fully one-sided read keeps all of it).
    conviction_mult = max(0.55, min(1.0, (conviction - 0.5) / 0.5 * 0.45 + 0.55))
    base_conf = (max_score / 10) * 100 * conviction_mult

    # How many of the fired patterns are PROVEN (traded, reliability >= 0.55)?
    proven = sum(1 for p in patterns
                 if reliable.get(p, {}).get("reliability", 0.5) >= 0.55
                 and (reliable.get(p, {}).get("wins", 0) + reliable.get(p, {}).get("losses", 0)) >= 2)
    quality = 1.0
    quality += min(0.15, 0.05 * proven)                  # proven patterns: up to +15%
    if mtf_alignment == "aligned":      quality += 0.08   # all timeframes agree
    elif mtf_alignment == "conflict":   quality -= 0.15   # fighting the bigger trend
    if extra_bar >= 1.5:                quality -= 0.15   # a gate flagged this call
    elif extra_bar >= 1.0:              quality -= 0.08
    if d.get("delivery_signal") in ("accumulation", "strong_accumulation") and signal == "BUY":
        quality += 0.05                                  # institutions accumulating
    quality = max(0.6, min(1.25, quality))

    confidence = min(round(base_conf * quality, 1), 95)

    # ── Coach memory — read lessons this tool has already learned ─────────────
    # If the coach flagged caution on this ticker+setup, reduce confidence slightly.
    # If coach flagged it as reliable, add a small boost.
    # This is how the tool accumulates institutional memory across sessions.
    coach_notes  = []
    try:
        from agent.llm_coach import get_lessons_for, load_coach_memory
        _coach_mem = load_coach_memory()
        # Check EVERY fired pattern's lessons, not just the top one — a failing
        # context on a secondary pattern is still a real caution.
        seen_keys = set()
        worst_wr  = None   # lowest context win-rate among matching "fails-here" lessons
        boost_wr  = None   # highest among "works-here" lessons
        for _p in (patterns or ["general"]):
            for lesson in get_lessons_for(ticker, _p, _coach_mem):
                k = (lesson.get("context"), lesson.get("what_to_watch"))
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                happened = lesson.get("what_happened", "").lower()
                wr = lesson.get("win_rate")
                if any(w in happened for w in ("fail", "stop", "loss", "cautio")):
                    if wr is not None:
                        worst_wr = wr if worst_wr is None else min(worst_wr, wr)
                    coach_notes.append(f"Coach: {lesson.get('what_to_watch','')}")
                elif "work" in happened or "favourable" in happened:
                    if wr is not None:
                        boost_wr = wr if boost_wr is None else max(boost_wr, wr)
        if signal != "WATCH":
            # Scale the confidence adjustment by how skewed the context was, so a
            # 15%-win context hurts more than a 35% one, and a 75%-win context helps.
            if worst_wr is not None:
                confidence = max(round(confidence * (0.75 + 0.5 * worst_wr), 1), 30)
                if coach_notes:
                    buy_reasons.append(f"⚠ {coach_notes[0]}")
            elif boost_wr is not None:
                confidence = min(round(confidence * (0.95 + 0.1 * boost_wr), 1), 95)
    except Exception:
        pass   # coach is always optional — never block trading logic

    # ── Outcome-memory confidence reflection ──────────────────────────────────
    # Mirror the edge into confidence too: a setup whose patterns have a proven
    # losing record should read LESS confident even if it still passed the bar;
    # a proven winner reads a touch more confident. Bounded and evidence-gated.
    if signal != "WATCH" and edge_val:
        if edge_val < 0:
            confidence = max(round(confidence * (1 + edge_val * 0.06), 1), 30)  # up to −18%
        elif edge_val > 0:
            confidence = min(round(confidence * (1 + edge_val * 0.03), 1), 95)  # up to +9%

    # ── Monte Carlo reflection: fold the simulated odds into confidence ─────────
    # A setup the simulation says is a coin-flip or worse (its vol will likely stop
    # it out before recovery) should read LESS confident even if the technicals look
    # fine; one the sim says resolves as a strong winner reads a touch more. This is
    # the forward-looking complement to the backward-looking pattern reliability.
    if signal != "WATCH" and sim.get("ok"):
        if sim_grade == "unfavourable":
            confidence = max(round(confidence * 0.80, 1), 25)
        elif sim_grade == "coin-flip":
            confidence = max(round(confidence * 0.90, 1), 30)
        elif sim_grade == "strong":
            confidence = min(round(confidence * 1.08, 1), 95)

    # ── Confidence must match the ACTION (honesty) ──────────────────────────────
    # A signal held back to WATCH (e.g. a strong breakout that isn't a deep-dip, or
    # a short in a non-bearish market) must NOT read as high confidence — the tool
    # is deliberately NOT trading it. A "95 confidence WATCH" is internally
    # contradictory and misleading. Cap WATCH confidence so the number reflects the
    # real, tradeable conviction (which is zero — we're standing aside).
    if signal == "WATCH":
        confidence = min(confidence, 40)

    # ── Queue a question if a rare signal combination appeared ────────────────
    # The tool asks the coach about setups it hasn't seen much of yet.
    try:
        _rare_patterns = [p for p in patterns if p not in (tk_known.get("reliable_patterns") or {})]
        if len(_rare_patterns) >= 2 and signal != "WATCH":
            from agent.llm_coach import queue_question
            q = (
                f"In Indian NSE markets, what does the combination of "
                f"{', '.join(_rare_patterns[:3])} mean for a {style} trade on "
                f"{ticker.replace('.NS','')}? "
                f"Current RSI={rsi:.0f}, MACD hist={macd_hist:+.4f}, "
                f"Vol={vol_rel:.1f}x average. Signal is {signal}."
            )
            queue_question(q, {
                "ticker":   ticker,
                "signal":   signal,
                "patterns": ", ".join(_rare_patterns[:3]),
                "rsi":      round(rsi, 1),
            })
    except Exception:
        pass

    return {
        "ticker":       ticker,
        "date":         ist_today().isoformat(),
        "session":      session,
        "signal":       signal,
        "buy_score":    buy_score,
        "sell_score":   sell_score,
        "confidence":   confidence,
        "entry":        round(entry, 2),
        "stop_loss":    stop_loss,
        "target":       target,
        "risk_pct":     risk_pct,
        "reward_pct":   reward_pct,
        "rr_ratio":     rr_ratio,
        "style":        style,
        "patterns":     patterns,
        "buy_reasons":  buy_reasons,
        "sell_reasons": sell_reasons,
        "hold_days":    "5–10 days" if style == "swing" else "same day",
        "news_score":   round(news_score, 3),
        "coach_notes":  coach_notes,
        "days_to_earnings": days_to_earnings,   # for earnings-aware sizing downstream
        "mtf_alignment": mtf_alignment,         # aligned / conflict / neutral (multi-timeframe)
        "price_is_live": d.get("price_is_live", True),  # gate trading on stale prices
        "quality_checks": quality_checks,       # transparent fundamental pass/fail (dip-buys)
        "quality_pass":   quality_ok,           # did the fundamental quality gate pass
        "mc_sim":         sim,                   # Monte Carlo outcome distribution
        "mc_grade":       sim_grade,             # strong / favourable / coin-flip / unfavourable
        # Decision context, surfaced so paper_trader can snapshot it AT ENTRY and the
        # learning layers can later mine WHY a setup failed (e.g. bought a falling
        # sector). Previously these lived only inside analyse_stock and were lost.
        "sector_momentum":  round(float(d.get("sector_momentum", 0) or 0), 3),
        "delivery_signal":  d.get("delivery_signal", "neutral"),
        "rsi_at_entry":     round(float(rsi), 1),
        "hist_long_trend":  d.get("hist_long_trend"),
        "opposing_ratio":   round(_lo / _hi, 2) if _hi > 0 else 0.0,  # internal-conflict measure
    }


# ═══════════════════════════════════════════════════════════════════════════════
# OUTCOME LEARNING — update pattern reliability from closed trades
# ═══════════════════════════════════════════════════════════════════════════════

def learn_from_trade(
    ticker: str,
    patterns_at_entry: List[str],
    won: bool,
    style: str,
    patterns_db: Dict,
    weight: float = 1.0,
    dry: bool = False,
    **kwargs,
) -> Dict:
    """
    Updates pattern reliability for a ticker based on a trade outcome.
    Also adjusts swing vs intraday preference.

    weight/dry: forward-tested DRY decisions (analysis phase — "I would buy here",
    checked days later against the real price) also teach pattern reliability, but
    at reduced weight (they're close-based approximations, not executed trades),
    and they never touch style preference or ATR tuning (those need real exits).
    """
    if ticker not in patterns_db:
        patterns_db[ticker] = {
            "reliable_patterns": {},
            "preferred_style":   "swing",
            "swing_wins":        0,
            "swing_losses":      0,
            "intraday_wins":     0,
            "intraday_losses":   0,
            "long_term_wins":    0,
            "long_term_losses":  0,
            "atr_stop_hits":     0,
            "atr_target_hits":   0,
            "atr_multiplier":    ATR_STOP_MULTIPLIER,   # per-stock tuned value
            "last_updated":      None,
        }
    # Back-fill long_term counters on pre-existing per-stock records (pre-v11 data).
    patterns_db[ticker].setdefault("long_term_wins", 0)
    patterns_db[ticker].setdefault("long_term_losses", 0)

    tk = patterns_db[ticker]
    today = ist_today().isoformat()

    # Update each pattern's win/loss record
    for p in patterns_at_entry:
        if p not in tk["reliable_patterns"]:
            tk["reliable_patterns"][p] = {
                "wins": 0.0, "losses": 0.0, "reliability": 0.5,
                "last_seen": today,
            }
        pr = tk["reliable_patterns"][p]

        # ── Recency decay (non-stationary markets) ─────────────────────────────
        # The market changes regime over time; a pattern that worked 18 months ago
        # may not work now. Before recording this outcome, exponentially decay the
        # accumulated wins/losses by how long it's been since this pattern last
        # produced a trade. This makes RECENT outcomes dominate, so a pattern that
        # stops working loses reliability instead of coasting on stale old wins.
        # Half-life ~ PATTERN_DECAY_HALFLIFE_DAYS: evidence halves over that span.
        try:
            from datetime import date as _date
            last = _date.fromisoformat(pr.get("last_seen", today))
            days_gap = max(0, (ist_today() - last).days)
        except Exception:
            days_gap = 0
        if days_gap > 0:
            decay = 0.5 ** (days_gap / PATTERN_DECAY_HALFLIFE_DAYS)
            pr["wins"]   = round(pr.get("wins", 0)   * decay, 3)
            pr["losses"] = round(pr.get("losses", 0) * decay, 3)

        pr["last_seen"] = today
        if won:
            pr["wins"]   = round(pr.get("wins", 0) + weight, 3)
        else:
            pr["losses"] = round(pr.get("losses", 0) + weight, 3)
        total = pr["wins"] + pr["losses"]
        # Bayesian-ish smoothing: start at 0.5, drift toward evidence
        prior_weight = max(3 - total, 0)
        pr["reliability"] = round(
            (pr["wins"] + prior_weight * 0.5) / (total + prior_weight), 3
        )

        # ── GLOBAL pattern reliability (pooled across ALL tickers) ─────────────
        # Data showed the flaw: per-ticker learning collects a MEDIAN of 1 sample
        # per pattern — only 10 of 273 entries ever reach the 3-sample minimum, so
        # the reliability gate almost never activates and the tool flies blind. A
        # candlestick/indicator pattern behaves similarly across stocks, so pooling
        # its outcomes market-wide gives a real, fast signal (e.g. bb_upper_rejection
        # 0/6, supertrend_bullish ~37% over 36 samples). Stored under a reserved key
        # so it lives in the same file with no migration. Same decay + smoothing.
        gdb = patterns_db.setdefault("__GLOBAL__", {"patterns": {}})
        gp  = gdb["patterns"].setdefault(p, {"wins": 0.0, "losses": 0.0,
                                             "reliability": 0.5, "last_seen": today})
        try:
            from datetime import date as _gd
            glast = _gd.fromisoformat(gp.get("last_seen", today))
            gdays = max(0, (ist_today() - glast).days)
            if gdays > 0:
                gdecay = 0.5 ** (gdays / PATTERN_DECAY_HALFLIFE_DAYS)
                gp["wins"]   = round(gp["wins"]   * gdecay, 3)
                gp["losses"] = round(gp["losses"] * gdecay, 3)
        except Exception:
            pass
        gp["last_seen"] = today
        if won:
            gp["wins"]   = round(gp["wins"] + weight, 3)
        else:
            gp["losses"] = round(gp["losses"] + weight, 3)
        gtot = gp["wins"] + gp["losses"]
        gprior = max(4 - gtot, 0)   # slightly stronger prior — needs 4+ before it bites
        gp["reliability"] = round((gp["wins"] + gprior * 0.5) / (gtot + gprior), 3)

    # Dry forward-tests only teach pattern reliability — style preference and ATR
    # tuning need REAL executed exits, so they stop here.
    if dry:
        tk["last_updated"] = today
        return patterns_db

    # Update style preference across all three horizons (intraday/swing/long_term).
    style_key = style if style in ("swing", "intraday", "long_term") else "swing"
    if won:
        tk[f"{style_key}_wins"] += 1
    else:
        tk[f"{style_key}_losses"] += 1

    def _wr(w, l):
        return tk[w] / max(tk[w] + tk[l], 1)
    rates = {
        "swing":     _wr("swing_wins", "swing_losses"),
        "intraday":  _wr("intraday_wins", "intraday_losses"),
        "long_term": _wr("long_term_wins", "long_term_losses"),
    }
    # Prefer the horizon with the best realised win-rate; swing wins ties (safest
    # default). Only a style with at least one trade can be preferred.
    traded = {k: v for k, v in rates.items()
              if (tk[f"{k}_wins"] + tk[f"{k}_losses"]) > 0}
    if traded:
        best = max(traded, key=lambda k: (traded[k], k == "swing"))
        tk["preferred_style"] = best

    # ── Per-stock ATR multiplier auto-tuning ──────────────────────────────────
    # Track how often stop gets hit vs target. If stops hit >50% → widen multiplier.
    # If target hit consistently → tighten stop to lock in profits faster.
    exit_reason = kwargs.get("exit_reason", "")
    if exit_reason == "stop_hit":
        tk["atr_stop_hits"]   = tk.get("atr_stop_hits", 0) + 1
    elif exit_reason == "target_hit":
        tk["atr_target_hits"] = tk.get("atr_target_hits", 0) + 1

    total_exits = tk.get("atr_stop_hits", 0) + tk.get("atr_target_hits", 0)
    if total_exits >= 5:
        stop_rate = tk["atr_stop_hits"] / total_exits
        current_mult = tk.get("atr_multiplier", ATR_STOP_MULTIPLIER)
        if stop_rate > 0.60:
            # Too many stops hit → widen stop
            tk["atr_multiplier"] = min(round(current_mult + 0.1, 2), 3.0)
        elif stop_rate < 0.30:
            # Rarely stopped → can tighten stop
            tk["atr_multiplier"] = max(round(current_mult - 0.05, 2), 1.0)

    tk["last_updated"] = today

    # Decay reliability of patterns not seen recently
    _apply_decay(tk["reliable_patterns"])

    patterns_db[ticker] = tk
    return patterns_db


def _apply_decay(patterns: dict) -> None:
    """Fade patterns the brain hasn't re-confirmed lately back toward uncertainty.

    Two effects, both driven by how long since the pattern last produced a trade:
      1. Decay the underlying EVIDENCE (wins/losses) on the same half-life used when
         a pattern fires, so a pattern that goes quiet doesn't keep a stale, heavy
         track record — its sample shrinks toward 0 (i.e. 'we're no longer sure').
      2. Recompute reliability from the decayed evidence (Bayesian smoothing pulls
         a low-sample pattern back toward 0.5 automatically).
    This is what keeps the learned knowledge from going stale in a market that
    changes regime — old, unconfirmed edges fade instead of lingering forever.
    """
    today = ist_today()
    for name, p in patterns.items():
        if not p.get("last_seen"):
            continue
        try:
            days_since = (today - date.fromisoformat(p["last_seen"])).days
        except Exception:
            continue
        if days_since > 7:
            decay = 0.5 ** (days_since / PATTERN_DECAY_HALFLIFE_DAYS)
            p["wins"]   = round(p.get("wins", 0)   * decay, 3)
            p["losses"] = round(p.get("losses", 0) * decay, 3)
            total = p["wins"] + p["losses"]
            prior_weight = max(3 - total, 0)
            p["reliability"] = round(
                (p["wins"] + prior_weight * 0.5) / (total + prior_weight), 3
            )


def record_decision(decisions: List, opinion: dict, action: str, reason: str) -> List:
    """Append a timestamped decision record to the decisions log."""
    decisions.append({
        "timestamp": datetime.utcnow().isoformat(),
        "date":      ist_today().isoformat(),
        "ticker":    opinion.get("ticker"),
        "session":   opinion.get("session"),
        "action":    action,
        "signal":    opinion.get("signal"),
        "confidence":opinion.get("confidence"),
        "entry":     opinion.get("entry"),
        "stop_loss": opinion.get("stop_loss"),
        "target":    opinion.get("target"),
        "reason":    reason,
        "patterns":  opinion.get("patterns", []),
    })
    return decisions


_ACC_CACHE = {"key": None, "val": (1.0, 0)}


def _recent_call_accuracy(window: int = 20):
    """(hit_rate, n) over the last `window` SCORED dry ANALYSE calls (win/loss
    only — flats prove nothing). Cached per file-mtime so a 15-stock session
    doesn't reload the file 15 times."""
    import os as _os
    try:
        mt = _os.path.getmtime(BRAIN_DECISIONS_FILE)
    except Exception:
        return (1.0, 0)
    if _ACC_CACHE["key"] == mt:
        return _ACC_CACHE["val"]
    try:
        with open(BRAIN_DECISIONS_FILE, encoding="utf-8") as f:
            decs = json.load(f)
    except Exception:
        return (1.0, 0)
    scored = [d for d in decs
              if d.get("action") == "ANALYSE" and d.get("dry_outcome") in ("win", "loss")]
    recent = scored[-window:]
    n = len(recent)
    acc = (sum(1 for d in recent if d["dry_outcome"] == "win") / n) if n else 1.0
    _ACC_CACHE["key"], _ACC_CACHE["val"] = mt, (acc, n)
    return (acc, n)


# How many trading days a dry decision gets to prove itself before it's scored
# on direction alone (if it hasn't crossed its stop/target earlier).
DRY_EVAL_TRADING_DAYS = 5
# Below this absolute forward move the outcome is judged "flat" — noise, no lesson.
DRY_EVAL_FLAT_BAND = 0.015


def evaluate_dry_decisions(decisions: List, stock_data: Dict, patterns_db: Dict):
    """Forward-test past ANALYSE (dry) decisions against what price ACTUALLY did.

    This is what turns the analysis phase from passive watching into real
    learning: every 'I would BUY here' call is checked days later —
      • crossed its stop level first   → the call was WRONG  (loss lesson)
      • crossed its target level first → the call was RIGHT  (win lesson)
      • after DRY_EVAL_TRADING_DAYS with neither crossed → judged on direction
        (>= +1.5% in the signal's favour = win, <= -1.5% = loss, else flat/no lesson)
    Lessons feed pattern reliability at HALF weight (close-based approximation,
    not an executed trade) and never touch style preference / ATR tuning.
    Honest by construction: it predicts first, checks reality later — no hindsight.

    Returns (decisions, patterns_db, evaluated_count).
    """
    from datetime import date as _date, timedelta as _td
    from agent.trading_calendar import is_trading_day

    today = ist_today()

    def _trading_age(d_iso: str) -> int:
        try:
            start = _date.fromisoformat(d_iso)
        except Exception:
            return 0
        if start >= today:
            return 0
        n, probe = 0, start
        while probe < today and n <= 30:
            probe += _td(days=1)
            if is_trading_day(probe):
                n += 1
        return n

    evaluated = 0
    for d in decisions:
        # ANALYSE = analysis-phase dry calls; RECOMMEND = daily snapshots of the
        # recommendations shown to the user — both are forward-tested the same
        # honest way, and RECOMMEND outcomes power the visible track record.
        if d.get("action") not in ("ANALYSE", "RECOMMEND") or d.get("dry_evaluated"):
            continue
        sig = d.get("signal")
        if sig not in ("BUY", "SELL"):
            continue
        ticker = d.get("ticker")
        entry, stop, target = d.get("entry"), d.get("stop_loss"), d.get("target")
        if not (ticker and entry and stop and target):
            d["dry_evaluated"] = True; d["dry_outcome"] = "invalid"
            continue

        age = _trading_age(d.get("date", ""))
        if age < 1:
            continue   # too fresh — check again next session

        latest = stock_data.get(ticker, {}).get("latest", {})
        current = latest.get("current_price") or latest.get("close")
        history = latest.get("price_history") or []
        if not current:
            continue   # no data this run — try again later
        # Closes since the decision (~one per trading day; approximation is honest
        # because it can only UNDER-detect touches, never invent them).
        recent = history[-age:] if age <= len(history) else history
        lo = min(recent) if recent else current
        hi = max(recent) if recent else current

        won = None
        if sig == "BUY":
            if lo <= stop:      won = False   # stop crossed → call failed
            elif hi >= target:  won = True    # target crossed → call worked
        else:  # SELL
            if hi >= stop:      won = False
            elif lo <= target:  won = True

        if won is None:
            if age < DRY_EVAL_TRADING_DAYS:
                continue   # still in its proving window
            fwd = (current - entry) / entry * (1 if sig == "BUY" else -1)
            if fwd >= DRY_EVAL_FLAT_BAND:    won = True
            elif fwd <= -DRY_EVAL_FLAT_BAND: won = False
            else:
                d["dry_evaluated"] = True; d["dry_outcome"] = "flat"
                continue   # noise — no lesson either way

        # Only ANALYSE calls teach pattern reliability. RECOMMEND snapshots are
        # scored purely for the user-visible track record — the same underlying
        # signal already teaches via its ANALYSE record or its real paper trade,
        # so letting RECOMMEND teach too would double-count the lesson.
        if d.get("action") == "ANALYSE":
            patterns_db = learn_from_trade(
                ticker, d.get("patterns", []), won, "swing", patterns_db,
                weight=0.5, dry=True,
            )
        d["dry_evaluated"] = True
        d["dry_outcome"]   = "win" if won else "loss"
        evaluated += 1

    if evaluated:
        print(f"[dry-test] forward-tested {evaluated} past call(s) against real price")
    return decisions, patterns_db, evaluated


def get_reliable_patterns_list(ticker: str, patterns_db: Dict, min_rel: float = 0.55) -> List[str]:
    tk = patterns_db.get(ticker, {})
    return [
        name for name, p in tk.get("reliable_patterns", {}).items()
        if p["wins"] + p["losses"] >= MIN_PATTERN_SAMPLES and p["reliability"] >= min_rel
    ]
